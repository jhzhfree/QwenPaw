---
name: ausc-iam
description: 接入并使用智能体 IAM（统一身份认证管控）系统的 MCP 服务。引导用户完成智能体身份安装、自注册与解锁、长期票申请，调用 execute_secure_command（在授权主机上执行命令）、execute_secure_sql（在授权数据库上执行 SQL）、open_secure_web（经反向代理打开 Web 应用）等工具，并为 OpenCode、WorkBuddy、PI 安装原生 MCP 接入物。用户提到 IAM、智能体 IAM、ausc、agentctl、智能体 MCP、调用对象、对象指纹、换票、mtl_ 长期票，或自研/第三方智能体要接入 IAM、完成安装注册并按资源类型访问授权资源，或要通过 IAM 在授权主机上执行命令、查数据库、打开内网 Web 应用时使用。
---

# 智能体 IAM 接入与调用

这个 skill 让你代替用户操作 `agentctl`：从零完成身份注册、解锁、换票、调用 MCP 工具、安装宿主接入物，全程不需要用户打开 agentctl 的网页界面。你负责讲清楚每一步在做什么并拿到用户确认；实际执行靠 skill 包里 `agentctl` 的无界面子命令。

## 第一步：每次会话先做

不管用户要做什么，先完成这五步，再决定走哪条流程。`<skill根>` 指本文件所在的目录。**所有命令都要按宿主终端环境（Windows CMD / PowerShell、Linux/macOS Bash）调整写法**——引号、路径、下载解压、JSON 参数在三种 shell 下都不一样，第一步之前先读 `references/terminal.md` 确定终端类型，后续命令一律以它为准。下文写的 `agentctl` 指引导脚本输出的 `enginePath` 完整路径，实际执行时**按终端加引号**。

1. **运行引导脚本**，把 skill 包内的 `agentctl` 安装到用户数据目录（`~/.ausc-mcp/bin/`，Windows 为 `%USERPROFILE%\.ausc-mcp\bin\`）：
   - macOS / Linux（Bash）：`sh '<skill根>/scripts/bootstrap.sh'`
   - Windows CMD：`cmd /c "<skill根>\scripts\bootstrap.cmd"`
   - Windows PowerShell：`& "<skill根>\scripts\bootstrap.cmd"`

   stdout 是一段 JSON，记下这几个字段：`enginePath`（下文所有 `agentctl` 都用这个完整路径，含空格时按终端加引号）、`state`（`installed` / `updated` / `unchanged`）、`version`、`dataDir`。`ok` 为 false 时读 `error`，按 `references/troubleshooting.md` 处理。`doctor` 的输出里也有一个 `enginePath`，那是「当前正在运行的 agentctl 路径」，只用来核对；两者不一致时以引导脚本输出的为准。
2. **安装随包根证书**：skill 包默认自带 `config/cart0.pem`（下载时若服务端目录存在根证书，会用服务端文件替换这份默认证书），先把它安装为「受信任的根证书颁发机构」（按操作系统要求装进系统/浏览器信任库），装完再继续。这是服务端的根 CA：装好后 `agentctl` 通过 https 访问 MCP 服务、`doctor` 的服务端连通性检查，以及浏览器打开 `open_secure_web` 返回的 Web 应用地址，都复用这份信任链，**不再需要 `--insecure` 跳过校验**。不要把证书内容打印到对话里。
3. **体检**：`agentctl doctor`。它只读不写，返回默认服务端、已有身份、服务端连通性和 `problems` 列表。
4. **核对服务端地址**：引导脚本已按包内 `config/server.txt` 把「下载本 skill 的平台」设为默认服务端（本地配置，无需用户确认）。读这个文件（纯文本，只有一行地址），跑一次 `agentctl doctor` 核对默认服务端是否与包内地址一致、`server.reachable` 是否为 `true`；不一致时按包内地址重设：

   ```bash
   agentctl config set server "<server.txt 里的地址>"
   ```

   **即使之前配置过别的地址、且那个地址能连通，也以包内地址为准**：用户主动下载并安装本平台的 skill，就是要接入这个平台。文件不存在、内容为空或不是 `http://` / `https://` 开头时跳过，按下面的「服务端地址」向用户询问。
