# -*- coding: utf-8 -*-
"""Browser entry points for enterprise single sign-on."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from .access_security import HubAccessSecurity
from .ad_auth import DirectoryUnavailable
from .auth import HubAuthService, HubDatabaseBusyError
from .oidc_auth import (
    AUTHORIZATION_SECONDS,
    HANDOFF_SECONDS,
    OIDC_PATH,
    OidcLogin,
    OidcRejected,
    OidcUnavailable,
)

_COOKIE = "__Host-qwenpaw-oidc"
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_COOKIE_POLICY = {
    "path": "/",
    "secure": True,
    "httponly": True,
    "samesite": "lax",
}


def oidc_router(
    oidc: OidcLogin | None,
    auth: HubAuthService,
    network: HubAccessSecurity,
    audit_login,
) -> APIRouter:
    """Exchange an IdP response for an existing Hub sign-in."""
    router = APIRouter(prefix=OIDC_PATH, include_in_schema=False)

    def unavailable() -> JSONResponse:
        return JSONResponse(
            {"detail": "Enterprise SSO is unavailable."},
            404,
            _HEADERS,
        )

    def forbidden() -> JSONResponse:
        return JSONResponse(
            {"detail": "Enterprise SSO request was denied."},
            403,
            _HEADERS,
        )

    @router.get("/start")
    async def start(request: Request) -> Response:
        if oidc is None:
            return unavailable()
        client_ip = network.client_ip(request)
        if network.is_blacklisted(client_ip):
            return forbidden()
        retry_after = network.retry_after("oidc", client_ip)
        if retry_after is not None:
            return JSONResponse(
                {"detail": "Too many SSO attempts. Try again later."},
                429,
                {**_HEADERS, "Retry-After": str(retry_after)},
            )
        network.record_attempt("oidc", client_ip)
        try:
            cookie, target = oidc.start(
                request.cookies.get(_COOKIE, ""),
                request.query_params.get("redirect", "/chat"),
            )
        except OidcUnavailable:
            return JSONResponse(
                {"detail": "Enterprise SSO is busy. Try again later."},
                503,
                _HEADERS,
            )
        response = RedirectResponse(target, 303, _HEADERS)
        response.set_cookie(
            _COOKIE,
            cookie,
            max_age=AUTHORIZATION_SECONDS,
            **_COOKIE_POLICY,
        )
        return response

    @router.get("/callback")
    async def callback(request: Request) -> Response:
        if oidc is None:
            return unavailable()
        client_ip = network.client_ip(request)
        if network.is_blacklisted(client_ip):
            return forbidden()

        def redirect(result: str) -> RedirectResponse:
            return RedirectResponse(
                f"{oidc.base_url}/login?sso={result}",
                303,
                _HEADERS,
            )

        params = request.query_params
        if len(request.scope["query_string"]) > 8192 or any(
            len(params.getlist(key)) > 1
            for key in ("state", "code", "iss", "error")
        ):
            return redirect("rejected")
        authorization_cookie = request.cookies.get(_COOKIE, "")
        flow = oidc.take_authorization(
            authorization_cookie,
            params.get("state", ""),
        )
        if flow is None:
            return redirect("rejected")
        try:
            code = params.get("code", "")
            if (
                "error" in params
                or params.get("iss", oidc.settings.issuer)
                != oidc.settings.issuer
                or not 0 < len(code) <= 2048
                or any(not 33 <= ord(char) <= 126 for char in code)
            ):
                raise OidcRejected
            guid = await oidc.exchange(flow, code)
        except (OidcUnavailable, OidcRejected) as error:
            result = (
                "unavailable"
                if isinstance(error, OidcUnavailable)
                else "rejected"
            )
            await audit_login(
                "auth.oidc_login",
                "",
                client_ip,
                outcome="failure",
                reason=result,
            )
            response = redirect(result)
            if oidc.complete_authorization(authorization_cookie, flow):
                response.delete_cookie(_COOKIE, **_COOKIE_POLICY)
            return response
        if not oidc.complete_authorization(authorization_cookie, flow):
            return redirect("rejected")
        cookie = oidc.handoff(flow, guid)
        response = redirect("complete")
        response.set_cookie(
            _COOKIE,
            cookie,
            max_age=HANDOFF_SECONDS,
            **_COOKIE_POLICY,
        )
        return response

    @router.post("/finish")
    async def finish(request: Request) -> Response:
        if oidc is None:
            return unavailable()
        client_ip = network.client_ip(request)
        if request.headers.get(
            "origin",
        ) != oidc.origin or network.is_blacklisted(client_ip):
            return forbidden()
        proof = oidc.finish(request.cookies.get(_COOKIE, ""))
        if proof is None:
            return JSONResponse(
                {"detail": "Enterprise SSO sign-in expired."},
                401,
                _HEADERS,
            )
        try:
            user, token = await run_in_threadpool(
                auth.authenticate_directory_guid,
                proof.directory_guid,
            )
        except (
            DirectoryUnavailable,
            HubDatabaseBusyError,
            PermissionError,
        ) as error:
            status = 403 if isinstance(error, PermissionError) else 503
            reason = (
                "directory_account_denied"
                if status == 403
                else "directory_unavailable"
            )
            await audit_login(
                "auth.oidc_login",
                "",
                client_ip,
                outcome="failure",
                reason=reason,
            )
            response = JSONResponse(
                {"detail": "Enterprise SSO sign-in failed."},
                status,
                _HEADERS,
            )
        else:
            network.clear("oidc", client_ip)
            await audit_login(
                "auth.oidc_login",
                "",
                client_ip,
                outcome="success",
                user=user,
            )
            response = JSONResponse(
                {
                    "token": token,
                    "username": user.username,
                    "user": user.to_dict(),
                    "redirect": proof.destination,
                },
                headers=_HEADERS,
            )
        response.delete_cookie(_COOKIE, **_COOKIE_POLICY)
        return response

    return router
