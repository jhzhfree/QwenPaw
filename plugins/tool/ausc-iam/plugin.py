# -*- coding: utf-8 -*-
"""Agent IAM tool plugin for QwenPaw.

Registers thin wrappers around agentctl's headless subcommands and exposes the
bundled ``ausc-iam`` Skill. No local Web UI is started: agentctl is always
invoked with an explicit subcommand so it stays non-interactive.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any

from qwenpaw.plugins.sdk import PluginContext, PromptSpec, SkillSpec, ToolSpec
from qwenpaw.plugins.tools import ToolContext, ToolResult

try:  # loaded as a package (installed plugin)
    from .browser_bridge import (
        detect_mode as _bb_detect_mode,
        extract_first_url as _bb_extract_url,
        present as _bb_present,
        redact_urls as _bb_redact,
        stop_vnc as _bb_stop_vnc,
        vnc_status as _bb_vnc_status,
    )
except ImportError:  # loaded as a standalone module from source
    from browser_bridge import (  # type: ignore[no-redef]
        detect_mode as _bb_detect_mode,
        extract_first_url as _bb_extract_url,
        present as _bb_present,
        redact_urls as _bb_redact,
        stop_vnc as _bb_stop_vnc,
        vnc_status as _bb_vnc_status,
    )

_PLUGIN_DIR = Path(__file__).resolve().parent
_SKILL_DIR = _PLUGIN_DIR / "skill" / "ausc-iam"
_AGENTCTL = "agentctl.exe" if sys.platform.startswith("win") else "agentctl"
_MAX_OUTPUT_CHARS = 65536

_CONFIG_FIELDS = (
    {
        "name": "engine_path",
        "label": "agentctl path",
        "type": "text",
        "required": False,
        "placeholder": "/path/to/agentctl",
        "help": "Absolute path to agentctl. Defaults to bundled bin/, env QWENPAW_AUSC_AGENTCTL, or ~/.ausc-mcp/bin/.",
    },
    {
        "name": "workspace",
        "label": "Agent workspace",
        "type": "text",
        "required": False,
        "placeholder": "/path/to/workspace",
        "help": "Workspace to bind the IAM identity to; defaults to the plugin process working directory.",
    },
    {
        "name": "server",
        "label": "IAM server",
        "type": "text",
        "required": False,
        "placeholder": "https://host/iam-web",
        "help": (
            "Default IAM server. Written to agentctl config by iam_bootstrap and used by "
            "doctor, register and long-term-ticket calls; per-call 'server' overrides it. "
            "Fingerprint mode keeps using the server bound to the identity."
        ),
    },
    {
        "name": "insecure",
        "label": "Skip TLS verification",
        "type": "boolean",
        "required": False,
        "default": False,
        "help": "Only for explicitly approved self-signed environments.",
    },
    {
        "name": "browser_mode",
        "label": "Browser presentation mode",
        "type": "select",
        "required": False,
        "default": "auto",
        "options": ["auto", "desktop", "vnc", "off"],
        "help": (
            "How to show web pages to the user: auto picks desktop when the server has a display, "
            "otherwise vnc (Xvfb + noVNC); desktop needs a visible browser on the server; "
            "vnc gives the user a noVNC link to see and operate the page; off disables presentation."
        ),
    },
    {
        "name": "vnc_display",
        "label": "Virtual display",
        "type": "text",
        "required": False,
        "default": ":99",
        "help": "Xvfb display number used by vnc mode.",
    },
    {
        "name": "cdp_port",
        "label": "CDP port",
        "type": "number",
        "required": False,
        "default": 9222,
        "help": "Chromium remote debugging port used by vnc mode.",
    },
    {
        "name": "vnc_port",
        "label": "VNC port",
        "type": "text",
        "required": False,
        "default": "5900",
        "help": "x11vnc port used by vnc mode.",
    },
    {
        "name": "novnc_port",
        "label": "noVNC web port",
        "type": "number",
        "required": False,
        "default": 6080,
        "help": "Port serving noVNC; the user opens http://<server>:<port>/vnc.html.",
    },
)


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _truncate(text: str) -> str:
    if len(text) <= _MAX_OUTPUT_CHARS:
        return text
    return text[:_MAX_OUTPUT_CHARS] + "\n... [truncated]"


def _platform_dir() -> str:
    if sys.platform.startswith("win"):
        return "windows-amd64"
    os_name = "darwin" if sys.platform == "darwin" else "linux"
    machine = platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "amd64"
    return f"{os_name}-{arch}"


def _bundled_engine() -> str:
    return str(_SKILL_DIR / "bin" / _platform_dir() / _AGENTCTL)


def _workspace(args: dict[str, Any], ctx: ToolContext) -> str | None:
    value = str(
        args.get("workspace") or ctx.config.get("workspace") or "",
    ).strip()
    return value or None


def _engine_path(ctx: ToolContext) -> str:
    configured = ctx.config.get("engine_path")
    override = os.environ.get("QWENPAW_AUSC_AGENTCTL")
    skill_override = os.environ.get("AUSC_AGENTCTL_BIN")
    candidates = [
        configured,
        override,
        skill_override,
        _bundled_engine(),
        str(Path.home() / ".ausc-mcp" / "bin" / _AGENTCTL),
    ]
    seen = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise FileNotFoundError(
        "agentctl not found. Configure 'engine_path', set QWENPAW_AUSC_AGENTCTL "
        "or AUSC_AGENTCTL_BIN, or reinstall the plugin skill bundle; "
        f"also checked bundled {_bundled_engine()} and ~/.ausc-mcp/bin/.",
    )


def _identity_args(
    args: dict[str, Any],
    *,
    allow_server: bool = True,
    default_server: str | None = None,
) -> list[str]:
    fingerprint = str(args.get("fingerprint") or "").strip()
    token_file = str(args.get("token_file") or "").strip()
    if bool(fingerprint) == bool(token_file):
        raise ValueError(
            "Provide exactly one of 'fingerprint' (profile mode) or 'token_file' (long-term ticket mode).",
        )
    argv = (
        ["--fingerprint", fingerprint]
        if fingerprint
        else ["--token-file", token_file]
    )
    server = str(
        args.get("server") or default_server or "",
    ).strip()
    if allow_server and server and token_file:
        argv += ["--server", server]
    if _bool(args.get("insecure")):
        argv.append("--insecure")
    return argv


def _default_server(ctx: ToolContext) -> str | None:
    value = str(ctx.config.get("server") or "").strip()
    return value or None


def _browser_config(
    ctx: ToolContext,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    args = args or {}
    cfg = ctx.config

    def pick(key: str, default: Any) -> Any:
        return args.get(key) if key in args else cfg.get(key, default)

    return {
        "mode": str(pick("browser_mode", "auto") or "auto").strip().lower(),
        "display": str(pick("vnc_display", ":99") or ":99").strip(),
        "cdp_port": int(pick("cdp_port", 9222) or 9222),
        "vnc_port": int(pick("vnc_port", 5900) or 5900),
        "novnc_port": int(pick("novnc_port", 6080) or 6080),
    }


def _identity_schema(
    extra: dict[str, Any] | None = None,
    extra_required: list[str] | None = None,
) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "fingerprint": {
            "type": "string",
            "description": "Local IAM identity fingerprint (profile mode; does not accept --server).",
        },
        "token_file": {
            "type": "string",
            "description": "Path to a 0600 token file (long-term ticket mode).",
        },
        "server": {
            "type": "string",
            "description": "IAM server base URL, only used with token_file.",
        },
        "insecure": {
            "type": "boolean",
            "description": "Skip TLS verification; only for explicitly approved self-signed environments.",
        },
        "workspace": {
            "type": "string",
            "description": (
                "Working directory for DPoP workspace binding; defaults to the "
                "configured workspace or plugin cwd."
            ),
        },
    }
    if extra:
        properties.update(extra)
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
        "oneOf": [{"required": ["fingerprint"]}, {"required": ["token_file"]}],
    }
    if extra_required:
        schema["allOf"] = [{"required": extra_required}]
    return schema


async def _execute(
    ctx: ToolContext,
    argv: list[str],
    *,
    timeout: float = 30.0,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    json_output: bool = True,
) -> ToolResult:
    ctx.check_cancelled()
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        cwd=cwd,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            process.communicate(),
            timeout=timeout,
        )
    except asyncio.TimeoutError as exc:
        process.kill()
        await process.communicate()
        raise RuntimeError(f"agentctl timed out after {timeout:g}s") from exc
    except asyncio.CancelledError:
        process.kill()
        await process.communicate()
        raise
    ctx.check_cancelled()

    stdout = stdout_b.decode("utf-8", "replace")
    stderr = stderr_b.decode("utf-8", "replace")
    raw = stdout.strip() or stderr.strip()
    if not raw:
        payload: dict[str, Any] = {
            "ok": process.returncode == 0,
            "error": "agentctl produced no output",
        }
    else:
        if not json_output:
            return ToolResult.text(
                _truncate(raw),
                is_error=process.returncode != 0,
            )
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return ToolResult.text(_truncate(raw), is_error=True)
        payload = (
            parsed
            if isinstance(parsed, dict)
            else {"ok": True, "result": parsed}
        )

        failed = process.returncode != 0 or payload.get("ok") is False
        return ToolResult.text(
            _truncate(json.dumps(payload, ensure_ascii=False, indent=2)),
            is_error=failed,
        )

    failed = process.returncode != 0
    return ToolResult.text(
        _truncate(json.dumps(payload, ensure_ascii=False, indent=2)),
        is_error=failed,
    )


async def _run(
    ctx: ToolContext,
    argv: list[str],
    *,
    timeout: float = 30.0,
    workspace: str | None = None,
) -> ToolResult:
    return await _execute(
        ctx,
        [_engine_path(ctx), *argv],
        timeout=timeout,
        cwd=workspace,
    )


class AuscIamToolPlugin:
    """Expose agentctl headless commands and the ausc-iam Skill to QwenPaw."""

    def register(self, context: PluginContext) -> None:
        context.register_tool(
            ToolSpec(
                name="iam_doctor",
                description=(
                    "Check IAM status with agentctl doctor: engine path, server "
                    "reachability, local identities and pending problems. "
                    "Use when the user asks whether IAM/agentctl is installed, "
                    "configured or healthy."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "server": {"type": "string"},
                        "insecure": {"type": "boolean"},
                    },
                    "additionalProperties": False,
                },
                handler=self.doctor,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                tool_type="network",
                icon="🩺",
                timeout=30.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_object_list",
                description="List local IAM identities (fingerprints, agent IDs, security levels).",
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                handler=self.object_list,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="📇",
                timeout=20.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_object_verify",
                description="Verify a local IAM identity signature without exchanging a ticket.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "fingerprint": {"type": "string"},
                        "insecure": {"type": "boolean"},
                    },
                    "required": ["fingerprint"],
                    "additionalProperties": False,
                },
                handler=self.object_verify,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="✅",
                timeout=30.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_object_test",
                description=(
                    "Full IAM identity test: signature verification, ticket "
                    "exchange and tool discovery. Use before calling IAM tools."
                ),
                input_schema=_identity_schema(
                    {
                        "full": {
                            "type": "boolean",
                            "description": "Include tool schemas.",
                        },
                    },
                ),
                handler=self.object_test,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="🔎",
                timeout=90.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_tools_list",
                description="List IAM MCP tools available to the selected identity.",
                input_schema=_identity_schema(
                    {
                        "full": {
                            "type": "boolean",
                            "description": "Include input schemas.",
                        },
                    },
                ),
                handler=self.tools_list,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="🧰",
                timeout=60.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_call",
                description=(
                    "Call one IAM MCP tool such as execute_secure_command, "
                    "execute_secure_sql or open_secure_web. Requires confirm=true; "
                    "the user must have authorized the action and resource access."
                ),
                input_schema=_identity_schema(
                    {
                        "tool": {
                            "type": "string",
                            "description": "IAM MCP tool name.",
                        },
                        "arguments": {
                            "type": "object",
                            "description": "Arguments forwarded to the IAM tool.",
                        },
                        "confirm": {
                            "type": "boolean",
                            "description": "Must be true to acknowledge this is an intentional, audited call.",
                        },
                        "present": {
                            "type": "boolean",
                            "description": (
                                "For open_secure_web: open the returned URL in the visible browser "
                                "(or noVNC in headless mode) instead of echoing the one-time URL."
                            ),
                        },
                    },
                    ["tool", "confirm"],
                ),
                handler=self.call,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="🚀",
                timeout=180.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_token_apply",
                description=(
                    "Apply a long-term IAM ticket for an identity and save it to "
                    "a file. The tool output never contains the token itself."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "fingerprint": {"type": "string"},
                        "name": {"type": "string"},
                        "days": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 30,
                        },
                        "save": {"type": "string"},
                        "insecure": {"type": "boolean"},
                    },
                    "required": ["fingerprint"],
                    "additionalProperties": False,
                },
                handler=self.token_apply,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="🎫",
                timeout=60.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_object_delete",
                description=(
                    "Delete a local IAM identity and its private key. Requires "
                    "confirm=true; the server-side object is not removed."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "fingerprint": {"type": "string"},
                        "confirm": {"type": "boolean"},
                    },
                    "required": ["fingerprint", "confirm"],
                    "additionalProperties": False,
                },
                handler=self.object_delete,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="🗑️",
                timeout=30.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_bootstrap",
                description=(
                    "Install the bundled agentctl engine into the user data directory "
                    "and configure the default IAM server from the Skill's config/server.txt. "
                    "Use this first when IAM is not installed, before registration."
                ),
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                handler=self.bootstrap,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="📦",
                timeout=90.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_install_ca",
                description=(
                    "Return the bundled root CA path and platform-specific commands to "
                    "trust it. Certificate contents are never printed. Install once so "
                    "HTTPS MCP calls and Web apps work without --insecure."
                ),
                input_schema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                handler=self.install_ca,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="🔐",
                timeout=20.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_register",
                description=(
                    "Register an IAM identity with object-register (direct or bind mode) "
                    "so the agent gains access to the server's MCP tools, resources, "
                    "templates and prompts. Requires confirm=true because registration "
                    "creates a real, audited server-side identity."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "enum": ["direct", "bind"],
                            "description": (
                                "direct = create a new locked identity; bind = use a "
                                "server-pre-generated obj_ fingerprint."
                            ),
                        },
                        "agent_name": {"type": "string"},
                        "agent_id": {"type": "string"},
                        "fingerprint": {
                            "type": "string",
                            "description": "Required for bind mode.",
                        },
                        "level": {
                            "type": "string",
                            "enum": ["basic", "high"],
                            "default": "high",
                        },
                        "workspace": {"type": "string"},
                        "alg": {"type": "string", "enum": ["SM2", "RSA2048"]},
                        "server": {"type": "string"},
                        "insecure": {"type": "boolean"},
                        "confirm": {"type": "boolean"},
                    },
                    "required": ["mode", "confirm"],
                    "additionalProperties": False,
                },
                handler=self.register_identity,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                tool_type="network",
                icon="🪪",
                timeout=120.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_resources_list",
                description=(
                    "List all resources authorized for the selected IAM identity "
                    "(list_authorized_resources / resources/list). Use after registration "
                    "to discover what the agent can access."
                ),
                input_schema=_identity_schema(),
                handler=self.resources_list,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                tool_type="network",
                icon="🗂️",
                timeout=60.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_resource_read",
                description=(
                    "Read one authorized resource's details (address, type, accounts) "
                    "via read_authorized_resource / resources/read. The uri comes from iam_resources_list."
                ),
                input_schema=_identity_schema(
                    {
                        "uri": {
                            "type": "string",
                            "description": "Resource URI returned by iam_resources_list.",
                        },
                    },
                    ["uri"],
                ),
                handler=self.resource_read,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                tool_type="network",
                icon="📄",
                timeout=60.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_mcp_call",
                description=(
                    "Call any IAM MCP JSON-RPC method with the object identity, e.g. "
                    "prompts/list, prompts/get or resources/templates/list, to discover "
                    "server-provided prompts and templates beyond tools and resources."
                ),
                input_schema=_identity_schema(
                    {
                        "method": {
                            "type": "string",
                            "description": "MCP method, e.g. prompts/list, prompts/get, resources/templates/list.",
                        },
                        "params": {
                            "type": "object",
                            "description": "JSON-RPC params object; defaults to {}.",
                        },
                    },
                    ["method"],
                ),
                handler=self.mcp_call,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                tool_type="network",
                icon="🧩",
                timeout=60.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_browser_status",
                description=(
                    "Detect whether the IAM plugin can show web pages to the user: desktop mode "
                    "(visible server browser) or vnc mode (headless server + noVNC link). "
                    "Returns dependency status and install hints. Use before presenting a Web app."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "enum": ["auto", "desktop", "vnc", "off"],
                            "description": "Override browser_mode for this call.",
                        },
                    },
                    "additionalProperties": False,
                },
                handler=self.browser_status,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                icon="🖥️",
                timeout=30.0,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="iam_browser_open",
                description=(
                    "Open an http(s) page for the user to see and keep operating. Chooses desktop "
                    "browser or a VNC-backed browser automatically (configurable), and returns a "
                    "noVNC link in headless mode. The URL is never echoed back or written to logs. "
                    "Use for open_secure_web URLs or any Web app the user must interact with."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "http/https URL to present.",
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["auto", "desktop", "vnc", "off"],
                            "description": "Override browser_mode for this call.",
                        },
                        "vnc_display": {"type": "string"},
                        "cdp_port": {"type": "number"},
                        "vnc_port": {"type": "number"},
                        "novnc_port": {"type": "number"},
                        "stop_vnc": {
                            "type": "boolean",
                            "description": "Stop the VNC stack instead of opening a page.",
                        },
                    },
                    "required": [],
                    "additionalProperties": False,
                },
                handler=self.browser_open,
                config_fields=_CONFIG_FIELDS,
                enabled=True,
                tool_type="network",
                icon="🌐",
                timeout=90.0,
            ),
        )
        context.register_prompt(
            PromptSpec(
                name="ausc-iam-external-access",
                text=(
                    "## Agent IAM 外部资源访问\n"
                    "当用户要求访问外部资源（命令、数据库、Web 应用、受限文件等）时，先用 "
                    "`iam_doctor` 检查 IAM 状态；若尚未注册身份，依次用 `iam_bootstrap` 安装引擎并配置服务端、"
                    "`iam_install_ca` 安装随包根证书，然后经用户确认后用 `iam_register`（需 confirm=true）完成注册。"
                    "注册后用 `iam_tools_list` 发现可用 MCP 工具，用 `iam_resources_list` / "
                    "`iam_resource_read` 获取资源清单与详情；需要服务端提供的提示词或模板时用 "
                    "`iam_mcp_call`（如 prompts/list、resources/templates/list）。"
                    "执行真实、可审计的调用用 `iam_call` 且必须 confirm=true。"
                    "当用户希望看到并继续操作 Web 应用页面时：先用 `iam_browser_status` 确认可用模式，"
                    "再用 `iam_browser_open` 打开页面——服务器有可视浏览器时直接在服务器桌面打开，"
                    "无显示时自动启动 VNC 并返回 noVNC 链接给用户；先向用户说明情况。需要关闭时用 "
                    "`iam_browser_open` 的 stop_vnc=true 停止 VNC 栈。"
                    "`open_secure_web` 返回的 url 是一次性凭证：优先用 `iam_browser_open` 打开，工具不会回显该 url；"
                    "若确实要转发，只交给发起请求的用户本人，不要写入文件、日志或长期记忆。"
                    "令牌、私钥、证书内容不得打印到对话里。"
                ),
                priority=50,
            ),
        )
        context.register_skills(
            SkillSpec(
                directory="skill",
                enabled_by_default=True,
                channels=("all",),
            ),
        )

    async def doctor(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        argv = ["doctor"]
        server = str(
            args.get("server") or ctx.config.get("server") or "",
        ).strip()
        if server:
            argv += ["--server", server]
        if _bool(args.get("insecure", ctx.config.get("insecure"))):
            argv.append("--insecure")
        return await _run(ctx, argv, timeout=40.0)

    async def object_list(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        return await _run(ctx, ["object-list"], timeout=20.0)

    async def object_verify(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        argv = ["object-verify", "--fingerprint", str(args["fingerprint"])]
        if _bool(args.get("insecure", ctx.config.get("insecure"))):
            argv.append("--insecure")
        return await _run(ctx, argv, timeout=40.0)

    async def object_test(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        argv = [
            "object-test",
            *_identity_args(args, default_server=_default_server(ctx)),
        ]
        if _bool(args.get("full")):
            argv.append("--full")
        return await _run(
            ctx,
            argv,
            timeout=90.0,
            workspace=_workspace(args, ctx),
        )

    async def tools_list(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        argv = [
            "tools-list",
            *_identity_args(args, default_server=_default_server(ctx)),
        ]
        if _bool(args.get("full")):
            argv.append("--full")
        return await _run(
            ctx,
            argv,
            timeout=60.0,
            workspace=_workspace(args, ctx),
        )

    async def call(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        if not _bool(args.get("confirm")):
            return ToolResult.text(
                "iam_call requires confirm=true because IAM tool calls are real, audited actions. "
                "Confirm the user's intent before retrying.",
                is_error=True,
            )
        tool = str(args.get("tool") or "").strip()
        if not tool:
            return ToolResult.text("'tool' is required.", is_error=True)
        argv = ["tool-call", "--tool", tool]
        arguments = args.get("arguments") or {}
        argv += [
            "--arguments",
            json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
        ]
        argv += _identity_args(args, default_server=_default_server(ctx))
        result = await _run(
            ctx,
            argv,
            timeout=180.0,
            workspace=_workspace(args, ctx),
        )
        if tool == "open_secure_web" and not result.is_error:
            text = result.content[0].text if result.content else ""
            if _bool(args.get("present")):
                url = _bb_extract_url(text)
                if not url:
                    return ToolResult.text(
                        "open_secure_web 调用成功但未在输出中找到 http/https URL；"
                        "请检查 IAM 返回内容（不回显 url）。",
                        is_error=True,
                    )
                cfg = _browser_config(ctx, args)
                payload = await _bb_present(
                    url,
                    mode=cfg["mode"],
                    display=cfg["display"],
                    cdp_port=cfg["cdp_port"],
                    vnc_port=cfg["vnc_port"],
                    novnc_port=cfg["novnc_port"],
                )
                return ToolResult.text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    is_error=not payload.get("ok", False),
                )
            warning = (
                "\n\n注意：返回的 url 是本次访问凭证，仅转发给发起请求的用户；"
                "不要写入文件、日志或长期记忆。若希望直接打开给用户查看和操作，"
                "可对本次调用设置 present=true。"
            )
            return ToolResult.text(text + warning)
        return result

    async def token_apply(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        argv = [
            "object-apply-token",
            "--fingerprint",
            str(args["fingerprint"]),
        ]
        for key, flag in (("name", "--name"), ("save", "--save")):
            value = str(args.get(key) or "").strip()
            if value:
                argv += [flag, value]
        if "days" in args:
            argv += ["--days", str(int(args["days"]))]
        server = str(args.get("server") or _default_server(ctx) or "").strip()
        if server:
            argv += ["--server", server]
        if _bool(args.get("insecure", ctx.config.get("insecure"))):
            argv.append("--insecure")
        return await _run(
            ctx,
            argv,
            timeout=60.0,
            workspace=_workspace(args, ctx),
        )

    async def bootstrap(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        if sys.platform.startswith("win"):
            script = _SKILL_DIR / "scripts" / "bootstrap.cmd"
            argv = ["cmd", "/c", str(script)]
        else:
            script = _SKILL_DIR / "scripts" / "bootstrap.sh"
            argv = ["sh", str(script)]
        if not script.is_file():
            return ToolResult.text(
                f"bootstrap script not found: {script}",
                is_error=True,
            )
        env = os.environ.copy()
        env["AUSC_AGENTCTL_BIN"] = _bundled_engine()
        result = await _execute(ctx, argv, timeout=90.0, env=env)
        server = _default_server(ctx)
        if not server:
            return result

        # The bundled server.txt is a download-time placeholder (__AUSC_SERVER_URL__),
        # so bootstrap cannot set a real address. Apply the plugin-configured default
        # here, overriding any address saved earlier in ~/.ausc-mcp/settings.json.
        set_result = await _execute(
            ctx,
            [_engine_path(ctx), "config", "set", "server", server],
            timeout=30.0,
            json_output=False,
        )
        text = result.content[0].text if result.content else ""
        try:
            payload = json.loads(text)
            if not isinstance(payload, dict):
                payload = {"result": payload}
        except (json.JSONDecodeError, TypeError):
            payload = {"ok": not result.is_error, "output": text}
        if set_result.is_error:
            payload["ok"] = False
            payload["error"] = (
                "Engine installed but failed to apply plugin-configured server "
                f"'{server}': "
                + (
                    set_result.content[0].text
                    if set_result.content
                    else "no output"
                )
            )
        else:
            payload["defaultServer"] = server
            payload["serverSource"] = "plugin_config"
        return ToolResult.text(
            _truncate(json.dumps(payload, ensure_ascii=False, indent=2)),
            is_error=result.is_error or set_result.is_error,
        )

    async def install_ca(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        ca = _SKILL_DIR / "config" / "cart0.pem"
        if not ca.is_file():
            return ToolResult.text(
                "Bundled root CA config/cart0.pem is missing. Download it from the "
                "platform ('帮助 - 工具下载') or ask the administrator to reissue the Skill. "
                "Never print certificate contents into the conversation.",
                is_error=True,
            )
        if sys.platform.startswith("win"):
            steps = [
                f'certutil -addstore -f ROOT "{ca}"',
                "或在“管理计算机证书 → 受信任的根证书颁发机构”中导入这份 PEM。",
            ]
        elif sys.platform == "darwin":
            steps = [
                "sudo security add-trusted-cert -d -r trustRoot "
                f'-k /Library/Keychains/System.keychain "{ca}"',
            ]
        else:
            steps = [
                "sudo mkdir -p /usr/local/share/ca-certificates && "
                f'sudo cp "{ca}" /usr/local/share/ca-certificates/ausc-cart0.crt',
                "sudo update-ca-certificates",
            ]
        payload = {
            "ok": True,
            "caPath": str(ca),
            "install": steps,
            "note": (
                "安装到系统/浏览器信任库后重启浏览器；装好后 HTTPS 访问不再需要 --insecure。"
                "不要把证书内容打印到对话里。"
            ),
        }
        return ToolResult.text(
            json.dumps(payload, ensure_ascii=False, indent=2),
        )

    async def register_identity(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        if not _bool(args.get("confirm")):
            return ToolResult.text(
                "iam_register requires confirm=true because it creates a real, audited "
                "server-side identity. Confirm the user's intent before retrying.",
                is_error=True,
            )
        mode = str(args.get("mode") or "").strip()
        if mode not in {"direct", "bind"}:
            return ToolResult.text(
                "'mode' must be 'direct' or 'bind'.",
                is_error=True,
            )
        fingerprint = str(args.get("fingerprint") or "").strip()
        if mode == "bind" and not fingerprint:
            return ToolResult.text(
                "'fingerprint' is required in bind mode.",
                is_error=True,
            )
        argv = ["object-register", "--mode", mode]
        for key, flag in (
            ("agent_name", "--agent-name"),
            ("agent_id", "--agent-id"),
            ("fingerprint", "--fingerprint"),
        ):
            value = str(args.get(key) or "").strip()
            if value:
                argv += [flag, value]
        level = str(args.get("level") or "high").strip() or "high"
        argv += ["--level", level]
        workspace = _workspace(args, ctx) or os.getcwd()
        workspace_path = Path(workspace).expanduser()
        if level == "high":
            if not workspace_path.is_dir():
                return ToolResult.text(
                    f"high level requires an existing workspace directory: {workspace}",
                    is_error=True,
                )
            argv += ["--workspace", str(workspace_path)]
        alg = str(args.get("alg") or "").strip()
        if alg:
            argv += ["--alg", alg]
        server = str(
            args.get("server") or ctx.config.get("server") or "",
        ).strip()
        if server:
            argv += ["--server", server]
        if _bool(args.get("insecure", ctx.config.get("insecure"))):
            argv.append("--insecure")
        return await _run(
            ctx,
            argv,
            timeout=120.0,
            workspace=str(workspace_path),
        )

    async def resources_list(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        argv = [
            "tool-call",
            "--tool",
            "list_authorized_resources",
            "--arguments",
            "{}",
            *_identity_args(args, default_server=_default_server(ctx)),
        ]
        return await _run(
            ctx,
            argv,
            timeout=60.0,
            workspace=_workspace(args, ctx),
        )

    async def resource_read(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        uri = str(args.get("uri") or "").strip()
        if not uri:
            return ToolResult.text(
                "'uri' is required (from iam_resources_list).",
                is_error=True,
            )
        arguments = json.dumps(
            {"uri": uri},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        argv = [
            "tool-call",
            "--tool",
            "read_authorized_resource",
            "--arguments",
            arguments,
            *_identity_args(args, default_server=_default_server(ctx)),
        ]
        return await _run(
            ctx,
            argv,
            timeout=60.0,
            workspace=_workspace(args, ctx),
        )

    async def mcp_call(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        fingerprint = str(args.get("fingerprint") or "").strip()
        if not fingerprint:
            return ToolResult.text(
                "iam_mcp_call requires 'fingerprint' (object identity mode).",
                is_error=True,
            )
        method = str(args.get("method") or "").strip()
        if not method:
            return ToolResult.text(
                "'method' is required, e.g. prompts/list or resources/templates/list.",
                is_error=True,
            )
        params = args.get("params") or {}
        argv = [
            "object-call",
            "--fingerprint",
            fingerprint,
            "--method",
            method,
            "--params",
            json.dumps(params, ensure_ascii=False, separators=(",", ":")),
        ]
        return await _run(
            ctx,
            argv,
            timeout=60.0,
            workspace=_workspace(args, ctx),
        )

    async def browser_status(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        mode = (
            str(args.get("mode") or ctx.config.get("browser_mode") or "auto")
            .strip()
            .lower()
        )
        payload = _bb_detect_mode(mode)
        payload["vnc_runtime"] = _bb_vnc_status()
        return ToolResult.text(
            json.dumps(payload, ensure_ascii=False, indent=2),
        )

    async def browser_open(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        if _bool(args.get("stop_vnc")):
            payload = await _bb_stop_vnc()
            return ToolResult.text(
                json.dumps(payload, ensure_ascii=False, indent=2),
            )

        url = str(args.get("url") or "").strip()
        if not url:
            return ToolResult.text(
                "'url' is required (or set stop_vnc=true).",
                is_error=True,
            )
        cfg = _browser_config(ctx, args)
        payload = await _bb_present(
            url,
            mode=cfg["mode"],
            display=cfg["display"],
            cdp_port=cfg["cdp_port"],
            vnc_port=cfg["vnc_port"],
            novnc_port=cfg["novnc_port"],
        )
        return ToolResult.text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            is_error=not payload.get("ok", False),
        )

    async def object_delete(
        self,
        ctx: ToolContext,
        args: dict[str, Any],
    ) -> ToolResult:
        if not _bool(args.get("confirm")):
            return ToolResult.text(
                "iam_object_delete requires confirm=true. Deleting an identity removes its local private key.",
                is_error=True,
            )
        return await _run(
            ctx,
            ["object-delete", "--fingerprint", str(args["fingerprint"])],
            timeout=30.0,
        )


plugin = AuscIamToolPlugin()
