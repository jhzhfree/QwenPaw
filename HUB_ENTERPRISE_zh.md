# QwenPaw Hub 企业应用交付

员工登录 Hub 后，在 **企业应用** 中检索 AKB、查询 Jira、办理指定 OA 工单。Hub 使用当前登录员工的内部身份发起请求。域账号和账号生命周期继续由 AD 管理。enterprise-mcp 决定员工可调用的工具、资源范围和办理账号，OA 或 Jira 仍负责业务状态与权限。

## 部署与身份

三个工程的对接分支为 `feature/qwenpaw-enterprise-delivery`。按 [AD 域登录](HUB_AD_zh.md) 配置 Hub。生产部署使用在线目录复核及 HTTPS。企业应用连接由部署人员配置，每个 HTTP 请求都由 Hub 生成有明确受众的短期 RS256 令牌。OA 和 Jira 使用每名员工唯一的 Hub 工作负载 ID，可在企业应用页面复制。员工身份以 Hub 内部 ID 关联，修改 UPN 时沿用同一工作区与工作负载。

在 `QWENPAW_HUB_ENTERPRISE_CONFIG_FILE` 设置此配置文件的绝对路径，部署后重启 Hub。私钥和凭据内容由进程从各自的文件读取。

```json
{
  "issuer": "https://hub.example.org/identity",
  "instance": "qwenpaw-production",
  "signing_key_file": "/run/secrets/qwenpaw-enterprise-rsa.pem",
  "workload_status_secret_file": "/run/secrets/qwenpaw-workload-status",
  "ca_file": "/run/config/company-ca.pem",
  "knowledge": {
    "origin": "https://akb.example.org",
    "audience": "akb-qwenpaw",
    "api_key_file": "/run/secrets/akb-qwenpaw-employee-key"
  },
  "jira_endpoint": "https://mcp.example.org/mcp/acme/jira/modern",
  "oa_endpoint": "https://mcp.example.org/mcp/acme/oa-work-orders/modern"
}
```

可分别启用三项服务。配置 Jira 或 OA 时，工作负载状态密钥须为 43 至 128 位的 URL 安全字符串。使用系统信任库时可省略 `ca_file`。将公开的 `/identity/.well-known/jwks.json` 和受密钥保护的 `/identity/v1/workloads/{client_id}/policy` 路由转发给 Hub。内网服务需信任部署所用的证书链。

## AKB 检索

1. 在 AKB 创建只含 `EMPLOYEE_READ` 范围的专用 API Key。将 Key 值交给 Hub，并在 AKB 信任配置中登记对应 `keyCode`。
2. 按用户 ID 建立 Hub 与 AKB 员工账号的一对一映射，将 Hub 签名公钥放到 AKB，配置独立的签发方、实例和受众。Hub 用户 ID 可从管理员成员列表或已登录的 `GET /api/hub/me` 获取。
3. 从企业应用知识库页加载可访问库。可以选择目标库，或按库名和说明在获准目录中自动选择最多四个库。配置 `knowledge.fixed_base` 可将此入口限制到一个已绑定的库，AKB 仍按员工 ACL 检查。结果按知识库分组，单库故障不会覆盖其他库的成功结果。

[AKB 员工委托配置](https://github.com/jhzhfree/akb/blob/feature/qwenpaw-enterprise-delivery/docs/EXTERNAL-API.md#qwenpaw-员工委托)

## Jira 与 OA

1. 在 enterprise-mcp 为 QwenPaw 配置独立 OAuth 发行方，开启托管工作负载并设置前缀 `qwenpaw`。把 Hub 企业应用页面中的工作负载 ID 登记到员工对应的网关 Agent。Jira 与 OA 都使用这个签发方，分别授予服务和资源范围。
2. 发布 Jira 工单详情和近期列表工具，按项目键分配权限。员工加载获准项目后可直接查询。留空工单编号时查询该项目近期工单。
3. 发布 OA 查询和处理工具。为员工配置获准工单、OA 个人账号委托以及写入申请权限。员工查询工单获取版本，选择完成或退回并填写意见。首次提交生成待审核请求。由网关中独立的审核人批准后，员工用**相同工单、版本、动作、意见和请求键**继续办理。结果可用请求键回查。刷新页面后可输入原请求键查询或继续办理。
4. 回执 `APPLIED` 表示已办理，`STALE` 表示工单状态或版本已变动。遇到后者应重新查询并创建新申请。结果未知时由审核人按原申请和 OA 回执对账。网关撤销登记或 AD 在线复核确认停用后，后续调用被拒绝。

[enterprise-mcp 的 QwenPaw 发行方配置](https://github.com/jhzhfree/enterprise-mcp/blob/feature/qwenpaw-enterprise-delivery/docs/integration.md#qwenpaw-hub-员工工作负载) · [OA 接入契约](https://github.com/jhzhfree/enterprise-mcp/blob/feature/qwenpaw-enterprise-delivery/docs/oa-work-orders.md)

## 验收

使用两名员工和部分不重叠的知识库、Jira 项目及 OA 工单。分别验证知识目录与检索、固定单库兼容、项目列表、单工单查询及越权拒绝。验证 OA 审批前无写入，审批后有回执，重复执行返回原回执。撤销一名员工的网关登记后，验证另一名员工可继续使用。切换为实际企业服务前验证真实 Jira 与 OA 的个人或受限账号、权限、状态映射和回执。
