# 日常运维

下面的 `agentctl` 指引导脚本输出的 `enginePath`。

## 例行检查

引导脚本按终端选一条（命令连接符、引号差异见 `terminal.md`）：

- Bash：`sh '<skill根>/scripts/bootstrap.sh'`
- CMD：`cmd /c "<skill根>\scripts\bootstrap.cmd"`
- PowerShell：`& "<skill根>\scripts\bootstrap.cmd"`

然后依次体检（三种终端写法一致，只是 `agentctl` 换成 `enginePath` 并按终端加引号）：

```bash
agentctl doctor
agentctl object-test --fingerprint <obj_…>
```

`bootstrap` 输出 `state: updated` 表示 skill 包比数据目录里的引擎新，已自动更新；`doctor` 的 `problems` 为空、`object-test` 的 `ok` 为 true 即一切正常。

## 数据目录里有什么

默认在 `~/.ausc-mcp/`（`doctor` 的 `dataDir` 给出实际路径）。**只通过命令了解状态，不要打开这些文件**——里面有私钥和令牌。

| 文件 | 内容 | 保护方式 |
|---|---|---|
| `bin/agentctl[.exe]` | 引导脚本装进来的引擎，接入物引用它 | 可执行文件 |
| `credentials-object.json` | 身份档案：指纹、智能体 ID、服务端地址、密钥位置等 | Windows 用 DPAPI 加密；Linux/macOS 明文，0600 |
| `keys/<指纹>/private.pem.enc` | 该身份的私钥 | Windows 用 DPAPI 绑定当前用户和机器；**Linux/macOS 是明文，仅靠 0600 权限保护** |
| `keys/<指纹>/public.pem` | 公钥（可公开） | — |
| `object-token-cache.json` | 换到的短期票缓存（15 分钟有效，自动续换） | 同私钥 |
| `settings.json` | `agentctl config set server` 保存的默认服务端地址 | 0600 |
| `tokens/<名称>.token` | `object-apply-token` 保存的长期票 | 0600 |

多个身份共存时，同一台机器上不同服务端、不同智能体的身份各自一条档案，用 `object-list` 区分。

## 更换服务端地址

**同一套服务端换了地址**（换域名、换 IP、加网关前缀），身份在新地址上仍然存在时，不必重新注册——已注册的指纹也无法再次绑定：

```bash
agentctl object-set-server --fingerprint <obj_…> --server <新地址>
```

它先用本地私钥向新地址验签，通过才修改档案（`changed: true`，并给出 `previousServer`）；新地址上验证不过就什么都不改，`error` 里带原因。成功后：

- `agentctl tools-list` / `tool-call` 自动使用新地址；
- 之前装过的原生 MCP 接入物里记录的是旧地址，在对应工作空间重新执行一次 `plugin-install`；
- 默认服务端地址不会跟着变，需要时再执行 `agentctl config set server <新地址>`。

**换成了另一套服务端**：那边没有这个身份，必须重新注册（`onboarding.md`）。旧身份确认不再需要后用 `agentctl object-delete --fingerprint <旧指纹>` 删除，避免 `object-list` 里混淆。

## 升级

从「工具下载」页下载新的 skill 压缩包，解压覆盖 skill 目录，然后重跑一次引导脚本：

重跑引导脚本（三终端写法见 `terminal.md` 第 1 节）：Bash `sh '<skill根>/scripts/bootstrap.sh'` / CMD `cmd /c "<skill根>\scripts\bootstrap.cmd"` / PowerShell `& "<skill根>\scripts\bootstrap.cmd"`，`state` 应为 `updated`。再跑 `agentctl doctor`，`installedEngine.upToDate` 应为 `true`。

已装好的原生 MCP 接入物引用的是数据目录里的引擎，自动用到新版本，不需要重装接入物。

## 更新已发布的 Skill 包

管理员要改已发布的 skill 内容（`SKILL.md` 文案、`references/*.md`、`config/server.txt` 默认地址），在「系统设置 - MCP 能力发布」的「Skill 包管理」页签操作：页面显示下载包地址、列出包内所有可编辑文本文件（编辑框默认 30 行 100 列）。改完有两个选择：

- **保存草稿**：只把编辑内容暂存到服务端（插件目录下的 `.ausc-iam-skill-draft.json`），不改动已发布的 zip；下次进入该页签会自动载入草稿继续编辑，页面提示「有未打包的草稿」。
- **保存并重新打包**：把编辑内容替换回 zip 并覆盖插件下载目录，同时自动清除草稿，下载接口实时读文件、无需重启。

各平台 `agentctl` 二进制不受影响。该页签需要 `/config/mcp` 权限；「帮助 - 工具下载」页只提供下载。

注意：`config/server.txt` 填成真实 `http(s)` 地址后，下载时会保留该地址；保持占位符 `__AUSC_SERVER_URL__` 时，下载接口会注入当前平台地址。

## 删除身份

```bash
agentctl object-delete --fingerprint <obj_…>
```

- 删除的是本机档案和私钥，该身份从此不能换票；**服务端上的调用对象和智能体仍然存在**，需要清理时请管理员在服务端处理。
- 以后想恢复：用原指纹重新绑定（需管理员先「重置注册」），或重新直接注册。
- 目录下会留下公钥文件和空目录，不含敏感内容，可以不管。

先向用户确认再执行。

## 换机器 / 备份

- Windows 的私钥用 DPAPI 绑定了当前用户和机器，拷到别的机器无法解密。
- Linux/macOS 的文件虽然能拷走，但启用了设备绑定（初级/高级）的身份换机后换票会被拒。

结论：**换机器一律重新注册**，不要拷贝数据目录，也不要把它发给任何人。

## 本地网页界面（后备）

用户更习惯用页面时，可以启动 agentctl 自带的本地界面：

```bash
agentctl ui              # 自动打开浏览器
agentctl ui --no-browser # 只在控制台打印访问地址
```

它只监听本机 `127.0.0.1` 的随机端口，**没有内置认证**，不要加 `--listen 0.0.0.0` 之类对外监听的参数。页面能做的事本 skill 都能用命令完成，用页面只是习惯问题。

## 签名 Broker（仅 Windows）

高级安全级别的身份在 Windows 上由一个常驻的签名 Broker 代理各工作空间的签名调用。`agentctl broker-status` 的 `running` 为 false 时，高级别身份的原生 MCP 接入物第一次调用会自动把它拉起来；需要常驻可以手动启动 `agentctl broker`（前台进程），或用 Windows 安装程序登记登录自启。macOS/Linux 没有这个机制，也不需要。

## 环境变量

一般不用管，多实例或测试场景才会用到：

- `AUSC_MCP_CRED_FILE`：改身份档案文件的位置（数据目录跟着变）。
- `AGENTCTL_PATH`：指定接入物里引用的引擎路径；留空则用引导脚本装进数据目录的那份。
- `AUSC_AGENTCTL_BIN`：仅供引导脚本使用，指定要安装的 agentctl 路径（默认取 skill 包内 `bin/<系统>-<架构>/`）。
