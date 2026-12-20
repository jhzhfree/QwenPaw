# QwenPaw Hub 对接 EAC

Hub 企业应用的 Jira、OA 和 GitLab 可以通过 EAC 接入。员工从 **企业应用** 或 **智能体即时查询** 使用自己的目录身份。Hub 校验员工会话和私人智能体，EAC 再复核员工工作负载、项目订阅和业务账号。OA 适配器同时核验工单归属。

## 配置与分步切换

1. 实例沿用 Hub 已配置的企业身份来源。使用 `QWENPAW_HUB_ENTERPRISE_CONFIG_FILE` 指向企业配置文件，保留 `issuer`、`instance`、`signing_key_file` 和 `workload_status_secret_file`。接入 EAC 时，`instance` 最长 64 个字符。
2. 将 `jira_endpoint` 改为 `https://eac.example.org/mcp/qwenpaw/jira`，重启 Hub。若先试用 Jira，可继续用现有 `oa_endpoint` 办理 OA 申请。将 `oa_endpoint` 设为 `https://eac.example.org/mcp/qwenpaw/oa` 可使用 EAC 查询工单。启用下述审批配置后，同一地址还可提交处理申请。原网关审批记录通过原 OA 地址访问。
3. 为 EAC 设置 `EAC_QWENPAW_ISSUER`，其值与 Hub 的 `issuer` 一致。将同一份状态密钥分别挂载到 EAC 的 `EAC_QWENPAW_STATUS_SECRET_FILE` 和 Hub 的 `workload_status_secret_file`。使用至少 32 字节随机值的 base64url 编码。使用企业 CA 时配置 Hub 的 `ca_file` 和 EAC 的 `SSL_CERT_FILE`。
4. 员工在 Hub 企业应用页复制 `client_id`，管理员从员工资料取得 `user_id`，在 EAC 登记员工工作负载并批准项目订阅。Jira 和 OA 可分别配置业务账号与项目。OA 查询输入采用包含项目键的工单号，例如 `PLAT-42`。[EAC 登记与适配器配置](https://github.com/jhzhfree/eac/blob/feature/qwenpaw-eac-integration/docs/qwenpaw-hub.md)

## 导入 Jira 书签和 GitLab 收藏

切换 Jira 和 GitLab 查询地址后，可以在 Hub 配置中填入此前对应服务的完整 `/modern` 地址。

| Hub 配置 | 员工入口 |
| --- | --- |
| `jira_bookmark_import_from` | **企业应用 → Jira → 导入旧网关 Jira 书签** |
| `gitlab_favorite_import_from` | **企业应用 → GitLab → 导入旧网关 GitLab 收藏** |

两项地址只用于定位 Hub 本地的历史引用。导入按当前员工读取自己的记录，并通过 EAC 核验工单或项目权限。导入会保留收藏时间，重复操作会跳过已有引用。暂时无法核验的 Jira 书签可以稍后再次导入。

## 启用 Jira 分页搜索

1. 在 EAC 的 `jira` 系统部署支持分页的 Jira Data Center 适配器，发布 `search_jira_issues`，并为员工批准对应项目的发现和调用权限。Hub 使用已有的 `jira_endpoint`。[EAC 适配器和授权配置](https://github.com/jhzhfree/eac/blob/feature/qwenpaw-eac-integration/docs/qwenpaw-hub.md#启用-jira-分页搜索)
2. 员工在 **企业应用 → Jira** 点击 **加载获准的项目**，选择项目并留空工单号。选定 **更新时间** 后点击 **查询近期工单**，即可在该项目内查看和翻页。每页最多十条。详情、近期列表与搜索分别使用各自的 EAC 授权。
3. 同步升级 Hub 和员工运行时，启用 `"chat_tools_enabled": true`。在 **企业应用 → 智能体即时查询** 选择自己的私人智能体，可询问「我可以搜索哪些 Jira 项目」，也可直接询问「列出 PLAT 项目最近 30 天更新的 Jira 工单，从第 11 条开始」。即时查询每次独立处理，继续翻页时写明项目、时间范围和起点。
4. 如果项目会话绑定了技能，管理员可在技能版本中选用 **发现可搜索的 Jira 项目** 和 **Jira 工单分页搜索**，发布后授权给项目。发现结果只包含项目会话和员工搜索授权都允许的 Jira 项目。

## 启用 GitLab 查询

1. 在 EAC 部署 GitLab 适配器，发布项目概览、合并请求列表与详情、流水线列表工具。管理员按 GitLab 数字项目 ID 为员工批准发现和调用权限。[EAC GitLab 部署和授权](https://github.com/jhzhfree/eac/blob/feature/qwenpaw-eac-integration/docs/qwenpaw-hub.md#启用-gitlab-查询)
2. 在 Hub 企业配置设 `"gitlab_read_endpoint": "https://eac.example.org/mcp/qwenpaw/gitlab"` 并重启。员工在 **企业应用 → GitLab** 点击 **加载授权项目**，选择获准项目进行查询，也可以在 **智能体即时查询** 中使用自己的私人智能体。
3. 查询与交付配置同一套 GitLab 项目标识。只部署 GitLab 查询时配置 `gitlab_read_endpoint` 即可。

如需回退查询路由，移除 `gitlab_read_endpoint` 并重启 Hub，查询恢复走已配置的 `gitlab_endpoint`。项目收藏按查询连接分别保存，切回原连接可继续使用原收藏。

## 启用 EAC 测试流水线审批

1. 在 EAC 部署测试流水线连接、登记受保护的测试项目和 CI 摘要，给发起测试的员工批准同一项目的流水线提交和状态工具授权。[部署与授权](https://github.com/jhzhfree/eac/blob/feature/qwenpaw-eac-integration/docs/qwenpaw-hub.md#启用-gitlab-测试流水线审批)
2. 在已启用任务群 GitLab 测试交付的 Hub 配置中添加 `"gitlab_test_endpoint": "https://eac.example.org/mcp/qwenpaw/gitlab-test"` 并重启。分阶段切换的实例可使用原 `gitlab_endpoint` 处理原网关任务。
3. 测试岗在任务群选择已提交的变更，发起 **运行单测并部署测试环境**。任务群显示 **EAC 审批** 编号。审核人在 EAC **审批与任务** 中核对项目、隔离分支与提交 SHA，再批准执行。群内随后显示作业结果、制品和测试部署确认。

每条测试任务保留原审批地址。分步切换和回退期间的在途任务处理见下文。

## 启用 EAC 代码提交审批

1. 部署 EAC 的代码变更连接，登记基准分支、文件范围和 CI 摘要。为研发员工批准同一 GitLab 项目的源码读取和代码提交工具。[部署与授权](https://github.com/jhzhfree/eac/blob/feature/qwenpaw-eac-integration/docs/qwenpaw-hub.md#启用-gitlab-代码提交审批)
2. 在 Hub 企业配置中添加 `"gitlab_change_endpoint": "https://eac.example.org/mcp/qwenpaw/gitlab-change"` 并重启。研发岗在任务群选择 **提交测试分支变更**，输入登记文件、起始行和变更要求。审核人在 EAC **审批与任务** 中确认源码版本及替换内容。
3. 任务群显示隔离分支、完整提交 SHA 和 EAC 审批编号。测试岗可选择该提交发起流水线审批。如果源码版本变化，重新读取后提交新申请。

启用任务群测试交付并配置 `gitlab_read_endpoint`、`gitlab_change_endpoint`、`gitlab_test_endpoint` 后，新建的 GitLab 查询、代码提交和测试任务均可使用 EAC。

## 使用 EAC 审核并执行 OA 申请

1. 在 Hub 企业配置设 `"eac_oa_processing_enabled": true` 并重启。Hub 使用现有 RSA 签名密钥为审批接口生成持钥证明。EAC 在已有员工登记启用 `enableQwenPawProof`，为员工批准同一个 OA 项目的读取及 `submit_oa_processing` 订阅。配置允许该组织执行 R2 的 EAC 策略，并为 OA 处理路由启用写入账号。
2. 员工在 **企业应用 → OA 工单** 查询工单，提交完成或退回申请。申请进入 **我的申请**。EAC 审核人在 **审批与任务** 批准后，EAC 自动执行。审核和执行应在原授权有效期内完成，当前最长五分钟。
3. 在 **我的申请** 打开申请查看状态和回执编号，也可以下载状态回执。重复提交相同申请会找回同一笔 EAC 申请。OA 已写入而回包丢失时，查询状态会按原申请读取回执，核对通过后确认结果。
4. 同步升级 Hub 和 EAC。在现有配置上开启 `oa_withdrawal_enabled`、`oa_timeline_enabled` 和 `oa_reconciliation_request_enabled`，分别启用 **撤回申请**、**查看审批时间线** 和 **请求对账**。员工可以撤回尚未派发的申请，或为执行结果未知的申请请求核对回执。运维人员在 EAC **审批与任务 → 仅看员工发起的待对账任务** 核对原申请。
5. 已撤回、已过期或经 OA 回执确认未执行的申请可以关联重新申请。Hub 使用当前工单版本，新申请需独立审核。OA 适配器通过原请求的持久化记录确认未执行。[OA 回执合同](https://github.com/jhzhfree/eac/blob/feature/qwenpaw-eac-integration/docs/octop-oa.md#oa-适配器合同)

## 切换与回退

在 Hub 企业配置中登记同一业务系统的两个连接。OA 工单编号、Jira 项目标识及 GitLab 数字项目 ID 应在两个网关指向同一套业务数据。保留现有 Hub 实例、SQLite 数据库、签名密钥和密钥库。Hub 按显式登记的地址保留已有项目、任务群和岗位授权。两个网关仍分别校验员工及业务资产授权。

```json
{
  "gateway_cutover": {
    "jira": {
      "legacy": "https://mcp.example.org/mcp/acme/jira/modern",
      "eac": "https://eac.example.org/mcp/qwenpaw/jira"
    },
    "oa": {
      "legacy": "https://mcp.example.org/mcp/acme/oa/modern",
      "eac": "https://eac.example.org/mcp/qwenpaw/oa"
    },
    "gitlab": {
      "legacy": "https://mcp.example.org/mcp/acme/gitlab/modern",
      "eac": "https://eac.example.org/mcp/qwenpaw/gitlab"
    }
  }
}
```

GitLab 的审批和回执地址默认采用 EAC GitLab 查询连接的同一主机。写入服务位于其他主机时，在 `gateway_cutover` 中另设 `eac_gitlab_change`、`eac_gitlab_test`，填入对应 EAC 地址。当前使用的服务地址须与登记的连接匹配。

1. 先升级 EAC 和适配器，验证当前员工及项目的最小授权。暂停 Hub 工作者与流量，备份 Hub 数据库和密钥库。在旧网关保留台账、时间线和流水线查询权限。对仍从旧网关执行的审批，与业务管理员共同核对原执行状态。
2. 启动升级后的 Hub。将 `jira_endpoint`、`oa_endpoint`、`gitlab_read_endpoint` 指向 EAC，启用 `eac_oa_processing_enabled`，并配置 EAC 的 GitLab 提交和测试地址。稳定后可把旧 GitLab 地址从 `gitlab_endpoint` 移到 `gateway_cutover.gitlab.legacy`，保留后者供查询。
3. 在 **企业应用 → OA 工单 → 旧网关历史审批** 按工单号或申请号查询当前员工在 Hub 保存的历史申请。可查看状态、时间线并下载原审批编号和回执。旧网关直接发起且未由 Hub 保存的申请，通过原台账查询。原请求键保留在原网关。同一员工的相同工单版本只在原审批明确未执行时接受新申请。
4. 在 **任务群 → GitLab 测试交付** 查看只读跟踪的在途任务。已取得原流水线编号的任务可通过 EAC 跟踪该流水线，回执按仓库、隔离分支、提交 SHA 和流水线编号核对。旧台账确认撤回、过期或对账未执行后，原发起人可选 **迁移并重新审批**，保留任务编号和原审批引用。有网络超时、结果未知或回执不一致时，使用 **核对原回执** 恢复查询，等原网关给出可核验的证据。
5. 回退时停止当前 Hub 工作者，保留升级后的组件、原数据与 `gateway_cutover`。Jira 和 OA 改回旧地址，停用 EAC OA 审批，GitLab 恢复 `gitlab_endpoint` 并移除需要切回的 EAC 路由。对应查询切回旧网关时移除该服务的收藏导入配置。启动 Hub 后，新申请在旧网关提交。EAC 期间的审批可在 **EAC 历史审批** 查询，GitLab 在途任务仍核对各自的原回执。回退后 EAC 派发会重查当前路由和授权。

## 下线旧网关

1. 保持 `gateway_cutover` 中的原地址以及 EAC 地址，完成上面的切换。暂停旧网关的审批派发和其他旧写入客户端，保留原审批状态、时间线和流水线读取权限。备份 Hub 数据库和密钥库。归档范围是此 Hub 已记录的 OA 申请和配置项目下的 GitLab 交付任务。独立在旧网关发起的业务记录沿用原台账的留存流程。
2. 管理员打开 **企业应用 → 旧网关归档**，分别选择 **OA 工单** 和 **GitLab**，点击 **采集原审批与回执**。Hub 使用原员工当前仍有效的身份及资产授权读取台账，保存原编号、状态、可核验的回执和可用时间线。页面显示采集覆盖率及待对账数。可重新采集，已核验的回执在原接口暂时不可用时予以保留。原授权已撤销、响应遗失或无法验证的记录保留原标识，列入人工对账。
3. 在采集覆盖全部记录后，停止 Hub 的工作进程，在 `gateway_cutover` 中配置 `"legacy_offline": true`，以同一数据库和密钥库启动。启动时封存这些记录，缺少采集记录时会拒绝启用离线模式。确认 OA 历史和 GitLab 原回执均可读取后，下线原服务。已取得可核验流水线编号的任务仍可通过 EAC 查询该流水线及作业。
4. 管理员在归档页选择 **只看待对账**，到 OA 或 GitLab 的业务系统核实执行结果，再填写结论和业务审计证据编号。Hub 留存经办人及对账时间。人工结论与原系统回执分别记录，原申请和任务继续封存。自动迁移及同版本 OA 重申仍使用原网关可核验的未执行结论。OA 历史按原申请人和有效的 Hub 会话授权。员工可在任务群的测试交付列表中按任务编号查看 GitLab 回执，权限沿用当前项目和岗位配置。
5. 回退时停止 Hub 工作进程，恢复旧网关，并将 `legacy_offline` 设回 `false`。按上节切回所需服务的连接后使用同一份数据库与密钥库启动。原封存的审批、历史和人工结论会保留，新业务继续走所选网关的审批流程。

## 验收方法

员工打开 Jira 页加载项目，再查看工单详情、近期列表或按更新时间分页搜索。在智能体即时查询中核对同一员工可发现的搜索项目和第二页的工单编号。撤销 Jira 搜索订阅后，复查项目发现与搜索结果，再核对另有授权的工单详情。打开 OA 页输入工单号，检查标题、状态和版本。

在测试 Hub 中预置两个员工各自的旧书签和收藏，切到 EAC 后，核对只能导入本人且当前授权允许的引用。OA 验收覆盖重复撤回、时间线及状态凭证、重复发起对账、原结果未知时拒绝重申，以及确认未执行后独立审批新申请。

在测试环境用两个不同项目的员工分别查询获准工单及 GitLab 项目。交叉查询、查询同项目中他人的 OA 工单，以及停用员工或封禁 EAC 工作负载后的调用，应被拒绝。模拟 Jira、OA 和 GitLab 的整链验收由 EAC 仓库的 `TestQwenPawLive` 驱动。任务群联调覆盖 EAC 代码提交、源码版本变化、测试审批、回执恢复、失败证据和岗位撤销。QwenPaw 的 `test_delivery_execution.py` 验证原网关流程。

`tests/unit/hub/test_gateway_cutover.py` 使用同一 SQLite 数据库模拟切换、归档、停止旧网关和回退。验收核对原回执、归档覆盖率、跨员工访问拒绝、人工对账权限和重复决策处理，并检查下线后的旧网关调用与写入计数。
