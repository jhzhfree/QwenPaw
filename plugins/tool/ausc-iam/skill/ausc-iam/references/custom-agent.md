# 自研智能体接入（端到端）

本 skill 是**纯文本操作指令**，不绑定 OpenCode / WorkBuddy / PI 这些现成宿主。用户自己开发的智能体（任意语言、任意框架）只要能执行命令行或 stdio，就能按本文件走完全流程：安装 → 自注册 → 授权 → 按资源类型连接。把 `SKILL.md` 与需要的 `references/*.md` 作为系统提示或检索知识加载进来即可，**唯一需要落地的程序是 skill 包里的 `agentctl`**。

下面所有命令都按 `terminal.md` 的终端环境调整写法（引号、路径、JSON 参数）；`agentctl` 指引导脚本输出的 `enginePath` 完整路径。

## 一、选集成形态

| 形态 | 怎么接 | 适用 |
|---|---|---|
| CLI 子进程（主路径） | 智能体按 `SKILL.md` / `commands.md` 调 `agentctl` 的无界面子命令，读 stdout 的 JSON | 任何能起子进程、读 stdout 的智能体；本 skill 全部流程都覆盖 |
| MCP stdio | 把 `agentctl mcp-stdio --fingerprint <指纹>` 作为 MCP server 挂进智能体，工具出现在原生工具列表 | 智能体原生支持 MCP stdio；配置片段见 `hosts.md`「通用 stdio 配置」 |
| 原生 HTTP MCP | 智能体自己实现 MCP 客户端，POST `/mcp` JSON-RPC，Bearer 带票据 | 完全自研的 MCP 客户端；协议与认证见 `MCP接口客户端调用文档` |

三种形态的认证、换票、审计链路完全一致（都走调用对象指纹 + 本地私钥签名换票）。**自研智能体首选 CLI 子进程**：不依赖宿主提供 MCP 能力，且 `doctor` / `object-test` 这类安装验证命令只有 CLI 形态有。

## 二、端到端四阶段

```
安装引擎 → 自注册身份 → 管理员授权 → 资源发现 → 按类型连接
 阶段1       阶段2         阶段3        阶段4a      阶段4b
```

智能体要把每个阶段的结果摘要给用户（模板见 `process-log.md`），令牌、私钥、`open_secure_web` 的 url 一律不进日志。

### 阶段 1：安装

1. 运行引导脚本（三端写法见 `terminal.md` 第 1 节），记下 stdout 的 `enginePath`、`version`、`dataDir`。这一步把包内 `agentctl` 装进数据目录，服务端地址已按包内 `config/server.txt` 配好。
2. **安装随包根证书**：skill 包默认自带 `config/cart0.pem`（下载时服务端若有根证书会替换它），先装进系统/浏览器信任库（详见 `SKILL.md`「根证书」章节）。装好后 `agentctl` 访问 https MCP 服务、浏览器打开 Web 应用都复用这条信任链，不需要 `--insecure`。
3. `agentctl doctor`：确认 `server.reachable` 为 `true`、`problems` 为空。地址或连通性问题按 `troubleshooting.md` 处理。
4. 到此为止。安装后**不要主动提示用户注册**——注册是"用到才做"的事，进入阶段 2 的前提是用户明确要访问资源。

### 阶段 2：自注册（用户明确要访问资源时才触发）

1. **先明确实际调用方**：这次是主 agent 还是子 agent 在调用。主 agent 与子 agent 是两个独立调用方，不能共用身份；按宿主/任务描述自动判定，判不清时默认按主 agent 注册、命名按约定自动生成，不反复追问用户（用户明确指定时按指定）。命名用语义化 ID、不带 uuid 后缀，且末尾带工作空间标识：`main_agent_<使用者>_<工作空间>` / `sub_agent_<职责>_<工作空间>`（约定见 `caller.md`）。默认走直接注册新智能体，只有用户明确声明要绑定已有智能体时才用 bind。
2. `agentctl object-list` 查本机是否已有该调用方的身份，有就复用，避免重复注册（注册接口有限频）。
3. **注册按约定自动执行**（服务端地址取包内配置、名称/ID 按 `caller.md` 约定生成、安全级别固定 `high`、工作目录取当前工作空间），不必逐项征求确认，完成后把结果告知用户即可：

   ```bash
   agentctl object-register --mode direct \
     --agent-name "main_agent_zh_shop" --agent-id "main_agent_zh_shop" \
     --level high --workspace "<当前工作目录绝对路径>"
   ```

   `--level high` 绑定机器码 + 工作目录，**本 skill 固定使用，不可降级**；三种接入方式（direct / bind / 长期票）见 `onboarding.md`。记下返回的 `fingerprint`、`agentId`、`agentName`、`securityLevel`（应为 2）、`locked`（新建恒为 true）。
   **工作目录绑定后不可换目录使用**：自研智能体每次获取资源（`list_authorized_resources` / `resources/list`）和调用工具的 DPoP 证明都会携带「调用 agent 当前所在工作目录」的哈希，服务端逐次与绑定值比对，调用时不是绑定工作空间就拒绝访问（401 / `DPoP_WORKSPACE_MISMATCH`）。确保智能体进程在绑定目录内运行，换工作目录须到新目录重新注册身份；不要在别的工作空间复用该指纹。
