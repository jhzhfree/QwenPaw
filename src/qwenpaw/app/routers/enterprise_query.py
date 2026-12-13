"""Hub-only entry point for an isolated employee question."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ...config.config import load_agent_config
from ...config.utils import load_config
from ...enterprise_chat import (
    MANAGED_QUERY_CONTRACT,
    PROJECT_CONTRACT_HEADER,
    PROJECT_QUERY_CONTRACT,
    QUERY_CONTRACT_HEADER,
    QUERY_CONTRACT_PATH,
    QUERY_PATH,
    TURN_HEADER,
)
from ...exceptions import ConfigurationException
from ...runtime.enterprise_tools import (
    EnterpriseQueryUnavailable,
    answer_enterprise_question,
)
from ...utils.io_utils import run_sync_io
from ..auth import runtime_token_matches

logger = logging.getLogger(__name__)
router = APIRouter(tags=["enterprise"])
_query_slots = asyncio.Semaphore(2)

_ERRORS = {
    403: "No requested enterprise data was accessible.",
    422: "No enterprise data was retrieved. Specify a knowledge question or ticket ID.",
    429: "The enterprise service is busy. Try again later.",
    502: "The enterprise service or model is unavailable.",
    503: "The personal runtime cannot access the enterprise service.",
}


class EnterpriseQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=128)
    question: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=2048
        ),
    ]


def _enterprise_agent(agent_id: str):
    reference = load_config().agents.profiles.get(agent_id)
    if reference is None or not reference.enabled:
        raise HTTPException(404, "Personal agent unavailable")
    profile = load_agent_config(agent_id)
    if profile.backend != "qwenpaw" or (profile.template_id or "").startswith(
        "pawapp:"
    ):
        raise HTTPException(404, "Personal agent unavailable")
    return profile


def _require_hub(request: Request) -> None:
    if not runtime_token_matches(
        os.environ.get("QWENPAW_RUNTIME_INTERNAL_TOKEN", ""),
        request.headers.get("X-QwenPaw-Runtime-Token", ""),
    ):
        raise HTTPException(401, "Enterprise query requires a Hub session")


@router.get(f"/{QUERY_CONTRACT_PATH}", include_in_schema=False)
def enterprise_query_contract(request: Request) -> Response:
    _require_hub(request)
    return Response(
        status_code=204,
        headers={
            QUERY_CONTRACT_HEADER: MANAGED_QUERY_CONTRACT,
            PROJECT_CONTRACT_HEADER: PROJECT_QUERY_CONTRACT,
            "Cache-Control": "private, no-store",
        },
    )


@router.post(f"/{QUERY_PATH}")
async def post_enterprise_query(
    body: EnterpriseQuestion,
    request: Request,
    response: Response,
) -> dict[str, str]:
    grant = request.headers.get(TURN_HEADER, "")
    if not grant:
        raise HTTPException(401, "Enterprise query requires a Hub session")
    _require_hub(request)
    if _query_slots.locked():
        raise HTTPException(
            429, "The personal runtime is busy. Try again soon."
        )
    try:
        async with _query_slots, asyncio.timeout(60):
            agent = await run_sync_io(_enterprise_agent, body.agent_id)
            answer = await answer_enterprise_question(
                agent, body.question, grant
            )
    except EnterpriseQueryUnavailable as error:
        raise HTTPException(error.status, _ERRORS[error.status]) from error
    except TimeoutError as error:
        raise HTTPException(504, "Enterprise query timed out") from error
    except ConfigurationException as error:
        raise HTTPException(
            503, "Configure a model for the selected agent"
        ) from error
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("Enterprise query failed (%s)", type(error).__name__)
        raise HTTPException(502, _ERRORS[502]) from error
    response.headers["Cache-Control"] = "private, no-store"
    return {"answer": answer}
