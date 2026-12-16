# 调用工具

**前置门禁（必做，仅访问资源时触发）**：安装 skill 后不要主动注册或提示注册；只有用户要访问资源（服务器命令、数据库、Web 应用 http/https）时才按 `caller.md` 明确这次是主 agent 还是子 agent 在调用，把**实际调用方**用独立身份注册到服务端（默认直接注册新智能体，用户明确声明要绑定已有智能体时才用 bind），并明确告知用户**需通知管理员给该 agent 授权资源访问权限，授权生效后才能正常使用**。主 agent 和子 agent 是两个调用方，不能互相借用身份；没完成这一步不要调用工具。**注册为高级身份（`securityLevel=2`）后，每次获取资源、调用工具都以调用 agent 当前所在工作空间做绑定校验，非绑定工作空间一律拒绝（401 / `DPoP_WORKSPACE_MISMATCH`）**。

两种调法，按宿主情况选：

1. **宿主已有原生 MCP**（工具列表里能看到 `iam-identity` 的 `execute_secure_command` 等）：直接调用宿主的原生工具，本文件其余内容只用来了解参数和错误含义。
2. **没有原生 MCP**：用 `agentctl tools-list` / `tool-call`。这是兜底方式，每次调用都是一条独立命令。

下面命令里的 `agentctl` 指引导脚本输出的 `enginePath`。**命令要按宿主终端调整引号与路径写法**（见 `terminal.md`）：命令行里 `enginePath` 含空格要加引号，`--arguments` 的 JSON 在 Windows 下改用 `--arguments-file`，避免单/双引号被 shell 吃掉。

两种身份写法通用于本章所有命令：

- 档案模式：`--fingerprint <obj_…>`
- 长期票模式：`--token-file <令牌文件> --server https://iam.example.com/iam-web/`（已保存默认服务端时可省略 `--server`）

## 1. 先看有哪些工具

```bash
agentctl tools-list --fingerprint <obj_…>
```

默认每个工具只给名称和一行简介（省上下文）；要自己拼参数时加 `--full` 拿到完整的入参 schema：

```bash
agentctl tools-list --fingerprint <obj_…> --full
```

`tools` 是服务端下发的 MCP 工具（含资源目录工具 `list_authorized_resources`、`read_authorized_resource`），`clientTools` 是资源目录工具的 resources 列表形态。看不到某个工具，通常是这张身份的工具集里没有它（管理员在服务端「身份管控」里配置），不是本机的问题。

## 资源目录工具（动态获取可访问资源）

服务端的资源清单按当前身份的授权状态实时计算，用户想了解"能访问哪些资源"时必须现取，不要凭记忆或静态清单回答。资源目录工具有两种等价形态，宿主提供哪种就用哪种：

| 形态 | 工具/方法 | 用途 |
|---|---|---|
| 工具形态 | `list_authorized_resources` | 列出该身份已授权的全部资源（名称、类型、IP、授权账户） |
| 工具形态 | `read_authorized_resource`（入参 `uri`） | 读取单个资源详情，`uri` 取自上面返回的 `uri` 字段 |
| resources 形态 | `resources/list` / `resources/read` | 原生 MCP 宿主的等价方法，语义与上面两支工具一致 |

CLI 兜底调用（档案模式，Bash 写法；Windows 下 `--arguments` 改用 `--arguments-file`，见 `terminal.md`）：

```bash
agentctl tool-call --fingerprint <obj_…> --tool list_authorized_resources --arguments '{}'
agentctl tool-call --fingerprint <obj_…> --tool read_authorized_resource --arguments '{"uri":"ausc://resource/<资源ID>"}'
```

- `list_authorized_resources` 返回 `resources[]`，每项含 `uri`、`name`、`title`、`description`；把 `uri` 交给 `read_authorized_resource` 拿到 IP、资源类型与授权账户清单，再据此拼 `execute_secure_command` / `execute_secure_sql` / `open_secure_web` 的 `targetIp` 与 `account`。
- 返回空 `resources[]`：该身份当前无有效授权（新身份未解锁/未配授权最常见）。按 `caller.md` 第 3 步告知用户需通知管理员解锁并配置资源授权，授权生效后再拉，不要编造目标或反复轮询。
- 具备「MCP 能力发布」权限的管理员身份调用时返回全部纳管资源（管理视图）；普通智能体身份只返回自己的授权资源（个人视图）。
- 高级身份（`securityLevel=2`）拉资源清单也受工作空间绑定约束：每次 `list_authorized_resources` / `resources/list` 都用调用 agent 当前工作空间做 DPoP 校验，不是绑定工作空间会返回 `DPoP_WORKSPACE_MISMATCH`（不是「无资源」），按 `caller.md` 第 4 步处理。

## 2. 调用一个工具

```bash
agentctl tool-call --fingerprint <obj_…> --tool execute_secure_command --arguments '{"targetIp":"10.0.0.5","command":"uptime"}'
```

参数复杂时先写成 JSON 文件再传，避免 shell 引号把 JSON 弄坏（Windows PowerShell 尤其会吃掉双引号）：

```bash
agentctl tool-call --fingerprint <obj_…> --tool execute_secure_sql --arguments-file ./args.json
```

`args.json` 是一个 JSON 对象（就是工具的 `arguments`），调用完记得删掉临时文件。

### 读结果

