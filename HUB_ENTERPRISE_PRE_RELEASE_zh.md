# 企业版联合发版前检测报告

本页保留首轮预检记录。当前候选、已修正问题和放行结果见 [企业版联合发版复验](HUB_ENTERPRISE_RC_VALIDATION_zh.md)。

检测日期为 2026-12-15（UTC）。范围包括 QwenPaw Hub、Octop、AKB 和 enterprise-mcp 的企业功能、安装制品及跨系统交付条件。

**发布决定为暂缓正式发版。** AKB 的 52 项门禁中有 24 项失败。QwenPaw 全量控制台与 Octop 全量回归仍缺通过记录。企业真实目录、业务账套和双引擎检索须按交付范围验收。enterprise-mcp 的旧版升级与网关恢复分别取得通过记录。当前候选制品可用于隔离环境继续联调。 [验收用例](HUB_ENTERPRISE_RELEASE_CASES_zh.md)

## 候选基线

| 组件 | 候选分支 | 受检代码提交 | 版本 |
| --- | --- | --- | --- |
| QwenPaw | `feature/qwenpaw-enterprise-delivery` | `7557fb1978558481396118392b140fe23a0cab0c` | `2.3.1b3` |
| Octop | `feature/ai-tagent-platform-phase1` | `efb05194cccfeb728b9c0c8b11bdff52be2b78f3` | `1.0.2b7` |
| AKB | `feature/qwenpaw-enterprise-delivery` | `ac789828c43232666e8d6ad807cc0b79c7ff38bd` | `1.1.0` |
| enterprise-mcp | `feature/qwenpaw-enterprise-delivery` | `e4b7b412720aca024de3848acfa64a393eb78fbc` | `1.3.0` |

基线使用匹配远端分支的独立检出。AKB 和 enterprise-mcp 的提交包含本轮发现后修复的程序或打包脚本。QwenPaw 受检版本为文档更新前的应用代码。联合发版应使用四个组件的完整提交号及该次交付的 SHA-256 清单。当前制品用本地元数据版本构建，正式发布前分配不会覆盖既有制品的版本和标签。

## 验收结果

| 组件 | 已取得的结果 | 红项或待取证 |
| --- | --- | --- |
| QwenPaw Hub | Linux Hub 首轮 590 通过、6 失败、4 跳过。将安装源移出工作区后，Linux 进程隔离专项复测 16 通过，3 个 macOS 专属用例跳过。独立环境安装候选 wheel 后验证了登录、健康检查和控制台页面。企业控制台 32 项通过，社区和定时任务等首轮失败文件的另 75 项复测通过。生产构建与首包预算通过。 | 首轮 Linux 隔离失败涉及安装路径重叠和原运行环境的用户命名空间限制。全量控制台在首轮发现失败后结束，仍需一次完整回归。Hub Docker 部署方式和纳入交付的其他平台待在目标环境验收。 |
| Octop | Ruff、Dashboard ESLint 与 Prettier、前后端类型检查、Dashboard 构建及 wheel 安装通过。企业微信、身份换证、Jira、知识库和采购等定向用例通过 29 项。真实 PostgreSQL 16 集成通过 36 项、跳过 1 项。 | 6,116 项非在线回归停止前通过 270 项、跳过 5 项，完整门禁待跑完。对客户目录与业务账套的验收待补。 |
| AKB | Java 8 的 52 项单元与契约测试和真实 MySQL 8.0.36 的 4 项集成测试通过。85 项 Python AI 用例通过。前端 lint、类型检查、构建、Compose 配置及 Ruff 代码检查通过。 | 按脚本编号独立执行 52 项静态与冒烟门禁，28 通过、24 失败。主脚本在第 11 项权威快照检查处停止。Ruff 格式检查仍有 24 个文件存在差异。Elasticsearch、Milvus、Neo4j 完整集群的企业数据验收待补。 |
| enterprise-mcp | `scripts/verify` 独立复测通过，覆盖 60 项 Java、35 项 Python 适配器、9 项 Node SDK 和 11 项 Python SDK。1 项需私有 CA 的 Python SDK 用例在该脚本中跳过。真实 MySQL 8.4 的候选部署通过 TLS、健康与指标、数据库中断与逻辑备份恢复及两种适配器协议签名验证。以 `v1.3.0` 起步复测旧数据升级，确认原发布、REST 绑定、凭据和审计记录可用。部署归档与离线 wheel 均通过 GitLab 适配器入口检查，10 项制品 SHA-256 校验通过。 | 首轮旧版启动时 MySQL 连接超时，同一升级场景随后复测通过。对客户环境的连接器、账套和外部写入对账待验收。 |

