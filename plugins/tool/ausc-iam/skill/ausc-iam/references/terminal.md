# 终端环境适配（安装与验证必读）

本 skill 的子命令由 `agentctl`（一个原生可执行文件）执行，**命令由宿主所在终端的 shell 解释**，不同系统的引号、路径、环境变量、下载解压写法都不一样。安装和验证时先确定终端类型，再按对应写法发命令——同一条 bash 命令原样贴到 Windows 往往会失败，不要把失败误判成服务端或身份的问题。

## 第 0 步：确定当前终端

宿主运行在哪个 shell，决定了下面所有命令的写法。按实际环境对号入座：

| 终端 | 怎么认出来 | 本文件简称 |
|---|---|---|
| Linux / macOS 的 bash、zsh、sh | 提示符是 `$`，命令形如 `ls -l`、`echo $HOME` | **Bash** |
| Windows CMD | 提示符是 `C:\>`，命令形如 `dir`、`echo %USERPROFILE%` | **CMD** |
| Windows PowerShell | 提示符是 `PS C:\>`，命令形如 `Get-ChildItem`、`$env:USERPROFILE` | **PowerShell** |

拿不准就直接问用户"你现在的终端是 CMD、PowerShell 还是 bash"，不要猜。宿主工具（如 WorkBuddy / PI）内置终端多半是 PowerShell 或 CMD；OpenCode 在 Linux/macOS 上多是 bash。

## 通用约定（三种终端都适用）

- 下文写 `agentctl` 的地方，实际都要替换成引导脚本输出的 **`enginePath` 完整路径**；路径可能含空格（如 `C:\Users\Zhang He\.ausc-mcp\bin\agentctl.exe`），**一律用引号包住**：Bash 用单引号 `'<enginePath>'`，CMD / PowerShell 用双引号 `"<enginePath>"`。
- 每条命令写成**一行**，不要用 `\`（Bash）、`` ` ``（PowerShell）、`^`（CMD）做续行——续行符在不同 shell 含义不同，最容易出错。
- **命令连接符**：Bash 和 CMD 用 `&&`（前一条成功才执行后一条）、`||`（失败才执行后一条）；**PowerShell 5.1 不支持 `&&` / `||`，必须用 `;` 分隔，或干脆拆成两条命令单独发**。本文所有 PowerShell 示例都用 `;`，不要把 Bash/CMD 行里的 `&&` 原样搬进 PowerShell。PowerShell 7+ 虽支持 `&&`，但宿主版本不可控，一律按 5.1 写法最稳。
- 参数一律写 `--名称 值`（值单独一个 token）或 `--名称=值`。非 ASCII 的参数值（如 agent-name 用中文）在 CMD 下可能乱码，能用英文标识就用英文。
- JSON 参数**优先用 `--arguments-file`**（见下节），这是唯一在三种终端都稳的方式。

## 1. 引导脚本（安装引擎）

| 终端 | 命令 |
|---|---|
| Bash | `sh '<skill根>/scripts/bootstrap.sh'` |
| CMD | `cmd /c "<skill根>\scripts\bootstrap.cmd"` |
| PowerShell | `& "<skill根>\scripts\bootstrap.cmd"` |

`<skill根>` 是 `SKILL.md` 所在目录。PowerShell 里用 `&` 调用外部 `.cmd`；不要写成 `cmd /c` 后又套一层引号导致路径被截断。脚本 stdout 只有一段 JSON，记下 `enginePath`（后面每条命令都用它）、`version`、`dataDir`。

## 2. 下载与解压 skill 包

下载接口是 `GET /iam-web/api/download/plugin/agentctlskill`（无需登录）。宿主若已自动下载解压，跳过本节。

| 终端 | 下载 + 解压到当前目录 |
|---|---|
| Bash | `curl -fsSL "<下载地址>" -o ausc-iam-skill.zip && unzip -o ausc-iam-skill.zip` |
| PowerShell | `Invoke-WebRequest -Uri "<下载地址>" -OutFile ausc-iam-skill.zip; Expand-Archive -Path ausc-iam-skill.zip -DestinationPath . -Force` |
| CMD | `curl.exe -fsSL "<下载地址>" -o ausc-iam-skill.zip && tar -xf ausc-iam-skill.zip` |

- CMD 要用 `curl.exe`（明确调用可执行文件，避开 PowerShell 里 `curl` 是 `Invoke-WebRequest` 别名的问题）；Windows 10 1803+ 自带 `tar` 可直接解 zip，没有 `unzip` 不必强求。
- 解压后把 `ausc-iam` 目录整体放到宿主的 skills 目录，目录名保持 `ausc-iam`。移动位置时用各系统的命令（Bash `cp -R` / PowerShell `Copy-Item -Recurse` / CMD `xcopy /E /I`），不要再单独改 `bin/` 的执行位——引导脚本会处理。
- macOS 若报隔离属性拦截，用 `xattr -d com.apple.quarantine '<skill根>/bin/darwin-<架构>/agentctl'`（仅 Bash）。

## 3. 配置服务端地址

引导脚本已按包内 `config/server.txt` 设好默认服务端，通常不用手工配置；需要重设时：

