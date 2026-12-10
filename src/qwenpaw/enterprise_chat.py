"""Private Hub-to-runtime contract for employee chat tools."""

TURN_HEADER = "X-QwenPaw-Enterprise-Turn"
QUERY_ID_HEADER = "X-QwenPaw-Enterprise-Query-Id"
TURN_PURPOSE = "enterprise-query-turn"
TURN_TTL_SECONDS = 300
TOOL_PATH = "/api/hub/enterprise-chat"
QUERY_PATH = "console/enterprise-query"
MAX_TOOL_RESULT_BYTES = 24_000