4. `agentctl object-verify --fingerprint <指纹>` 只验签、不受锁定影响，确认密钥匹配。

### 阶段 3：授权（管理员侧，智能体负责告知与等待）

新注册身份默认锁定，**注册不等于能用**。把下面这段转述给用户，请他去办，不要自己绕过：

> 智能体 `<agentName>`（`<agentId>`，指纹 `<fingerprint>`）已注册，默认锁定。请通知管理员在「智能体管理」里解锁，并在「身份管控」里配置可用工具与资源授权（授权角色 / 私有授权 / 工单，均可带时间窗）。授权生效前无法访问资源。

用户确认授权后，`agentctl object-test --fingerprint <指纹>` 验证：报「智能体已锁定」说明还没解锁；`tools` 里要有需要的工具。授权生效前不要反复轮询，也不要编造资源目标。

### 阶段 4a：资源发现（动态拉取，不要静态清单）

用户想访问资源、或问"能访问哪些资源"时，先调用资源目录工具拉清单（两形态等价，见 `usage.md`「资源目录工具」）：

```bash
agentctl tool-call --fingerprint <指纹> --tool list_authorized_resources --arguments-file args.json
```

返回 `resources[]`，每项有 `uri`、`name`、`description`（地址、类型、授权账户）。需要某个资源的地址/账号细节时，把 `uri` 交给 `read_authorized_resource`。**清单按当前身份的授权实时计算**，每次访问都现取。返回为空 = 该身份尚无资源授权，回阶段 3 告知用户，不要继续。

### 阶段 4b：按资源类型连接

从资源详情的"资源类型"判断属于哪一类，选对应工具、`targetIp` 与 `account`：

| 资源类型 | 工具 | 关键参数 |
|---|---|---|
| 主机（`unix` / `linux` / `windows` 等） | `execute_secure_command` | `targetIp` = 资源地址（主机 IP/域名），`command` = 用户要执行的命令，`account` 从授权账户选（只有一个可省略） |
| 数据库（`mysql` / `oracle` / `postgresql` / `dm` 等） | `execute_secure_sql` | `targetIp` = 数据库主机，`databaseType` = 资源类型，`sql` = **单条** SQL，`account` 同上 |
| Web 应用（`webapp`） | `open_secure_web` | `targetIp` = 资源地址中的**主机部分**，`path` = 地址中的路径部分，`account` 同上 |

**Web 资源的地址要拆开用**：资源目录里 webapp 的地址是完整入口「协议 + IP/域名 + URL」（如 `https://192.168.24.201/console`）。调用 `open_secure_web` 时 `targetIp` 只填主机 `192.168.24.201`（不带协议、端口、路径），把路径 `/console` 填进 `path`；协议和端口由平台登记的资源决定。返回的 `structuredContent.url` 原样交给发起请求的用户本人用浏览器打开（含一次性会话凭证，不写文件、不转发）；根证书已在安装阶段（第一步）装好，未装时按 `SKILL.md`「根证书」章节补装。

参数以 `agentctl tools-list --fingerprint <指纹> --full` 的实际 schema 为准，两边不一致时以 `--full` 为准，不要照表硬拼。调用结果按 `usage.md`「读结果」判断：`ok:false` 看 `error`，`ok:true` 但 `isError:true` 看 `result.content[0].text`，成功优先读 `result.structuredContent`。

## 三、自研智能体的特别约束

- **不读私钥/令牌文件**：数据目录（`~/.ausc-mcp/`，Windows 为 `%USERPROFILE%\.ausc-mcp\`）里是私钥与令牌缓存，一律通过 `agentctl` 子命令取状态，不要把文件内容读进模型上下文。
- **令牌不进对话**：不用 `--token <明文>`；长期票只走 `--token-file <文件>`，用户自己保管文件、只给路径。
- **注册按约定自动进行**：会真的在服务端创建智能体，有限频；参数一次给全，失败不要换参数反复试，完成后把结果告知用户。
- **权限与审计**：命令/SQL 会真实执行并全程审计；删除数据、改配置这类不可逆操作先向用户复述再执行。
- **调用方身份要一致**：一次任务里自始至终用阶段 2 判定的那个调用方指纹，工具调用、换票、审计都落到它身上；换主/子 agent 要重新走阶段 2。
- **装了原生 MCP 就直接用**：若智能体已挂上 `iam-identity` 的原生工具，阶段 4 直接用原生工具调用，不必再逐条跑 `agentctl`。

## 四、排障入口

安装/注册/授权/调用各阶段的常见错误与处置见 `troubleshooting.md`；命令参数见 `commands.md`；终端写法错误（`'sh' 不是内部命令`、JSON 被吃掉等）见 `terminal.md` 第 7 节。
