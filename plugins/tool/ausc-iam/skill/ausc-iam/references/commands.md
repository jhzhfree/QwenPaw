# 无界面子命令参考

所有子命令共用一套约定：

- stdout 只输出一段 JSON；成功退出码 0，失败退出码 2 且 `ok` 为 `false`、原因在 `error`。
- 取值参数写 `--名称 值` 或 `--名称=值`，开关参数单独写 `--名称`。**不认识的参数直接报错**，不会悄悄忽略。
- 不读 stdin、不弹交互提示。
- 两种身份只能选一种：`--fingerprint`（档案模式，按档案登记的服务端调用，**不接受 `--server`**）或 `--token` / `--token-file`（长期票模式，用 `--server` 或已保存的默认服务端）。
- `--token-file` 兼容本程序写出的令牌文件和普通文本文件；报错信息只带路径，不带内容。
- 默认服务端地址的来源优先级：`--server` > `agentctl config set server` 保存的地址 > Windows 安装程序写入的地址。都没有就报「尚未配置服务端地址」，不会回退到任何内置地址。
- 服务端地址没写协议时自动按 `https://` 补齐，末尾斜杠自动去掉。按补齐后的地址访问失败时，`doctor` 和 `object-set-server` 的报错末尾会附一句协议提示（「地址里没有写协议，已按 https:// 访问…」）；带了协议的地址失败时不附。

下面的 `agentctl` 指引导脚本输出的 `enginePath`。标 ★ 的是 skill 流程里常用的。**命令要按宿主终端（Windows CMD / PowerShell、Linux/macOS Bash）调整写法**：`enginePath` 含空格要加引号，带 JSON 的 `--arguments` 在 Windows 下改用 `--arguments-file`——具体对照见 `terminal.md`。

## 身份与体检

### `agentctl doctor` ★

体检，只读不写。参数：`--server <地址>`、`--insecure`。

| 输出字段 | 含义 |
|---|---|
| `version` / `os` / `arch` | 引擎版本与平台 |
| `enginePath` / `dataDir` / `credFile` | 当前引擎路径；数据目录；身份档案文件路径 |
| `defaultServer` / `serverSource` | 生效的默认服务端地址及其来源：`user`（config set 保存）、`install`（安装程序）、`arg`（本次 `--server`）、`unset` |
| `server.url` / `server.reachable` / `server.error` | 服务端地址、是否可达（`null` 表示没有地址可探测）、不可达的原因 |
| `objects[]` | 本地身份：`fingerprint`、`agentId`、`agentName`、`keyAlg`、`securityLevel`（0 未启用 / 1 初级 / 2 高级）、`server`、`insecure`、`pluginPath`、`workspaceDir`、`keyPresent`（本地私钥文件是否存在） |
| `problems[]` | 需要处理的事项，空数组表示一切就绪 |
| `installedEngine` | 数据目录里的引擎：`path`、`installed`、`upToDate` |
| `broker` | 本地签名 Broker：`supported`（仅 Windows 为 true）、`running`、`builtin`、`origin`，Windows 另有 `pipe` |

### `agentctl object-list` ★

本地身份列表，无参数。输出 `{ok, objects[], credFile}`，`objects[]` 的字段同 `doctor`（没有 `keyPresent`，要看私钥是否存在用 `doctor`）。

### `agentctl object-register` ★

注册身份。参数：`--mode`（必填，`direct` 或 `bind`）、`--agent-name`、`--agent-id`（仅 direct）、`--fingerprint`（仅 bind，必填）、`--level`（`basic` / `high`，省略为不绑定；**本 skill 固定用 `high`**）、`--workspace`（high 必填，已存在的目录）、`--alg`（`SM2` 默认 / `RSA2048`）、`--server`、`--insecure`。

`--level high --workspace <当前工作目录>` 是默认注册参数（绑定机器码 + 工作空间）；`--agent-id` 默认用 `main_agent_*` / `sub_agent_*` 且末尾带工作空间标识的有意义命名（如 `main_agent_zh_shop`）而非终端随机 `agt_` 串，约定见 `caller.md`。

成功输出：`fingerprint`、`agentId`、`agentName`、`objectName`、`keyAlg`、`securityLevel`、`locked`（仅 direct，恒为 true）、`workspaceHash` / `deviceHash`（启用了绑定时）、`output`（过程日志）。失败时同样带 `output`，和 `error` 一起看。

每次注册都重新生成一套密钥；注册失败不影响原有密钥文件。

### `agentctl object-verify` ★

参数：`--fingerprint`（必填）、`--insecure`。只验签，不换票，不受智能体锁定影响。输出 `fingerprint`、`agentId`、`agentName`、`server`、`securityLevel`、`message`。

### `agentctl object-test` ★

全链路测试：验签 → 换票 → 工具列表。参数：`--fingerprint` 或 `--token` / `--token-file`；长期票模式另需 `--server` 或默认服务端；`--insecure`（档案模式会自动沿用注册时的设置）；`--full` 输出带 schema 的完整工具定义。

输出：`mode`、`fingerprint`、`server`、`protocolVersion`、`supportedVersions`、`toolCount`、`tools[]`、`output`（人读的过程日志）、`error`。