- 命令级失败：退出码 2、`ok: false`，原因在 `error`（验票失败、工具不在工具集内等）。
- 工具级失败：`ok: true` 但 `isError: true`——MCP 约定工具执行失败也返回成功，错误消息在 `result.content[0].text`。
- 成功：优先读 `result.structuredContent`（结构化结果）；没有这个字段时读 `result.content[].text`（文本结果）。
- 调用会真实执行并留审计；需要等一会儿的命令（如 `timeoutSeconds` 较大）期间不要重复发起。

## 3. 工具一览

下面几张参数表是内置工具的常见形态，服务端可以调整工具的参数定义。**拼参数前先看 `tools-list --full`，两边不一致时以 `--full` 的输出为准**，不要照表硬拼。

### execute_secure_command——在授权主机上执行命令

| 参数 | 必填 | 说明 |
|---|---|---|
| `targetIp` | 是 | 目标主机 IP 或精确主机名 |
| `command` | 是 | 要执行的命令（≤4096） |
| `account` | 否 | 登录账号；目标只有一个授权账号时可省略，多个时必须指定 |
| `timeoutSeconds` | 否 | 1–300，默认 30 |
| `resourceType` / `protocol` | 否 | 默认 `unix` / `ssh2` |

成功结果：`stdout`、`stderr`、`timedOut`、`truncated`、`durationMs`。`exitStatus` 恒为 `-1`（经网关中转取不到真实退出码），判断成败看 `stderr` 和输出内容。

### execute_secure_sql——在授权数据库上执行单条 SQL

| 参数 | 必填 | 说明 |
|---|---|---|
| `targetIp` | 是 | 目标数据库主机 IP 或主机名 |
| `databaseType` | 是 | `mysql`、`postgresql`、`oracle`、`mssql`、`dm`、`kingbase` 等 |
| `sql` | 是 | **单条** SQL（≤4096） |
| `account` | 否 | 数据库账号；规则同上 |
| `timeoutSeconds` | 否 | 1–300，默认 30 |
| `maxRows` | 否 | 1–1000，查询返回行数上限，默认 100 |

成功结果：查询返回 `columns`、`rows`（`updateCount` 为 -1）；增删改返回 `updateCount`（受影响行数）。`truncated: true` 表示结果被 `maxRows` 或 1MB 上限截断。

### open_secure_web——经 IAM 反向代理打开 Web 应用

| 参数 | 必填 | 说明 |
|---|---|---|
| `targetIp` | 是 | Web 应用在平台登记的 IP 或精确域名（资源类型须为「Web应用系统」）。只填 IP 或域名，不带协议、端口、路径 |
| `account` | 否 | 应用账户；规则同上 |
| `path` | 否 | 应用内的访问路径，以 `/` 开头，可带查询串。省略时打开资源登记的 Web 应用地址，未登记时为 `/` |
| `ttlSeconds` | 否 | 访问地址有效期（秒），60–604800；省略取服务端默认（28800），填大了按服务端配置和授权剩余时间封顶 |

用户给出的是完整网址（如 `http://10.0.0.9:8080/app/`）时：`targetIp` 只取其中的主机部分（`10.0.0.9`），协议和端口由资源登记的地址决定；要打开具体页面就把 `/app/` 填进 `path`，只想打开应用首页就省略 `path`。

成功结果里最重要的是 `structuredContent.url`：把它原样交给**发起请求的用户本人**去浏览器打开。地址里的 `warpgate-sid` 就是这次访问的凭证——第一个用它访问应用的浏览器（或程序）持有这次会话，别的浏览器不能复用，超过有效期后失效。不要改写、不要写进文件或日志、不要转发给他人（见 `SKILL.md`「必须守住」第 7 条）。

### 应急工具与第三方工具

`execute_emergency_command`、`execute_emergency_sql` 需要服务端开启应急开关且身份的工具集里有；`*_thirdparty` 版工具在接入第三方平台后才出现。它们不在 `tools-list` 里就不要调用。

## 4. 工具返回的常见错误

| `content[0].text` 里出现 | 含义 | 怎么做 |
|---|---|---|
| `Multiple authorized accounts are available…` | 目标有多个授权账号 | 向用户确认后补 `account` |
| `No authorized account is available…` | 当前身份对该目标没有有效授权 | 请用户在服务端申请授权，或确认授权时间窗 |
| `Insufficient scope: mcp:xx is required` | 令牌范围不含该工具 | 长期票需在签发时勾选对应范围；档案模式默认全范围，出现此错误说明服务端限制了身份工具集 |
| `Tool not granted for this access key: …` | 工具不在该身份的工具集内 | 找管理员在「身份管控」里加上该工具 |
| `Command execution timed out` | 超过 `timeoutSeconds` | 适当调大（上限 300）后重试 |
| `JDBC driver for xx is not available…` | 服务端没有该数据库驱动 | 找管理员 |
| `Resource not unique` | 目标匹配到多个资源 | 换更精确的 IP 或主机名 |
| `open_secure_web 尚未配置…` | 服务端未配置反向代理票据密钥 | 找管理员 |
| `打开 Web 应用失败: …` | 资源或授权校验未通过 | 消息里带具体原因，转述给用户 |
| `DPoP_WORKSPACE_MISMATCH` / `invalid_dpop_proof`（401） | 高级身份调用时工作空间与绑定不一致 | 调用 agent 当前工作目录不是注册绑定目录，不是授权或网络问题；回到绑定目录调用，或到新目录重新注册身份，见 `caller.md` 第 4 步，不要换身份硬试 |