AKB 的失败项涉及权威快照、前端工作区和 API、知识版本与引用、ACL、图谱投影及答案质量。部分静态校验仍引用重构前的目录和 Mapper，需要对照现有实现确认业务契约，再更新检查。召回测试按现行规则覆盖草稿与待核实内容作为获准范围内的候选，并核对 ACL。若企业约定仅向员工提供已发布知识，需单独验证该策略。

| AKB 失败范围 | `check-v11.sh` 步骤编号 |
| --- | --- |
| 权威快照、双引擎发布契约和容量脚本 | 11、27、28 |
| 代码质量、前端和 API、工作区及查询追踪 | 19、21、22、25、30、31、32、33、34、35 |
| ACL 存储、身份、传播、重建、图谱与引用 | 37、38、39、40、41、45、46、48、49 |
| 答案质量和运维 | 51、52 |

## 本轮修正

- **enterprise-mcp 打包。** 部署归档纳入 GitLab 项目读取和测试交付适配器。Python wheel 提供两个安装后入口。打包脚本检查解包后的命令和空环境离线安装。 [GitLab 接入与模拟验收](https://github.com/jhzhfree/enterprise-mcp/blob/e4b7b412720aca024de3848acfa64a393eb78fbc/docs/gitlab-test-delivery.md)
- **AKB 功能与冒烟。** 修复模型改写失败后日志变量未定义导致查询中断的问题，增加回退用例。修正冒烟脚本执行权限、pytest 入口、数字 Flyway 版本检查和 Outbox Mapper 路径。 [AKB 候选修正](https://github.com/jhzhfree/akb/commit/ac789828c43232666e8d6ad807cc0b79c7ff38bd)

## 用例覆盖与证据

验收用例列出 21 个场景。各仓库的自动化结果记录了功能覆盖，带企业目录、账套、数据和部署目标的场景需保留现场回执。日志保存在本次检测工作区的 `logs` 目录。

| 检查域 | 首轮与复测证据 | 下一步验收 |
| --- | --- | --- |
| 身份、项目与岗位、任务群 | `octop-enterprise-tests.log`、`qwen-hub-tests.log`、`qwen-isolation-source.log`、`qwen-enterprise-ui-isolated.log`、`qwen-console-first-failures-retest.log` | 企业目录与 OIDC 映射、失权时点、用户和项目隔离复核 |
| 知识库、记忆与技能 | `akb-mysql-release.log`、`akb-ai-tests-final.log`、`akb-52-gates-audit.log`、`qwen-hub-tests.log` | 修复 AKB 红项，记录真实样本索引构建、召回与撤权 |
| Jira、OA、ERP、GitLab 及测试流水线 | `octop-enterprise-tests.log`、`mcp-verify-full-retest.log`、`qwen-hub-tests.log` | 企业测试项目里的权限、审批、运行结果、失败回执和对账 |
| 制品、升级与恢复 | `qwen-wheel-auth-smoke.log`、`octop-wheel-install.log`、`mcp-package-release.log`、`mcp-production-current.log`、`mcp-production-drill-retest.log` | 其他组件的旧数据升级、目标平台制品、整套系统的数据恢复及回退 |

## 正式发版前复验

1. **企业端功能门禁。** 逐项修复 AKB 失败的契约、静态及格式检查，完成 QwenPaw 全量控制台和 Octop 全量非在线回归。对实际采用的运行方式复核部署和隔离。
2. **制品、升级与恢复。** 给四个组件确定发布候选版本。使用最终配对的交付制品在目标环境从支持的旧版迁移，保留备份、还原和待处理写入对账记录。
3. **目标企业验收。** 用真实测试目录、两名员工和两个项目验收身份映射、停用撤权、获授权知识库、Jira、OA、ERP 及 GitLab 测试流水线。核对上线所需制品、备份、审核人、执行人和回退方案。 [部署基线](HUB_ENTERPRISE_RELEASE_zh.md) · [验收用例](HUB_ENTERPRISE_RELEASE_CASES_zh.md)