### `agentctl object-apply-token` ★

用本地身份申请长期票并写入文件。参数：`--fingerprint`（必填）、`--name`（≤64 字符，同一智能体下不可重复，省略按时间戳命名）、`--days`（1–30，默认 7）、`--save <路径>`（默认 `<数据目录>/tokens/<名称>.token`）、`--insecure`、`--server`。

输出：`tokenName`、`scopes`、`expireTime`（毫秒时间戳）、`expireTimeText`、`savedTo`、`message`。**不含令牌明文**——不要用 `--show-token`，它会让明文出现在对话里。

### `agentctl object-set-server`

变更档案登记的服务端地址，用于同一套服务端换域名 / IP / 网关前缀。参数：`--fingerprint`（必填）、`--server <新地址>`（省略则取默认服务端）、`--insecure`。

先用本地私钥向新地址验签：通过才修改档案（输出 `changed: true`、`server`、`previousServer`）；地址与档案相同返回 `changed: false`；验证不过则退出码 2，档案保持原样，`error` 以「新地址上未能验证该身份，档案未修改：」开头说明原因。之后需要给已装过原生 MCP 的工作空间重新执行 `plugin-install`（接入物里记录的是旧地址）。

### `agentctl object-delete`

参数：`--fingerprint`（必填）。删除本地档案和私钥；服务端的对象仍在，之后可以重新注册或绑定恢复。输出 `fingerprint`、`privateKeyRemoved`、`message`。执行前必须向用户确认。

## 调用

### `agentctl tools-list` ★

参数：`--fingerprint` 或 `--token` / `--token-file`；长期票模式另需 `--server` 或默认服务端；`--insecure`；`--full`。

输出：`mode`、`fingerprint`（档案模式）、`server`、`protocolVersion`、`toolCount`、`tools[]`（`name`、`description`，加 `--full` 后有 `inputSchema`）、`clientTools[]`。

### `agentctl tool-call` ★

参数：`--tool`（必填）、`--arguments <JSON>` 或 `--arguments-file <文件>`（二选一，省略为 `{}`）；身份参数同 `tools-list`；`--insecure`。

输出：`tool`、`isError`、`result`（MCP 的 result：`content[]`、`structuredContent`）。失败时 `ok: false`，`error` 说明原因；长期票模式下服务端返回 JSON-RPC 错误时另有 `rpcCode`。

## 宿主接入

### `agentctl plugin-install` ★

参数：`--platform`（`opencode` / `workbuddy` / `pi`）、`--workspace`（省略为当前目录）、身份参数同 `tools-list`（档案模式沿用档案里登记的服务端地址，不接受 `--server`；长期票模式另需 `--server` 或默认服务端）、`--insecure`。

需要引导脚本已执行（引擎已装进数据目录）。输出：`platform`、`pluginDir`、`configFile`、`output`（含生效方式提示）、`error`；OpenCode 另有 `toolCount` 和 `locked`（智能体锁定时为 true，解锁后重新安装一次）。写入位置见 `hosts.md`。

## 引擎与本地状态

### `agentctl skill-install`

把当前运行的 agentctl 复制到 `<数据目录>/bin/agentctl[.exe]`，供接入物稳定引用。由引导脚本调用，无参数。输出 `state`（`installed` 首次 / `updated` 覆盖旧版本 / `unchanged` 已是同一版本）、`enginePath`、`version`、`dataDir`。重复执行安全；数据目录里的引擎正被 MCP 客户端运行时覆盖会失败，关掉客户端重试。

### `agentctl broker-status`

本地签名 Broker 状态，无参数，仅 Windows 有意义（高级安全级别下代理各工作空间的签名调用）。输出 `broker{supported, running, builtin, origin[, pipe]}`。

### `agentctl config set server <地址>` / `agentctl config show` ★

保存 / 查看默认服务端地址（保存在 `<数据目录>/settings.json`）。这两个是普通文本输出，不是 JSON；传 `-` 清除。地址带 `/iam-web` 上下文路径，末尾的斜杠会自动去掉。

## 常见报错

| `error` | 原因 |
|---|---|
| `未知参数 --xxx` / `无法识别的参数` | 参数名拼错或该命令不支持这个参数 |
| `参数 --xxx 需要一个值` | 取值参数后面漏了值（或下一个 token 以 `--` 开头） |
| `尚未配置服务端地址：…` | 没有 `--server` 也没保存默认地址 |
| `需要 --fingerprint…或 --token-file…指定调用身份` | 没给身份 |
| `--fingerprint 与 --token/--token-file 只能指定其中一个` | 两种身份同时给了 |
| `换票模式（--fingerprint）…不接受 --server` | 档案模式多传了 `--server`；要改地址用 `object-set-server` |
| `本地未找到对象档案: obj_…` | 指纹没在本机注册过，先 `object-list` 核对 |
| `本地私钥不存在: …` | 私钥文件丢失，需重新注册 |
| `--arguments 不是合法 JSON` | 参数 JSON 写错，或被 shell 引号弄坏，改用 `--arguments-file` |
| `引擎尚未安装到数据目录：请先执行 agentctl skill-install` | `plugin-install` 前没跑引导脚本 |
