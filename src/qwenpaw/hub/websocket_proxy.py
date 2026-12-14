# -*- coding: utf-8 -*-
"""Bidirectional WebSocket relay for QwenPaw Hub runtimes."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress

from fastapi import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed


def _public_close_code(code: int | None) -> int:
    if code is not None and (1000 <= code <= 1014 or 3000 <= code <= 4999):
        return code
    return 1011


async def _client_to_upstream(
    client: WebSocket,
    upstream: ClientConnection,
) -> None:
    try:
        while True:
            message = await client.receive()
            if message["type"] == "websocket.disconnect":
                await upstream.close(
                    code=_public_close_code(message.get("code")),
                )
                return
            text = message.get("text")
            if text is not None:
                await upstream.send(text)
                continue
            data = message.get("bytes")
            if data is not None:
                await upstream.send(data)
    except WebSocketDisconnect as exc:
        await upstream.close(code=_public_close_code(exc.code))


async def _upstream_to_client(
    client: WebSocket,
    upstream: ClientConnection,
) -> None:
    try:
        async for message in upstream:
            if isinstance(message, str):
                await client.send_text(message)
            else:
                await client.send_bytes(message)
    except ConnectionClosed as exc:
        close = exc.rcvd or exc.sent
        with suppress(RuntimeError):
            await client.close(
                code=_public_close_code(close.code if close else None),
                reason=close.reason if close else "",
            )
    else:
        with suppress(RuntimeError):
            await client.close(
                code=_public_close_code(upstream.close_code),
                reason=upstream.close_reason or "",
            )


async def relay_websocket(
    client: WebSocket,
    upstream_url: str,
    *,
    headers: Mapping[str, str],
    max_size: int,
    expires_at: int | None = None,
    wait_for_end: Callable[[], Awaitable[int]] | None = None,
) -> None:
    """Relay frames until either peer disconnects or the session expires."""
    if expires_at is not None and expires_at <= time.time():
        await client.close(code=4401, reason="Session expired")
        return
    requested_protocols = [
        value.strip()
        for value in client.headers.get("sec-websocket-protocol", "").split(
            ",",
        )
        if value.strip()
    ]
    async with connect(
        upstream_url,
        additional_headers=dict(headers),
        subprotocols=requested_protocols or None,
        proxy=None,
        max_size=max_size,
    ) as upstream:
        await client.accept(subprotocol=upstream.subprotocol)
        remaining = (
            expires_at - time.time() if expires_at is not None else None
        )
        if remaining is not None and remaining <= 0:
            await client.close(code=4401, reason="Session expired")
            return
        tasks: set[asyncio.Future[None] | asyncio.Future[int]] = {
            asyncio.create_task(_client_to_upstream(client, upstream)),
            asyncio.create_task(_upstream_to_client(client, upstream)),
        }
        watch = asyncio.ensure_future(wait_for_end()) if wait_for_end else None
        if watch is not None:
            tasks.add(watch)
        try:
            done, _ = await asyncio.wait(
                tasks,
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if not done:
            with suppress(RuntimeError):
                await client.close(code=4401, reason="Session expired")
        if watch is not None and watch in done:
            with suppress(RuntimeError):
                await client.close(code=watch.result())
            return
        for task in done:
            task.result()
