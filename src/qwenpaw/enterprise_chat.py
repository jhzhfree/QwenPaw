"""Private Hub-to-runtime contract for employee chat tools."""

TURN_HEADER = "X-QwenPaw-Enterprise-Turn"
QUERY_ID_HEADER = "X-QwenPaw-Enterprise-Query-Id"
QUERY_ID_PATTERN = r"^[0-9a-f]{32}$"
QUERY_PHASES = frozenset(
    {
        "admission",
        "runtime_start",
        "forward",
        "runtime_response",
        "session_recheck",
        "completed",
    }
)
TURN_PURPOSE = "enterprise-query-turn"
TURN_TTL_SECONDS = 300
TOOL_PATH = "/api/hub/enterprise-chat"
QUERY_PATH = "console/enterprise-query"
QUERY_CONTRACT_PATH = f"{QUERY_PATH}/contract"
QUERY_CONTRACT_HEADER = "X-QwenPaw-Enterprise-Query-Contract"
MANAGED_QUERY_CONTRACT = "managed-model-v1"
PROJECT_CONTRACT_HEADER = "X-QwenPaw-Enterprise-Project-Contract"
PROJECT_QUERY_CONTRACT = "project-query-v1"
MAX_TOOL_RESULT_BYTES = 24_000
