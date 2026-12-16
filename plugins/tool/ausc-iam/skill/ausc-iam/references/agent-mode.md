# Agent 身份模式（`mdp_` 票）

agentctl 还有另一套身份体系「Agent 身份模式」：密钥为 SM2 / Ed25519，调用时必须用私钥对每个请求做 DPoP 签名，使用的是 `mdp_` 绑定票，依赖服务端的 `/api/agent-auth/*` 接口。

**先确认服务端支持再用**：当前 IAM 主线没有实现 `/api/agent-auth/*`（配套的是另一条开发分支）。拿不准时让用户问管理员；用户明确说要走 Agent 身份模式时才用本章的命令。日常接入一律用 `SKILL.md` 主流程的调用对象模式（`obj_` 指纹），那套不依赖这些接口。

## 与主流程的区别

- 这组命令**没有 JSON 输出**，是给人看的普通文本，参数解析也宽松：不认识的参数会被静默忽略，缺参数时会等待键盘输入。所以必须把必需参数一次给全，并且不要期望从输出里稳定地解析字段。
- 部分输出**可能含一次性密钥或票据明文**（如旧模式注册的私钥、导入的 `mdp_` 票）。不要把这些输出原样贴进对话：需要留存时重定向到 0600 文件，只把文件路径告诉用户。

## 命令一览

| 命令 | 作用 | 必需参数 |
|---|---|---|
| `agentctl agents` | 列出本地已注册的 Agent 与 `mdp_` 票据状态 | 无 |
| `agentctl profile <名称>` | 查看指定档案（**会连 `mdp_` 票明文一起打印**） | 档案名 |
| `agentctl register --generate --server <地址> --agent <agentId> --issuer <签发者>` | 注册（本地生成密钥） | `--profile <档案名>`、`--alg SM2\|ED25519`、`--process <进程名>` 可选 |
| `agentctl import-token --profile <名称> --token <mdp_票据>` | 导入管理端签发的 `mdp_` 票 | 票据明文会出现在命令行里 |
| `agentctl verify --profile <名称>` | 用 `mdp_` 票调 `/mcp ping` 验证全链路 | 无 |
| `agentctl mcp-call --profile <名称> --method <方法> --params '<JSON>'` | 通用 MCP JSON-RPC 调用 | — |
| `agentctl push --profile <名称> --type <类型> --payload <内容>` / `pull --profile <名称>` | 上报信息 / 拉取服务端消息 | — |
| `agentctl rotate --server <地址> --agent <agentId> --key-stdin` | 轮换密钥 | 旧私钥经 stdin 传入 |
| `agentctl wss --server <地址> --agent <agentId> --token <票据>` | WebSocket 常驻通道 | `mdp_` 票另需 `--dpop-nonce` |
| `agentctl sign` | 为外部客户端签名（stdin 输入 JSON：`privateKey` / `algorithm` / `text`） | 输入里有私钥 |
| `agentctl status --agent <agentId> --key <私钥Hex>` | 查看状态 | 私钥在命令行里，尽量别用 |
| `agentctl broker` | 前台启动签名 Broker（仅 Windows） | 无 |

`--server` 省略时使用 `agentctl config set server` 保存的默认地址；自签名证书可加 `--insecure`（需用户同意）。

## 需要给用户的提醒

- `--token`、`--key`、`--payload` 里的内容会进入 shell 历史和进程列表。票据能让模型持有即可调用，能走文件或 stdin 的就不要写在命令行上。
- `agentctl profile <名称>` 会把整份档案连同 `mdp_` 票明文一起打印出来，需要看状态用 `agentctl agents`（只显示票据状态）。
- `register`（不带 `--generate`）、`rotate`、`daemon`、`wss` 缺少 `--server` 或 `--agent` 时会**停下来等待键盘输入**；`sign` 从 stdin 读 JSON。在智能体环境里这表现为卡住：调用前把必需参数补全，确实卡住就终止它并检查参数。
