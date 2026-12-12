"""Exercise isolated enterprise questions through the real agent tool loop."""

import base64
import json
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse
from fastapi import FastAPI

from qwenpaw.app.routers import enterprise_query
from qwenpaw.enterprise_chat import (
    MANAGED_QUERY_CONTRACT,
    QUERY_CONTRACT_HEADER,
    QUERY_CONTRACT_PATH,
    QUERY_PATH,
    TOOL_PATH,
    TURN_HEADER,
)
from qwenpaw.runtime import enterprise_tools
from qwenpaw.runtime.builder import AgentBuilder


class QueryModel(ChatModelBase):
    def __init__(self):
        super().__init__(None, "fixture", self.Parameters(), stream=False)
        self.formatter = SimpleNamespace(supported_input_media_types=set())
        self.initial_inputs = []

    async def count_tokens(self, *args, **kwargs):
        return 1

    async def __call__(self, messages, tools=(), **kwargs):
        if len(messages) == 2:
            assert {tool["function"]["name"] for tool in tools} == {
                "query_enterprise_jira"
            }
            self.initial_inputs.append(messages[-1].get_text_content())
            return ChatResponse(
                content=[
                    ToolCallBlock(
                        id="lookup",
                        name="query_enterprise_jira",
                        input='{"project":"OPS","issue":"OPS-7"}',
                    )
                ],
                is_last=True,
            )
        last = json.dumps(messages[-1].model_dump(), ensure_ascii=False)
        evidence = (
            "Authorized fixture ticket"
            if "Authorized fixture ticket" in last
            else "Fabricated answer after denial"
        )
        return ChatResponse(content=[TextBlock(text=evidence)], is_last=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("managed_model", [None, "a" * 32])
async def test_query_requires_fresh_results_and_never_reuses_previous_context(
    monkeypatch,
    managed_model,
):
    grant = (
        base64.urlsafe_b64encode(
            json.dumps(
                {"services": ["jira"], "model_id": managed_model}
            ).encode(),
        ).decode()
        + ".test"
    )
    monkeypatch.setenv("QWENPAW_RUNTIME_INTERNAL_TOKEN", "runtime-boundary")
    monkeypatch.setenv("QWENPAW_HUB_MODEL_TOKEN", "listener-credential")
    monkeypatch.setenv("QWENPAW_HUB_MODEL_URL", "http://hub.test")
    model = QueryModel()
    requests = []

    def hub_listener(request):
        assert request.url.path == TOOL_PATH + "/jira"
        assert request.headers[TURN_HEADER] == grant
        assert request.headers["Authorization"] == "Bearer listener-credential"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(
                200, json={"summary": "Authorized fixture ticket"}
            )
        return httpx.Response(200, json={"code": "ASSET_UNAVAILABLE"})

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
    config = SimpleNamespace(
        agents=SimpleNamespace(
            profiles={"fixture": SimpleNamespace(enabled=True)}
        ),
    )
    monkeypatch.setattr(enterprise_query, "load_config", lambda: config)
    monkeypatch.setattr(
        enterprise_query,
        "load_agent_config",
        lambda _: SimpleNamespace(
            backend="qwenpaw",
            template_id=None,
            fallback_policy=SimpleNamespace(enabled=True),
        ),
    )

    def build_model(_builder, profile, slot):
        assert not profile.fallback_policy.enabled
        if managed_model is None:
            assert slot is None
        else:
            assert slot.provider_id == "hub-managed"
            assert slot.model == managed_model
        return model, None

    monkeypatch.setattr(AgentBuilder, "build_model", build_model)
    app = FastAPI()
    app.include_router(enterprise_query.router, prefix="/api")
    app.state.multi_agent_manager = None
    endpoint = f"/api/{QUERY_PATH}"
    auth = {TURN_HEADER: grant, "X-QwenPaw-Runtime-Token": "runtime-boundary"}
    body = {"agent_id": "fixture", "question": "Read OPS-7"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime"
    ) as client:
        contract_path = f"/api/{QUERY_CONTRACT_PATH}"
        assert (await client.get(contract_path)).status_code == 401
        contract = await client.get(
            contract_path,
            headers={"X-QwenPaw-Runtime-Token": "runtime-boundary"},
        )
        assert contract.status_code == 204
        assert (
            contract.headers[QUERY_CONTRACT_HEADER] == MANAGED_QUERY_CONTRACT
        )
        assert (await client.post(endpoint, json=body)).status_code == 401
        assert (
            await client.post(
                endpoint, json=body, headers={TURN_HEADER: grant}
            )
        ).status_code == 401
        assert (
            await client.post(
                endpoint, json={**body, "session_id": "old-chat"}, headers=auth
            )
        ).status_code == 422
        assert (
            await client.post(
                endpoint, json={**body, "agent_id": "other"}, headers=auth
            )
        ).status_code == 404
        reply = await client.post(endpoint, json=body, headers=auth)
        assert reply.json() == {"answer": "Authorized fixture ticket"}
        assert reply.headers["Cache-Control"] == "private, no-store"
        denied = await client.post(
            endpoint,
            json={**body, "question": "Read OPS-7 again"},
            headers=auth,
        )
        assert denied.status_code == 403
        assert "Authorized fixture ticket" not in denied.text
        assert "Fabricated answer" not in denied.text
    assert requests == [{"project": "OPS", "issue": "OPS-7"}] * 2
    assert model.initial_inputs == ["Read OPS-7", "Read OPS-7 again"]
