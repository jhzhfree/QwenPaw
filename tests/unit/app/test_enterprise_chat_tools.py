"""The console gives only its authenticated producer access to enterprise tools."""

import base64
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from qwenpaw.app.routers import console
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.enterprise_chat import TOOL_PATH, TURN_HEADER
from qwenpaw.runtime import enterprise_tools
from qwenpaw.runtime.builder import AgentBuilder


@pytest.mark.asyncio
async def test_enterprise_tool_grant_stays_in_authenticated_console_producer(
    monkeypatch,
):
    grant = (
        base64.urlsafe_b64encode(b'{"services":["jira"]}').decode() + ".test"
    )
    monkeypatch.setenv("QWENPAW_RUNTIME_INTERNAL_TOKEN", "runtime-boundary")
    monkeypatch.setenv("QWENPAW_HUB_MODEL_TOKEN", "listener-credential")
    monkeypatch.setenv("QWENPAW_HUB_MODEL_URL", "http://hub.test")

    def hub_listener(request):
        assert request.url.path == TOOL_PATH + "/jira"
        assert request.headers[TURN_HEADER] == grant
        assert request.headers["Authorization"] == "Bearer listener-credential"
        assert json.loads(request.content) == {
            "project": "OPS",
            "issue": "OPS-7",
        }
        return httpx.Response(
            200, json={"summary": "Authorized fixture ticket"}
        )

    monkeypatch.setattr(
        enterprise_tools,
        "httpx",
        SimpleNamespace(
            AsyncClient=partial(
                httpx.AsyncClient, transport=httpx.MockTransport(hub_listener)
            ),
            Timeout=httpx.Timeout,
            HTTPError=httpx.HTTPError,
        ),
    )
    builder = AgentBuilder()
    config = SimpleNamespace(coding_mode=SimpleNamespace(enabled=False))

    async def stream_one(payload):
        assert grant not in repr(payload)
        toolkit = await builder.build_toolkit(config)
        assert await toolkit.get_tool("search_enterprise_knowledge") is None
        tool = await toolkit.get_tool("query_enterprise_jira")
        if tool is not None:
            assert tool.is_read_only
            result = await tool.call(project="OPS", issue="OPS-7")
            yield f"data: {result.content[0].text}\n\n"
        else:
            yield "data: no enterprise tools\n\n"

    workspace = SimpleNamespace(
        channel_manager=SimpleNamespace(
            get_channel=AsyncMock(
                return_value=SimpleNamespace(
                    stream_one=stream_one,
                    resolve_session_id=lambda **args: "fixture",
                )
            )
        ),
        chat_manager=SimpleNamespace(
            get_or_create_chat=AsyncMock(
                side_effect=lambda *args, **kwargs: SimpleNamespace(
                    id=uuid4().hex,
                    name="Existing chat",
                    last_finished_at=True,
                    meta={},
                )
            ),
            mark_chat_finished=AsyncMock(),
            can_start_run=AsyncMock(return_value=True),
        ),
        task_tracker=TaskTracker(reconnect_grace_seconds=0),
    )
    monkeypatch.setattr(
        console, "get_agent_for_request", AsyncMock(return_value=workspace)
    )
    app = FastAPI()
    app.include_router(console.router, prefix="/api")
    body = {
        "input": [
            {
                "role": "user",
                "type": "message",
                "content": [
                    {"type": "text", "text": "Read OPS-7"},
                ],
            }
        ]
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime"
    ) as client:
        reply = await client.post(
            "/api/console/chat",
            json=body,
            headers={
                TURN_HEADER: grant,
                "X-QwenPaw-Runtime-Token": "runtime-boundary",
            },
        )
        assert "Authorized fixture ticket" in reply.text
        assert grant not in reply.text
        reply = await client.post(
            "/api/console/chat", json=body, headers={TURN_HEADER: grant}
        )
        assert "no enterprise tools" in reply.text
        reply = await client.post(
            "/api/console/chat",
            json=body,
            headers={
                "X-QwenPaw-Runtime-Token": "runtime-boundary",
            },
        )
        assert "no enterprise tools" in reply.text