| 终端 | 命令 |
|---|---|
| Bash | `'<enginePath>' config set server "<地址>"` |
| CMD / PowerShell | `"<enginePath>" config set server "<地址>"` |

这个子命令输出普通文本（不是 JSON），地址要带 `/iam-web`，末尾斜杠会被自动去掉。清除用 `config set server -`。

## 4. 验证（体检与连通性）

安装后按顺序做三项验证，任一失败先按 `troubleshooting.md` 定位，不要继续往下走：

| 终端 | 体检 | 身份验签 | 全链路（验签→换票→工具列表） |
|---|---|---|---|
| Bash | `'<enginePath>' doctor` | `'<enginePath>' object-verify --fingerprint <指纹>` | `'<enginePath>' object-test --fingerprint <指纹>` |
| CMD / PowerShell | `"<enginePath>" doctor` | `"<enginePath>" object-verify --fingerprint <指纹>` | `"<enginePath>" object-test --fingerprint <指纹>` |

- `doctor` 看 `server.reachable`、`problems[]`、`objects[]`；全链路看 `ok` 和 `tools[]`。
- 自签名证书环境在命令末尾加 `--insecure`（需用户同意），三种终端写法一致。
- 长期票模式把 `--fingerprint <指纹>` 换成 `--token-file <令牌文件> --server <地址>`。

## 5. 带 JSON 参数的调用（最易踩坑）

`tool-call --arguments` 传的是 JSON，而三种 shell 对引号的处理不同：

- **Bash**：单引号包住 JSON，内部双引号原样保留：`--arguments '{"targetIp":"10.0.0.5","command":"uptime"}'`
- **PowerShell**：单引号也能保留双引号，但 PowerShell 5.1 传给原生程序时会改写引号，历史上经常把 JSON 弄坏。**不要赌**，用 `--arguments-file`。
- **CMD**：单引号不是引号（会被当成参数内容的一部分），双引号里的双引号要用反斜杠转义，同样不可靠。**用 `--arguments-file`**。

**推荐做法（三种终端都稳）**：把 JSON 写进临时文件，用 `--arguments-file <文件>` 传递，调用完删掉。

| 终端 | 写临时文件 |
|---|---|
| Bash | `printf '%s' '{"targetIp":"10.0.0.5","command":"uptime"}' > args.json` |
| PowerShell | `[System.IO.File]::WriteAllText('args.json','{"targetIp":"10.0.0.5","command":"uptime"}')`（不要用 `Set-Content -Encoding utf8`，它会写 BOM，`json.Unmarshal` 不接受） |
| CMD | `echo {"targetIp":"10.0.0.5","command":"uptime"} > args.json`（JSON 里不能有 `&`、`<`、`>`、`|`、`^` 等 CMD 元字符；有就改用 PowerShell 的写法） |

然后：

| 终端 | 调用 |
|---|---|
| Bash | `'<enginePath>' tool-call --fingerprint <指纹> --tool execute_secure_command --arguments-file args.json` |
| CMD / PowerShell | `"<enginePath>" tool-call --fingerprint <指纹> --tool execute_secure_command --arguments-file args.json` |

## 6. 环境变量 AUSC_AGENTCTL_BIN

只有一个单独的 `agentctl`、没有完整 skill 包时，可用这个环境变量指向它再跑引导脚本（见 `troubleshooting.md`）：

| 终端 | 写法 |
|---|---|
| Bash | `AUSC_AGENTCTL_BIN=~/Downloads/agentctl sh '<skill根>/scripts/bootstrap.sh'` |
| PowerShell | `$env:AUSC_AGENTCTL_BIN="$env:USERPROFILE\Downloads\agentctl.exe"; & "<skill根>\scripts\bootstrap.cmd"` |
| CMD | `set "AUSC_AGENTCTL_BIN=%USERPROFILE%\Downloads\agentctl.exe" && cmd /c "<skill根>\scripts\bootstrap.cmd"` |

## 7. 常见"终端问题"误判

| 现象 | 真实原因 | 处置 |
|---|---|---|
| Bash 命令原样贴到 Windows 报 `'sh' 不是内部或外部命令` | CMD 没有 `sh` | 改用 `bootstrap.cmd` / PowerShell 的 `&` 写法 |
| `isError: true`、`--arguments 不是合法 JSON` | 引号被 shell 吃掉，JSON 不完整 | 改 `--arguments-file`，见第 5 节 |
| PowerShell 报 `无法将“xxx”项识别为 cmdlet` 却确实有该文件 | 路径含空格没加引号，或没用 `&` 调用 | 路径用双引号包住，命令前加 `&` |
| `curl` 下载到的是 HTML 或报参数错误 | PowerShell 里 `curl` 是 `Invoke-WebRequest` 别名，参数不兼容 | 用 `Invoke-WebRequest`，或明确写 `curl.exe` |
| PowerShell 报 `“&&” 不是此版本中的有效语句分隔符` 或 `标记“&&”不是…` | PowerShell 5.1 不支持 `&&`（Bash/CMD 语法） | 把 `&&` 改成 `;`，或拆成两条命令分别执行；见第 0 节命令连接符 |
| 中文 agent-name 注册后变乱码 | CMD 代码页与 UTF-8 不一致 | 用英文/拼音作标识，或换 PowerShell 执行 |
