# 企业版联合发版复验

检测日期为 2026-12-15（UTC）。候选版本沿用四个企业开发分支。本轮对上次检测中的权限、打包、升级和回归问题逐项复验。 [首轮检测记录](HUB_ENTERPRISE_PRE_RELEASE_zh.md) · [21 项验收用例](HUB_ENTERPRISE_RELEASE_CASES_zh.md)

四个组件已具备 Linux 企业试点所需的安装制品和升级记录。正式上线前按实际部署范围完成客户目录、业务账套、运行时和备份回退验证。

## 候选制品

| 工程 | 候选版本 | 制品对应提交 | 制品目录及内容 |
| --- | --- | --- | --- |
| QwenPaw | `2.3.1rc1` | `5a2cb369fec7badec970c737c9edb454902d7cdf5` | `qwenpaw-2.3.1rc1/`，安装 wheel 和源码归档 |
| Octop | `1.0.2rc1` | `a914347901f9ddd0e19d1f227af399526622e64f` | `octop-1.0.2rc1/`，安装 wheel、源码归档及 AKB 身份 SDK |
| AKB | `1.1.1` | `6fb16bd18bda41f8bc7c0f54a3487f4702399c88` | `akb-1.1.1/`，含三种应用镜像、九个中间件镜像、部署配置和离线安装脚本 |
| enterprise-mcp | `1.3.1` | `5d54c7cb0814c26dbd5a831009047beb4c1b01fd` | `enterprise-mcp-1.3.1/`，JAR、部署归档、镜像、客户端和适配器安装包 |

四个制品目录均随附 `SHA256SUMS`。AKB 的整包与解包后镜像分别校验。QwenPaw 发布说明可在制包之后独立更新。

交付清单 `release-manifest.json` 汇总制品对应的提交、文件大小及 SHA-256。下载后进入对应组件目录运行 `sha256sum -c SHA256SUMS`。安装 AKB 时解开 `ai-knowledge-1.1.1.tar.gz`，按归档中的 `README.md` 配置并运行安装脚本。

## 本轮修正

- QwenPaw 在启动时验证各运行时的模型服务地址。某一运行时绑定失败时，Hub 仍可提供登录和管理能力，并对该运行时返回不可用状态。控制命令契约的用例顺序已固定，可由多个测试进程一致收集。
- QwenPaw 的 Hub 审计动作使用可解析的多级语言键。企业文案的中文和英文资源齐全，其他控制台语言按既有英文回退规则显示缺少的文案。
- QwenPaw 的定时任务、设置中心、插件列表和任务群用例等待相应的校验或页面状态。修正后，相关 13 个文件的 183 项用例通过。
- Octop 将 Linux 恢复操作的平台检查落实到读取、暂存和校验入口，保留 Linux 文件归属、类型和隔离标记检查。飞牛安装清单和 Docker 部署镜像已同步到候选版本。
- Octop 支持向独立文件系统发布备份。归档先完整复制到目标卷，再原子替换目标文件。
- AKB 修正重构后的 Mapper、ACL、引用和工作区门禁。工作台根据登录会话装载，知识库切换时丢弃过时的详情和摄入回执。发版归档以实际部署清单选择镜像，安装前验证校验和，逐镜像导出降低制包临时空间开销。
- AKB 的启动日志仅记录部署提供的初始管理员密码来源。保留未配置初始密码时的一次性随机密码流程。
- enterprise-mcp 为 GitLab 读取与测试交付适配器提供独立的 `0.2.1` wheel。从旧版升级时保留能力发布、授权和 REST 绑定。

## 可复测的证据