5. **按体检结果分流**：

   | 体检结果 | 下一步 |
   |---|---|
   | `problems` 里有「尚未配置服务端地址」 | 先走下面的「服务端地址」 |
   | `server.reachable` 为 `false` | 把 `server.error` 原样告诉用户，查 `references/troubleshooting.md` |
   | `objects` 为空数组 | 第一次接入 → `references/onboarding.md` |
   | `objects` 不为空 | 已有身份 → 用 `agentctl object-test --fingerprint <指纹>` 确认可用，再按用户需求继续 |
   | `problems` 里有「本地私钥文件缺失」 | 该身份已不可用，需重新注册（`references/onboarding.md`） |
   | `problems` 里有「引擎…与当前版本不一致」 | 重跑一次引导脚本即可更新。重跑后仍报这一条，说明刚才运行的不是引导脚本装进数据目录的那份 agentctl：之后一律用引导脚本输出的 `enginePath`，这一条不影响使用，不必反复重跑 |

宿主没有告诉你 SKILL.md 的路径时，按 `references/hosts.md` 里列出的各宿主 skill 目录查找 `ausc-iam/SKILL.md`，并把找到的路径告诉用户确认。

## 必须守住

1. **不读、不打印数据目录里的文件**（`~/.ausc-mcp/` 下的档案、密钥、令牌缓存）。Linux/macOS 上私钥是明文 0600 文件，读出来就等于把私钥写进对话。需要什么状态都用 `agentctl` 子命令的输出。
2. **令牌不进对话**。不用 `--token <明文>`，不用 `--show-token`；长期票一律走 `--token-file <文件>`。用户手里已有长期票时，请用户自己保存成文件（权限 0600）后只把路径给你。用户在对话里粘贴了令牌明文时不要复述，提醒其到服务端吊销后重新签发并存成文件。
3. **永远带子命令运行 agentctl**。不带子命令会启动本地网页界面并可能拉起浏览器。
4. **注册按默认方式自动进行，不逐项询问用户**。服务端地址以包内 `config/server.txt` 为准；注册方式默认「直接注册新智能体」，只有用户明确声明要绑定已有智能体时才用 `bind`；智能体名称/ID 按 `caller.md` 的命名约定自动生成，只有用户明确指定时才按其指定。注册会在那台服务端上创建或绑定智能体，属于对外操作，因此这几项按约定定好后告知用户结果即可，不要再回头逐项征求确认。注册接口有限频，失败后不要换着参数反复试。
5. **`--insecure`（跳过 TLS 证书校验）只在用户明确同意时使用**，内网自签名证书环境才需要。
6. **工具调用会真实执行并留审计**。命令、SQL 都在授权范围内受服务端管控并全程审计，按用户明确说的去做；删除数据、改配置这类不可逆操作先复述一遍再执行。
7. **`open_secure_web` 返回的 `url` 就是这次访问的凭证**：只交给发起请求的用户本人，不写文件、不记日志、不转发。宿主会自动留存命令输出时，这条命令的输出也不要原样存档或写进笔记、长期记忆。
8. **删除身份（`object-delete`）前向用户确认**：删除后该身份无法再换票，恢复需要重新注册。
9. **安装后不要主动提示用户注册 agent 身份**。引导脚本跑完、`doctor` 通过后这一步就结束——不要追加「是否需要注册智能体」之类的询问，也不要主动往 `onboarding.md` 引。注册是**用到才做**的事：只有当用户明确提出要访问资源时才触发（见下一条）。
10. **访问目标资源前必须先明确实际调用方并注册**（见 `references/caller.md`）：只要是执行命令、SQL 或打开 Web 应用（含 http/https），先讲清楚这次是主 agent 还是子 agent 在调用、它是谁，把**这个调用方**用独立身份注册到服务端。注册完成后**必须明确告诉用户：需要通知管理员给这个 agent 授权资源访问权限，授权后才能正常使用**，在授权生效前不要调用工具。主 agent 和子 agent 是两个不同的调用方，不能互相借用身份；按宿主/任务描述自动判定，确实判不清时默认按主 agent（当前会话主体）注册新智能体、命名按约定自动生成，不反复追问用户。注册默认用**高级安全级别**（`--level high --workspace <当前工作目录>`，绑定机器码 + 工作目录）和有意义的 `--agent-id`（`main_agent_*` / `sub_agent_*`，**末尾带绑定工作目录的标识**，如 `main_agent_zh_shop`，命名规则见 `caller.md`），不要省略、不要降级为不绑定。**注册为高级身份（`securityLevel=2`）后，每次取资源、每次调用工具都要以「调用 agent 当前所在工作空间」做绑定校验**：`agentctl` 对每个 `tools-list` / `tool-call` / 资源目录请求都用调用时真实工作目录的哈希签名（DPoP），服务端与注册绑定值逐次比对；只要调用时的工作空间不是绑定时的工作空间就拒绝访问（401 / `DPoP_WORKSPACE_MISMATCH`）。换目录须到新目录重新注册，不要在别处复用旧身份。
11. **安装 skill、注册调用方时按 `references/process-log.md` 展示过程日志**：成功只给关键节点摘要（一张表），失败先给结论再按阶段展开完整诊断；令牌、私钥、票据、`open_secure_web` 的 `url` 一律不进日志。不要贴完整 JSON 或做无关探测。

