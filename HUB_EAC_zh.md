# QwenPaw Hub 对接 EAC

将现有 Hub 企业应用的 Jira 和 OA 查询切换到 EAC，员工继续从 **企业应用** 或 **智能体即时查询** 使用自己的目录身份。Hub 校验员工会话和私人智能体，EAC 再复核员工工作负载、项目订阅和业务账号。OA 适配器同时核验工单归属。

## 配置与分步切换

1. 实例沿用 Hub 已配置的企业身份来源。使用 `QWENPAW_HUB_ENTERPRISE_CONFIG_FILE` 指向企业配置文件，保留 `issuer`、`instance`、`signing_key_file` 和 `workload_status_secret_file`。接入 EAC 时，`instance` 最长 64 个字符。
2. 将 `jira_endpoint` 改为 `https://eac.example.org/mcp/qwenpaw/jira`，重启 Hub。若先试用 Jira，可继续用现有 `oa_endpoint` 办理 OA 申请。试用 EAC 的 OA 查询时，将 `oa_endpoint` 设为 `https://eac.example.org/mcp/qwenpaw/oa`。此时 OA 页面提供查询，原审批记录通过原 OA 地址访问。
3. 为 EAC 设置 `EAC_QWENPAW_ISSUER`，其值与 Hub 的 `issuer` 一致。将同一份状态密钥分别挂载到 EAC 的 `EAC_QWENPAW_STATUS_SECRET_FILE` 和 Hub 的 `workload_status_secret_file`。使用至少 32 字节随机值的 base64url 编码。使用企业 CA 时配置 Hub 的 `ca_file` 和 EAC 的 `SSL_CERT_FILE`。
4. 员工在 Hub 企业应用页复制 `client_id`，管理员从员工资料取得 `user_id`，在 EAC 登记员工工作负载并批准项目订阅。Jira 和 OA 可分别配置业务账号与项目。OA 查询输入采用包含项目键的工单号，例如 `PLAT-42`。[EAC 登记与适配器配置](https://github.com/jhzhfree/eac/blob/feature/qwenpaw-eac-integration/docs/qwenpaw-hub.md)

## 验收方法

员工打开 Jira 页加载项目，再查看工单详情或近期列表。打开 OA 页输入工单号，检查标题、状态和版本。在启用即时查询的 Hub 中，可选自己的私人智能体询问同一工单。

在测试环境用两个不同项目的员工分别查询获准工单。交叉查询、查询同项目中他人的 OA 工单，以及停用员工或封禁 EAC 工作负载后的查询，应被拒绝。模拟 OA 与 Jira 的整链验收由 EAC 仓库的 `TestQwenPawLive` 驱动。
