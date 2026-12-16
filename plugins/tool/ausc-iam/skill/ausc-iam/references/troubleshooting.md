# 排障

排查顺序固定：先看命令输出的 `error`（`object-register` 另看 `output`），再到下表找原因；拿不准就跑 `agentctl doctor` 和 `agentctl object-test --fingerprint <指纹>`，把两者的结果对照本文件。需要管理员处理的问题，给用户一份可以直接转述的说明：**服务端地址、智能体 ID、指纹**（指纹是公开标识，可以发给管理员；私钥和令牌不行）。

## 引导脚本

| 现象 / `error` | 原因 | 怎么做 |
|---|---|---|
| `skill 包内找不到 agentctl：…` | 压缩包没解压完整，或目录结构被改动 | 重新解压，保持 `ausc-iam/scripts/`、`ausc-iam/bin/` 的结构 |
| `macOS 拦截了未签名的 agentctl（隔离属性）` | 浏览器下载的文件被 macOS 打了隔离标记 | 征得用户同意后执行它给出的命令：`xattr -d com.apple.quarantine "<skill根>/bin/darwin-<架构>/agentctl"`，再重跑引导脚本。不要自作主张执行 |
| `引擎已复制到 … 但无法运行`，含 `bad CPU type` | 架构不匹配（Intel 包跑在 Apple 芯片上或反之） | 换对应架构的包：Apple 芯片 / ARM 服务器用 `arm64`，其余用 `amd64` |
| `覆盖 … 失败（该路径的 agentctl 正被客户端运行时无法覆盖…）` | Windows 下数据目录里的引擎正被 MCP 客户端运行着 | 关闭 WorkBuddy / PI / OpenCode 后重跑引导脚本 |
| `不支持的操作系统` / `不支持的 CPU 架构` | 包内没有这个平台的二进制 | 当前只提供 Windows、macOS、Linux 三种系统，amd64 与 arm64 两种架构 |

## 服务端连不上（`doctor` 的 `server.reachable` 为 `false`）

| `error` 里的关键词 | 原因 | 怎么做 |
|---|---|---|
| `connection refused` | 地址或端口不对，服务没启动 | 和用户核对服务端地址 |
| `服务器接口不可用（…）：HTTP 404` | 地址缺了或多了一层路径 | 地址必须带 `/iam-web` 上下文路径，如 `https://iam.example.com/iam-web/` |
| `tls: first record does not look like a TLS handshake`（常附带「地址里没有写协议，已按 https:// 访问」） | 服务端是 http，地址却被当成 https 访问：地址没写协议，或写成了 `https://` | 向用户确认协议；把地址改成 `http://…` 重新保存。是某个身份档案登记的地址不对时用 `object-set-server` |
| `server gave HTTP response to HTTPS client` | 相反：服务端是 https，地址写成了 `http://` | 改成 `https://…` |
| `certificate signed by unknown authority` / `x509` | 内网自签名证书 | 用户同意后在命令上加 `--insecure`；注册时带上会记进档案，之后不必重复 |
| `i/o timeout` / `no such host` | 网络不通、没连 VPN、DNS 解析不了 | 请用户确认网络；换一个可达地址要先 `object-set-server` |
| `尚未配置服务端地址` | 没保存默认地址，也没传 `--server` | `agentctl config set server <地址>` |

## 注册（`object-register`）

| `error` | 原因 | 怎么做 |
|---|---|---|
| `智能体名称已存在，请更换名称` | 直接注册时名称重复 | 换一个 `--agent-name` |
| `注册请求过于频繁，请稍后再试` | 服务端限频（每指纹、每 IP） | 等一两分钟再试，不要连着重试 |
| `调用对象不存在` | 绑定模式的指纹在这台服务端上不存在 | 找管理员核对指纹和服务端地址 |
| `调用对象已完成注册；如私钥丢失请联系管理员重置注册` | 该指纹已经被注册过 | 管理员「重置注册」换发新指纹，或改用直接注册 |
| `该智能体已绑定其他身份…` | 身份与智能体一一对应，这个智能体已有身份 | 同上 |
| `智能体ID已存在: …` | 指定的 `--agent-id` 被占用 | 去掉 `--agent-id` 让终端自动生成 |
| `高级安全级别必须填写工作空间目录` | `--level high` 没带 `--workspace` | 补上已存在的目录 |
| `设备指纹计算失败：/etc/machine-id 与 IOPlatformUUID 均不可用` | 这台机器取不到设备标识（精简的 Linux、容器里常见），而本 skill 固定用 `high` 级别必须采集设备码 | 让机器具备 `/etc/machine-id`（或 macOS 的 IOPlatformUUID）后重试；不要去掉 `--level high` 绕过，也不要降到不绑定——如确需例外，请用户与管理员确认风险后再改参数 |

