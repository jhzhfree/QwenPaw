# 过程日志规范：安装 skill 与注册调用方

本 skill 有两个高频过程：**安装 skill**（下载 → 解压 → 放进宿主 → 引导 → 配地址 → 体检）和**注册调用方**（明确主/子 → 查重 → 注册 → 等授权 → 验证）。这两个过程必须在对话里按本规范展示过程日志，让用户一眼看到关键结果，失败时能拿到完整诊断。

## 通用规则

1. **成功时只给摘要**：一张关键节点表，不贴命令原文、不贴完整 JSON、不做无关探测。
2. **失败时先给结论、再展开诊断**：一句话说清哪一步失败、可能原因，然后按阶段列出该阶段的命令、关键输出和处置建议。
3. **脱敏红线**（与 `SKILL.md`「必须守住」一致）：令牌明文、私钥内容、`mtk_`/`mtl_` 票据、数据目录（`~/.ausc-mcp/`）里的文件内容、`open_secure_web` 返回的 `url` 一律不进日志。服务端地址（`config/server.txt` 的内容）、`agentId`、`agentName`、`obj_` 指纹可以记——它们不是机密，且便于管理员排障。
4. **只认命令的结构化输出**：成功/失败以 stdout 的 JSON（`ok`、`error`、各阶段字段）为准；命令里的 `output` 过程日志失败时贴出、成功时不贴。`config show` / `config set server` 是普通文本，只取需要的那一行。
5. **探测只发生在失败时**：下载失败才去试其它下载地址、对比其它平台；成功时不要做这些多余探测，浪费时间还让日志臃肿。

## 模板 A：skill 安装过程

### A1. 成功摘要（全部成功时用）

```
skill 安装完成
  下载        HTTP 200，<大小>，平台 <从 server.txt 读到的地址>
  包内容      <N> 个文件，<M> 个平台引擎
  安装位置    <宿主 skills 目录下的绝对路径>
  引导脚本    state=<installed|updated|unchanged>，引擎 <版本>（<enginePath>）
  服务端地址  <实际生效的地址及其来源：包内注入 / 用户已配置>
  体检        server.reachable=true，已有身份 <N> 个，problems 为空
```

若全部通过，到此即可，不要展开命令和文件清单。

### A2. 失败诊断（任一步失败时用）

先一句结论：`skill 安装失败在「<阶段>」：<一句话原因>。`

再按阶段列出，**只列已经执行到的阶段**，每个阶段一段：

```
【<阶段>】<成功 | 失败>
  命令：   <完整命令，含 URL/路径；不含令牌>
  结果：   <HTTP 状态码 / stdout 关键字段 / error>
  判断：   <这一步说明什么；失败时给可能原因>
  建议：   <下一步怎么做，引用 troubleshooting.md 的条目>
```

阶段按实际顺序取：`下载` → `解压与包内容` → `安装到 skills 目录` → `引导脚本` → `服务端地址` → `体检`。

各阶段必须记录的关键字段：

| 阶段 | 必记字段 | 失败的典型信号与含义 |
|---|---|---|
| 下载 | URL、HTTP 状态码、`Content-Type`、下载字节数 | 404 → 上下文路径或接口路径不对；200 但 `Content-Type` 是 HTML、字节数只有几十 KB → 下载到登录页而非 zip（可能没走匿名端点或反代重写）；`curl` 的 SSL 错误 → 自签名证书需 `-k`/`--insecure` |
| 解压与包内容 | ZIP 文件头魔数（`50 4B 03 04`）、条目数、是否含 `ausc-iam/SKILL.md` 与 `bin/<系统>-<架构>/` | 魔数不对 → 下载的不是 zip；缺 `bin/` → 压缩包不完整，重新下载 |
| 安装到 skills 目录 | 目标绝对路径、落盘文件数 | 路径不对 → 宿主加载不到，核对 `hosts.md` 里各宿主的目录约定 |
| 引导脚本 | `bootstrap` 的完整 stdout JSON：`ok`、`error`、`state`、`enginePath`、`version`、`dataDir` | `ok:false` 读 `error`；`skill 包内找不到 agentctl` → 包不完整；macOS 隔离属性 → 按 `troubleshooting.md` 给 `xattr` 命令；`bad CPU type` → 架构下错包 |
| 服务端地址 | `config/server.txt` 读到的地址、`doctor` 的 `serverSource` 与 `server.reachable` | 包内是占位符 `__AUSC_SERVER_URL__` → 该包不是从公共下载接口取的，向用户要地址；`reachable:false` → 按 `troubleshooting.md`「服务端连不上」逐条对 |
| 体检 | `doctor` 的 `ok`、`problems`、`server.error`、`objects` 数量 | 「引擎…与当前版本不一致」→ 用引导脚本输出的 `enginePath`，别重跑；`objects` 为空 → 走 `onboarding.md` |

