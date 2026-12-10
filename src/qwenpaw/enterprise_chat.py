"""Private Hub-to-runtime contract for employee chat tools."""

TURN_HEADER = "X-QwenPaw-Enterprise-Turn"
TURN_PURPOSE = "enterprise-chat-turn"
TURN_TTL_SECONDS = 300
TOOL_PATH = "/api/hub/enterprise-chat"
MAX_TOOL_RESULT_BYTES = 24_000
