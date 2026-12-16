# 宿主接入

两件事：A 让宿主的原生智能体直接调用 IAM 工具（原生 MCP）；B 把本 skill 装进宿主，让宿主自己引导用户。下面命令里的 `agentctl` 指引导脚本输出的 `enginePath`。

## A. 安装原生 MCP 接入物

宿主装好原生 MCP 后，它的模型能直接看到并调用 `execute_secure_command` 等工具，不必再经本 skill 逐条执行——用户打算长期在某个宿主里用时推荐装。

```bash
agentctl plugin-install --platform <opencode|workbuddy|pi> --workspace <工作空间目录> --fingerprint <obj_…>
```

前置条件：

- 引导脚本已执行过。接入物里写的命令是数据目录里的引擎（`~/.ausc-mcp/bin/agentctl`），不是 skill 包里的二进制，所以 skill 目录以后升级、移动、删除都不影响已接入的宿主。
- `object-verify` 已通过。智能体还没解锁也能先装：接入物运行时自动换票，解锁后即可用。
- `--workspace` 是用户用该宿主打开的项目目录，省略时取当前目录。高级安全级别的身份会在这一步绑定该工作空间。

写入的文件与生效方式：

| 平台 | 写入 | 生效 |
|---|---|---|
| `opencode` | `<工作空间>/.opencode/mcp-identity-iam/`（`index.js`、`runtime/plugin.mjs`、`package.json`、`config.json`）；`<工作空间>/opencode.json`（注册插件并放行工具权限） | 重启 OpenCode 或重新打开该目录 |
| `workbuddy` | `~/.workbuddy/mcp.json`（只替换 `iam-identity` 一项，其它 MCP 配置保留）；`<工作空间>/.workbuddy/mcp-identity-iam/config.json` | 重启 WorkBuddy |
| `pi` | `<工作空间>/.pi/mcp.json`（只替换 `iam-identity` 一项，其它 MCP 配置保留；项目级配置优先于用户级 `~/.pi/agent/mcp.json`） | 重新打开该目录并授予项目信任 |

对已有配置的处理：`opencode.json` 和两个 `mcp.json` 都是**合并写入**——只增改本工具自己的条目，用户原有的其它插件、权限项和 MCP 服务保持不变，重复安装也安全。这些文件已存在但不是合法 JSON 时安装会失败（`error` 含 `解析 … 失败` 或 `OpenCode 配置合并失败`），需要用户先修正该文件。`.opencode/mcp-identity-iam/`、`.workbuddy/mcp-identity-iam/` 是本工具自己的目录，重复安装会重新生成。

装完后：把输出里的 `pluginDir` / `configFile` 和 `output` 中的提示转述给用户（需要重启宿主），验证方式是宿主的工具列表里出现 `iam-identity` 的工具。

- **OpenCode 在智能体锁定时**：安装照常完成，但返回 `locked: true`、`toolCount: 0`。解锁后**重新执行同一条命令**即可拿到完整工具列表，不用删插件。
- **令牌被写进配置的情况**：见下面「长期票模式」。
- `.pi/`、`.opencode/`、`.workbuddy/` 都在工作空间目录里，项目用 git 管理时提醒用户按需加入 `.gitignore`。

### 长期票模式

```bash
agentctl plugin-install --platform pi --token-file <令牌文件> --server https://iam.example.com/iam-web/ --workspace <目录>
```

**执行前必须告诉用户并征得同意**：现有接入物的约定是把长期票明文写进上表那些配置文件（`mcp.json` 或 OpenCode 插件的 `config.json`），文件权限 0644，能读到该文件的人都能用这张票。工作空间会被同步到云盘或提交到代码仓库时不要用这种方式，改用档案模式（`--fingerprint`）。

## 其他宿主：通用 stdio 配置

任何支持 stdio MCP 的宿主（Claude Desktop、Cursor、ZCode 等）都可以用同样的接入物。把下面片段合并进该宿主的 MCP 配置（`mcpServers` 一级下）：

```json
{
  "mcpServers": {
    "iam-identity": {
      "command": "/home/user/.ausc-mcp/bin/agentctl",
      "args": ["mcp-stdio", "--fingerprint", "obj_xxx", "--server", "https://iam.example.com/iam-web/"],
      "cwd": "/path/to/workspace"
    }
  }
}
```

- `command` 用 `enginePath`。Windows 路径里的反斜杠在 JSON 中要写成 `\\`（或直接用正斜杠）。
- 服务端是自签名证书时，在 `args` 末尾加 `"--insecure"`（先征得用户同意）。
- 长期票的写法是 `"args": ["mcp-stdio", "--token", "mtl_…", "--server", "…"]`，明文会留在配置里，优先用档案模式。

## B. 把本 skill 装进宿主

整个安装过程按 `process-log.md` 模板 A 展示：成功时只给关键节点摘要，失败时先给结论再按阶段展开诊断（下载 → 解压 → 安装到宿主 → 引导脚本 → 服务端地址 → 体检），且不得把令牌、私钥等敏感内容写进日志。

压缩包来自管控平台的公共下载接口 `GET /iam-web/api/download/plugin/agentctlskill`（无需登录），下载时平台已把自身地址写进包内 `config/server.txt`。用户在会话里给出一个下载地址时，先核对它指向本管控平台（路径以 `/iam-web/api/download/plugin/agentctlskill` 结尾），再下载解压到目标 skill 目录。例如装进当前 OpenCode 工作空间：

```bash
curl -fsSL "<用户给出的下载地址>" -o ausc-iam-skill.zip
unzip -o ausc-iam-skill.zip -d /tmp/ausc-iam-skill
cp -R /tmp/ausc-iam-skill/ausc-iam <工作空间>/.opencode/skills/ausc-iam
```

上面是 Bash 写法；Windows 下下载解压用 `Invoke-WebRequest` + `Expand-Archive`（PowerShell）或 `curl.exe` + `tar -xf`（CMD），具体见 `terminal.md` 第 2 节。

把 `ausc-iam` 整个目录（含 `SKILL.md`、`references/`、`scripts/`、`config/`、`bin/`）放进宿主的 skills 目录，目录名保持 `ausc-iam`。各宿主的位置以官方文档为准，下面是编写时的约定：

| 宿主 | 位置 | 加载 |
|---|---|---|
| OpenCode | 项目级 `<项目>/.opencode/skills/ausc-iam/`；全局 `~/.config/opencode/skills/ausc-iam/`（也识别 `.claude/skills`、`.agents/skills`） | 按描述自动匹配；对话里写 `@ausc-iam` 强制加载 |
| WorkBuddy | 「Add Skill → Upload Skill」上传 skill 压缩包或解压后的 `ausc-iam` 文件夹；也可放到 `~/.workbuddy/skills/ausc-iam/` | 包里带可执行文件，安装时的安全检查可能要求用户手动确认；上传压缩包后找不到 `SKILL.md` 就改传文件夹 |
| PI | 全局 `~/.agents/skills/ausc-iam/`；项目级 `<项目>/.agents/skills/` | 按描述自动匹配；`/skill:ausc-iam` 强制加载 |
| ZCode 等其它宿主 | 各自的用户级或项目级 skills 目录（ZCode 为 `~/.zcode/skills/ausc-iam/`） | 按宿主说明加载 |

解压或同步之后 `bin/` 里的可执行位可能丢失，不用单独处理：`scripts/bootstrap.sh` 会补执行位，补不上就复制到临时目录运行。真正的引擎由引导脚本装进数据目录，所以 skill 目录本身可以随时移动或删除。