**最容易踩的坑**：包内 `agentctl` 不支持 `doctor` / `object-*` 子命令（运行报「未知命令: doctor」，帮助里只有 `register|rotate|daemon|wss|...`）。这是**旧版引擎**——发布时 `dist/` 里的二进制没随源码更新。诊断时务必在引导阶段记录 `enginePath` 和 `version`，并实际跑一次 `doctor` 确认支持；不要只看版本号（新旧都叫 `1.0.0`）。处置：用当前源码重新编译并重新打包（见 `package-skill.sh`），或用 `AUSC_AGENTCTL_BIN` 指向支持这些子命令的引擎重跑引导脚本。

## 模板 B：agent 注册过程

### B1. 成功摘要（全部成功时用）

```
调用方注册完成
  调用方      <主 agent / 子 agent <名称>>
  身份匹配    <已有身份复用 | 新注册>
  agentId     <agentId>
  agentName   <agentName>
  指纹        <obj_ 指纹>
  安全级别    <2（高级：机器码 + 工作目录绑定）>
  绑定        设备码 <dev_ 前缀>、工作目录 <绝对路径>
  授权状态    <locked=true，待管理员解锁 | 已解锁且 object-test 通过>
```

注册后智能体默认锁定，这是**预期状态**，不是失败——摘要里写清楚"待管理员解锁"，并把 `agentId`、`agentName`、指纹给用户去办授权。

### B2. 失败诊断（任一步失败时用）

先一句结论：`调用方注册失败在「<阶段>」：<一句话原因>。`

再按阶段列出，**只列已经执行到的阶段**：

```
【<阶段>】<成功 | 失败>
  命令：   <完整命令，含 --agent-name/--agent-id/--level/--workspace；不含令牌>
  结果：   <stdout 关键字段 / error / output 过程日志>
  判断：   <这一步说明什么；失败时给可能原因>
  建议：   <下一步怎么做，引用 troubleshooting.md 的条目>
```

阶段按实际顺序取：`调用方判定` → `身份查重` → `注册` → `授权等待` → `验证`。

各阶段必须记录的关键字段：

| 阶段 | 必记字段 | 失败的典型信号与含义 |
|---|---|---|
| 调用方判定 | 判定的主/子类型、判定依据、名称与 ID | 判不清时默认按主 agent 注册、命名按约定自动生成，不反复追问用户；用户明确指定时按指定 |
| 身份查重 | `object-list` 里 `agentName`/`agentId` 是否匹配 | 已有身份却重复注册 → 浪费限频额度，改用已有指纹 |
| 注册 | 完整命令、`error`、`output`、`securityLevel`、`deviceHash`、`workspaceHash`、`locked` | 「智能体名称已存在」→ 换名字；「注册请求过于频繁」→ 等一两分钟，不要连试；「高级安全级别必须填写工作空间目录」→ 补 `--workspace`；「设备指纹计算失败」→ 该机器取不到设备标识，按 `troubleshooting.md` 处理，**不要去掉 `--level high` 绕过** |
| 授权等待 | `locked`、`agentId`、`agentName`、指纹 | 把转述给用户的授权说明原样记一段，便于用户照办 |
| 验证 | `object-test` 的 `ok`、`error`、`tools` 数量 | 「智能体已锁定」→ 授权未生效；「工具不在工具集」→ 请管理员配工具集；其余查 `troubleshooting.md` |

## 严禁写进日志的内容

- 令牌明文（`mtk_`/`mtl_`）、`--token <明文>`、令牌文件里的任何内容。
- 私钥、`~/.ausc-mcp/` 下任何文件的原文（档案、密钥、票据缓存、`settings.json`）。
- `open_secure_web` 返回的 `url`（`warpgate-sid` 是访问凭证）。
- 任何 `--insecure` 之外的 TLS 凭据、口令、代填密码。

有这些需求的字段一律只记路径、状态或哈希前缀，不记原文。