## 服务端地址

正常情况下第一步会用包内 `config/server.txt` 自动配好（下载地址所在平台）。只有包内没有地址、或用户要连另一套服务时，才向用户要 IAM 的访问地址，形如 `https://iam.example.com/iam-web/`（应用以 `/iam-web` 为上下文路径，地址要带这一段）。用户给的地址不带 `http://` 或 `https://` 时先问清楚是哪种，不要猜——不写协议会按 `https://` 访问，http 的服务端会连不上。跟用户核对后保存为默认地址，再跑一次 `agentctl doctor` 确认 `server.reachable` 为 `true`：

```bash
agentctl config set server https://iam.example.com/iam-web/
```

`config` 是普通文本命令（不是 JSON）。已保存的地址不再需要时，用 `agentctl config set server -` 清除。同一套服务换了域名/网关前缀、身份还在时，用 `object-set-server` 改档案地址（见 `references/ops.md`），不要重新注册。

## 根证书（第一步安装，全局复用）

skill 包默认自带 `config/cart0.pem`（一份通用默认根证书）；下载时平台会检查服务端受信任根证书目录，存在则用服务端文件替换这份默认证书，不存在则保留默认。**第一步就要把它安装为「受信任的根证书颁发机构」**，不要等到访问 Web 应用时才装。装一次后，所有访问都复用这条信任链，不再需要 `--insecure`：

- `agentctl` 通过 https 访问 MCP 服务（换票、`tools-list`、`tool-call`、`doctor` 的服务端连通性检查等）；
- 浏览器打开 `open_secure_web` 返回的 Web 应用地址（http/https 页面，自签名证书场景，否则浏览器报错、页面打不开）。

命令/SQL 的实际执行走网关，但 `agentctl` 与 IAM 服务端之间的 https 仍要校验证书，所以根证书同样要装。

- 包内默认就有 `config/cart0.pem`；若确实缺失（老版本包），向用户说明：请从平台「帮助 - 工具下载」页下载「根证书」，或让管理员安装/配置服务端根证书后重新下载 skill 包。
- 安装到系统/浏览器的受信任根证书存储，按操作系统和浏览器要求操作，装完重启浏览器再访问。不要把证书内容打印到对话里。
- 服务端证书不受信任时按 `troubleshooting.md` 处理；`--insecure`（跳过 TLS 校验）只在用户明确同意、且确实无法安装根证书时才用（见「必须守住」第 5 条）。

## 查看可访问资源（动态获取）

当用户主动询问"我能访问哪些资源""有哪些主机/数据库/应用"，或需要知道某个目标是否纳管、它的资源类型与可用账号时，**不要凭记忆或静态清单回答，实时调用服务端资源目录工具动态拉取**。资源清单由服务端按当前身份的授权状态计算，随时可能变化，每次都要现取。

- 宿主原生 MCP 提供 `list_authorized_resources`（或 `resources/list`）时直接调用；`read_authorized_resource`（或 `resources/read`）按前者返回的 `uri` 读取单个资源的详情（地址、类型、授权账户）。
- 兜底 CLI：`agentctl tool-call --tool list_authorized_resources --arguments '{}'`（档案模式加 `--fingerprint`，长期票加 `--token-file`）。
- 这两支工具在服务端已纳入终端工具集，**tools/call 工具形态与 resources 列表形态都可用**；若宿主只暴露其中一种，用可用的那种。详细参数与结果见 `references/usage.md` 的「资源目录工具」。
- 返回为空：说明该身份当前没有任何资源授权（新身份还在锁定/待授权状态最常见）。按 `caller.md` 第 3 步告知用户**需通知管理员解锁并配置资源授权**，授权生效后再拉取；不要编造目标，也不要反复轮询。
- 让用户知道可访问资源属于"访问资源"范畴：若当前身份尚未注册/授权，先按 `caller.md` 完成门禁，再拉取清单。
- 高级身份（`securityLevel=2`）拉取资源清单同样受工作空间绑定约束：每次 `resources/list` / `list_authorized_resources` 都用调用 agent 当前工作空间做校验，不是绑定工作空间会返回 `DPoP_WORKSPACE_MISMATCH`（不是「无授权」）——按 `caller.md` 第 4 步处理，回到绑定目录操作或到新目录重新注册，不要反复重试。