| 工程 | 复验入口和证据 |
| --- | --- |
| QwenPaw | 企业控制面、Docker 运行时和控制命令 152 项通过。最终控制台全量复验 726 个文件通过，9,378 项通过、2 项预期失败。生产控制台构建通过。候选 wheel 验证登录、备份、恢复及旧会话失效。从 `2.3.1b3` 升级保留了用户身份和登录。 |
| Octop | Linux 本地 `make all` 首轮通过 6,057 项、跳过 59 项，最终提交通过托管 Linux 全量门禁。Windows 的规范和类型检查通过，全量测试仍在运行。跨盘备份及飞牛版本修正后，本地 212 项用例通过。从 `1.0.2b7` 升级保留旧账号并加载控制台，通过跨盘备份、SQLite 隔离恢复及从独立冷快照回退。 [Linux 候选 CI](https://github.com/jhzhfree/Octop/actions/runs/49476185697) · [Windows 候选 CI](https://github.com/jhzhfree/Octop/actions/runs/49476189015) |
| AKB | 52 项发布门禁、Ruff、前端构建和 Compose 配置通过。最终 Java 单测 53 项通过，真实 MySQL 集成 4 项通过。最终托管 CI 启动 MySQL、Elasticsearch、Milvus 和 Neo4j，真实登录并确认两个检索引擎都参与查询。从 `1.1.0` 升级保留登录、知识库 ID、创建人与私有范围，在独立 MySQL 实例还原旧库并复核相同记录。最终离线归档的 27 个文件通过校验，包含 10 个镜像归档。 [最终候选 CI](https://github.com/jhzhfree/akb/actions/runs/49477358480) |
| enterprise-mcp | `scripts/verify` 与 `EMP_UPGRADE_REF=v1.3.0 ./scripts/verify-release` 通过。覆盖网关、适配器、Node/Python SDK、旧版本升级、TLS、数据库中断恢复和逻辑备份还原。10 项交付制品通过 SHA-256 校验。 [1.3.1 发布说明](https://github.com/jhzhfree/enterprise-mcp/blob/5d54c7cb0814c26dbd5a831009047beb4c1b01fd/docs/releases/v1.3.1.md) |

QwenPaw Python 首轮通过 18,772 项。临时磁盘耗尽、缺少 pip、文件模式和进程回收条件影响了部分用例。使用正常文件模式、带 pip 的环境和 Linux 子进程回收机制复验全部 246 个曾失败或报错的去重用例与整个 Hub 单测，得到 843 项通过、4 项因 macOS 或 Windows 专属条件跳过。两轮 JUnit 记录为 `qwen-rc1-python-full.xml`、`qwen-rc1-python-retry.xml`。

QwenPaw 控制台首轮 9,364 项通过、12 项语言用例失败、2 项预期失败。修复语言资源后完成第二轮全量，得到 9,375 项通过、3 项交互用例失败、2 项预期失败。复验还定位到任务群首次加载的等待问题。上述交互和任务群用例修正后已在组合复测中通过。

验收证据保存在交付工作区的 `logs/`。QwenPaw 最终控制台、交互复测、安装恢复和旧版升级记录于 `qwen-rc1-console-gate.log`、`qwen-rc1-console-synchronization-retest.log`、`qwen-rc1-installed-smoke.log`、`qwen-rc1-upgrade-smoke.log`。Octop 的本地全量、升级及回退记录见 `octop-release-all.log`、`octop-rc1-rollback-smoke.log`。AKB 的门禁、Java 回归、升级及离线包校验见 `akb-1.1.1-qualified.log`、`akb-1.1.1-final-java.log`、`akb-1.1.1-upgrade-smoke.log`、`akb-1.1.1-package-security-refresh.log`。enterprise-mcp 升级和恢复记录见 `mcp-1.3.1-upgrade.log`。

## 验收和放行

目标环境使用同一候选版本和 SHA-256 制品完成验收。保留企业微信或 AD 与 OIDC 测试目录的身份映射及撤权回执。用授权与未授权账号复验动态和固定知识库、Jira、OA、ERP 及 GitLab 测试流水线。实际生产写入继续使用企业批准的制品、目标、执行人、备份与回退流程。 [部署与恢复步骤](HUB_ENTERPRISE_RELEASE_zh.md)

AKB 的全栈检索在 GitHub 托管 Linux 执行。本地离线镜像使用已通过测试的 Java 8 JAR 组装，构建临时使用 Cloud 信任链。MySQL 还原用例已在独立实例复验，完整知识库恢复还需按照目标环境的索引和原件存储拓扑演练。QwenPaw 的安装恢复使用 Linux 本地运行时。当前 Cloud 的 Docker 无法绑定隔离模型地址，Docker 部署需在采用该方式的环境验证实际运行时连通性。