## 换票与调用（`object-test` / `tools-list` / `tool-call`）

| `error` 里的关键词 | 原因 | 怎么做 |
|---|---|---|
| `智能体已锁定` | 新注册的智能体默认锁定 | 请管理员在「智能体管理」里解锁，立即生效，然后再测一次 |
| `invalid_token`（HTTP 401） | 身份被停用或删除，长期票被吊销或过期 | 请用户到服务端核对状态 |
| `身份验证请求失败` / `dial tcp` | 服务端地址不可达 | 见上面「服务端连不上」 |
| `本地未找到对象档案` | 指纹抄错，或还没在本机注册 | `agentctl object-list` 核对指纹 |
| `本地私钥不存在` | 私钥文件丢了 | 重新注册 |
| `MCP 服务未返回任何工具，请检查对象 scope 与服务端工具授权` | 这张身份的工具集是空的 | 请管理员在「身份管控」里给身份配置可用工具 |
| `Tool not granted for this access key` / `工具集白名单` | 工具不在身份的工具集里 | 同上；配置改动即时生效，不用重新换票 |
| `MCP 返回错误: Unknown tool` | 工具名不对 | 先 `tools-list` 看准确名称 |
| `MCP 返回错误: … is required …`，或 `isError: true` 且提示参数缺失、不合法 | 参数与工具实际的定义不符（缺必填项、参数名写错）；服务端的这类报错是英文，如 `targetIp is required` | 用 `tools-list --full` 核对参数名和必填项，不要照 `usage.md` 的表硬拼 |
| `未知参数 --xxx` / `必须用 --tool 指定…` | agentctl 自己的参数写错 | 按 `error` 改正；对照 `commands.md` |
| 工具结果是 `isError: true` | 工具自己执行失败 | 错误消息在 `result.content[0].text`，对照 `usage.md` 第 4 节 |

## 长期票（`object-apply-token`）

| `error` | 怎么做 |
|---|---|
| `令牌名称已存在` | 换 `--name` |
| `--days 须为 1 到 30 的整数` | 有效期上限 30 天 |
| 申请时提示锁定 | 先解锁，同上 |
| `读取令牌文件失败` / `令牌文件为空` | `--token-file` 指向的文件不存在或为空，向用户核对路径 |

## 宿主接入物（`plugin-install`）与宿主里看不到工具

| 现象 | 怎么做 |
|---|---|
| `引擎尚未安装到数据目录：请先执行 agentctl skill-install` | 先跑引导脚本 |
| `不支持的平台：仅 opencode / workbuddy / pi` | 其他宿主手工写通用 stdio 配置（`hosts.md`） |
| `工作空间目录不存在` | `--workspace` 要指向已经存在的目录 |
| `解析 …mcp.json 失败` / `OpenCode 配置合并失败：解析 … 失败` | 宿主原有的配置文件不是合法 JSON；备份后请用户确认再修。合法的已有配置不会被覆盖，只会合并进 `iam-identity` 相关的条目 |
| 装好了但宿主里没有 `iam-identity` 的工具 | 重启宿主；PI 要在打开该目录后授予项目信任；WorkBuddy 要重启以重新加载 `~/.workbuddy/mcp.json` |
| 宿主里调用报锁定 | 智能体未解锁，解锁后无需重装 |
| OpenCode 返回 `locked: true` | 解锁后重新执行一次同样的 `plugin-install` |

## Skill 本身

| 现象 | 怎么做 |
|---|---|
| 用户已经把 skill 放进宿主，但宿主没自动用它 | 让用户在对话里明确提到「IAM 接入」，或按 `hosts.md` 的方式强制加载（OpenCode `@ausc-iam`、PI `/skill:ausc-iam`） |
| 用户手里只有单独下载的 `agentctl`，没有 skill 包 | 可以照常使用本 skill：把环境变量 `AUSC_AGENTCTL_BIN` 指向那个二进制再跑引导脚本。Bash：`AUSC_AGENTCTL_BIN=~/Downloads/agentctl sh '<skill根>/scripts/bootstrap.sh'`；PowerShell：`$env:AUSC_AGENTCTL_BIN="$env:USERPROFILE\Downloads\agentctl.exe"; & "<skill根>\scripts\bootstrap.cmd"`；CMD：`set "AUSC_AGENTCTL_BIN=%USERPROFILE%\Downloads\agentctl.exe" && cmd /c "<skill根>\scripts\bootstrap.cmd"`。详见 `terminal.md` |