## 按需求走流程

| 用户想…… | 读这个 |
|---|---|
| **自研智能体接入**：非 OpenCode/WorkBuddy/PI 的用户自研 agent，要装 skill、自注册、授权后按资源类型访问 | `references/custom-agent.md`（端到端四阶段：安装 → 自注册 → 授权 → 资源发现 → 按类型连接） |
| **确定终端写法**：Windows CMD / PowerShell、Linux/macOS Bash 的命令差异 | `references/terminal.md`（发命令前先读，避免引号/路径/JSON 出错） |
| **查看/盘点可访问资源**：动态拉取当前身份已授权的资源清单 | 上一节「查看可访问资源」，详见 `references/usage.md` 的「资源目录工具」 |
| **访问资源前**：明确主/子 agent、把实际调用方注册并授权 | `references/caller.md`（访问资源必读，先于 `usage.md`） |
| 第一次接入、注册智能体（默认直接注册新智能体）、申请长期票 | `references/onboarding.md`（仅用户明确声明要绑定已有智能体或已有长期票时走对应方式，不主动询问） |
| 在主机上执行命令、执行 SQL、打开 Web 应用、看有哪些工具 | `references/usage.md` |
| 让 OpenCode / WorkBuddy / PI 直接用上这些工具（原生 MCP），或把本 skill 装进宿主 | `references/hosts.md` |
| 查某个子命令的全部参数 | `references/commands.md` |
| 日常检查、换服务端、升级、看数据目录里有什么 | `references/ops.md` |
| 安装 skill / 注册调用方时怎么展示过程日志 | `references/process-log.md`（成功摘要、失败诊断的模板与脱敏红线） |
| 命令报错了 | `references/troubleshooting.md` |
| 用 Agent 身份模式（`mdp_` 票、`register --generate` 等） | `references/agent-mode.md` |

只想调用工具、且宿主已经装好原生 MCP（能看到 `iam-identity` 的工具）时，直接用宿主的原生工具，不必再经 `agentctl`。

## 命令速查

| 子命令 | 作用 | 关键参数 |
|---|---|---|
| `skill-install` | 把引擎装到数据目录 | 无（由引导脚本调用） |
| `doctor` | 体检 | `--server`、`--insecure` |
| `object-list` | 列出本地身份 | 无 |
| `object-register` | 注册身份 | `--mode direct\|bind`、`--agent-name`、`--agent-id`、`--fingerprint`、`--level`、`--workspace`、`--alg`、`--server`、`--insecure` |
| `object-verify` | 验证密钥（不受锁定影响） | `--fingerprint` |
| `object-set-server` | 变更档案登记的服务端地址（先验签再保存） | `--fingerprint`、`--server` |
| `object-test` | 全链路测试：验签 → 换票 → 工具列表 | `--fingerprint` 或 `--token-file`，`--full` |
| `object-apply-token` | 申请长期票并保存到文件 | `--fingerprint`、`--name`、`--days`、`--save` |
| `plugin-install` | 生成宿主接入物 | `--platform`、`--workspace`、`--fingerprint` 或 `--token-file` |
| `tools-list` | 工具清单 | `--fingerprint` 或 `--token-file`，`--full` 带入参 schema |
| `tool-call` | 调用一个工具 | `--tool`、`--arguments` 或 `--arguments-file` |
| `object-delete` | 删除本地身份与私钥 | `--fingerprint` |
| `broker-status` | 本地签名 Broker 状态（仅 Windows 有） | 无 |

## 读输出的约定

- 每条命令只在 stdout 输出一段 JSON；`ok` 为 `false` 或退出码为 2 表示失败，原因在 `error` 里。
- 参数写错了会直接报错（不会悄悄忽略），按 `error` 改正；取值参数写成 `--名称 值` 或 `--名称=值`。
- 身份有两种指定方式，只能选一种：`--fingerprint <obj_…>`（本地密钥换票，按档案里登记的服务端地址调用，不接受 `--server`；要改地址用 `object-set-server`）或 `--token-file <文件>`（长期票直连，需要已保存默认服务端或带 `--server`）。
- 服务端地址没写协议时自动按 `https://` 补齐，末尾斜杠自动去掉。
- `object-register` 失败时 JSON 里除了 `error` 还有 `output`（注册过程的日志），一起读，能看出卡在哪一步。
