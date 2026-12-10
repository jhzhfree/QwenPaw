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
3. 发布 OA 查询和处理工具。为员工配置获准工单、OA 个人账号委托以及写入申请权限。员工查询工单获取版本，选择完成或退回并填写意见，再提交给网关审核。
4. 网关撤销登记或 AD 在线复核确认停用后，后续调用被拒绝。

[enterprise-mcp 的 QwenPaw 发行方配置](https://github.com/jhzhfree/enterprise-mcp/blob/feature/qwenpaw-enterprise-delivery/docs/integration.md#qwenpaw-hub-员工工作负载) · [OA 接入契约](https://github.com/jhzhfree/enterprise-mcp/blob/feature/qwenpaw-enterprise-delivery/docs/oa-work-orders.md)

## 第二里程碑 · OA 我的申请

上一版本完成了员工身份与三项企业连接。OA 办理跨越员工提交、独立审核和再次执行三个环节，员工需要跨页面、设备或 Hub 重启找回同一申请。本里程碑优先补齐这个连续办理流程。个人智能体从聊天调用企业工具需要单独确定执行身份、会话数据和业务写入授权。

1. 在 **Hub → 企业应用 → OA 工单** 查询工单并提交办理。新申请自动进入 **我的申请**。列表按员工隔离，显示工单号、动作、版本和时间，支持加载更早的记录。
2. 审核人在 enterprise-mcp 审批。员工在 **我的申请** 打开对应记录查看网关最新状态。看到 `APPROVED` 后点击 **继续办理已批准申请**，Hub 重新检查状态，并提交初次申请的工单、版本、动作、意见和幂等键。
3. `APPLIED` 表示 OA 已办理。回执为 `STALE` 时，重新查单确认版本后提交新申请。状态为 `UNKNOWN` 时，由审核人按原申请对账。无法取得网关状态时，先用该请求键核实受理记录。
4. 升级前的记录可用原请求键和原表单继续查询或办理。

Hub 在发送前保存加密的原始参数，按员工和已配置的 OA 服务隔离。Hub 启动时扩展现有 `control.db`。备份时一并保留 Hub 的 `secrets/.vault_key`，恢复时使用同一组数据库和密钥。列表保留本地提交记录，审批状态和回执每次由网关核验。链接到另一 OA 服务时，原服务记录继续归属原配置。

| Hub 接口 | 用途 |
| --- | --- |
| `POST /api/hub/enterprise/oa/requests` | 持久化并提交新申请。相同键和参数再次提交时查询状态。相同键搭配不同参数返回冲突。 |
| `GET /api/hub/enterprise/oa/requests` | 列出当前员工及当前服务下的申请记录。 |
| `GET /api/hub/enterprise/oa/requests/{request_key}` | 向网关查询审批状态或回执。 |
| `POST /api/hub/enterprise/oa/requests/{request_key}/resume` | 按已存原参数续办已批准申请。已办结申请返回网关状态和回执。 |

## 第三里程碑 · 私人智能体查询企业应用

本节记录 M3 的普通聊天行为。升级 M4 后，请从下节的 **智能体即时查询** 进入。

更新 Hub 和员工运行时至同一版本。若运行时采用 Docker，从同一提交使用 `deploy/Dockerfile` 构建镜像，在 Hub 运行时设置中选择该镜像并重新创建员工容器，保留工作区数据。在企业配置的顶层加上 `"chat_tools_enabled": true`，重启 Hub。该设置默认关闭。启用前确认员工运行时所选模型所在的数据处理范围获准接收企业资料。员工使用原有 Hub 账号登录，在 **企业应用** 确认可在聊天中查询，再打开自己的智能体发起一条新消息。

| 员工提问示例 | 智能体工具 | 授权依据 |
| --- | --- | --- |
| 公司采购设备需要哪些审批？请附知识来源。 | `search_enterprise_knowledge` | AKB 员工映射、知识库与文档 ACL。默认按当前提问匹配有权限的库，兼容 `knowledge.fixed_base`。 |
| Jira 的 OPS-42 现在是什么状态？或查询 OPS 的近期工单。 | `query_enterprise_jira` | enterprise-mcp 的工作负载登记、Jira 工具和项目范围。 |
| OA-1001 工单的状态和版本是什么？ | `read_enterprise_oa_order` | enterprise-mcp 的 OA 工具、工单范围和办理账号映射。 |

工具随登录 Hub 后从个人控制台发起的原生智能体聊天提供。Hub 为每轮签发最长五分钟的查询授权，内部监听器同时校验授权和个人运行时凭据。每次读取重新复核员工会话，并由 AKB 或网关执行资源授权。AD 停用的生效时延取决于部署的目录复核窗口。网关移除工作负载后拒绝新的 Jira 和 OA 查询。超时后可以发起新一轮。OA 写入继续使用 **企业应用 → OA 工单 → 我的申请**。

工具结果进入当前智能体所选模型的上下文，并按该会话的历史和保留策略处理。撤权影响后续查询。已交付的内容仍按企业的数据保留流程处理。一次工具调用最多向模型交付约 24 KB。结果过大时可缩小查询范围，也可在企业应用中查看。

## 第四里程碑 · 员工即时查询与撤权

同步升级 Hub 和员工运行时，保留企业配置顶层的 `"chat_tools_enabled": true`。员工登录后打开 **Hub → 企业应用 → 智能体即时查询**，选择一个使用 QwenPaw 原生运行时的私人智能体，输入知识问题、Jira 工单号或 OA 工单号。每次查询独立。如果需要追问，在新问题中提供工单号或检索主题。OA 办理继续通过 **OA 工单 → 我的申请** 提交并审核。

`POST /api/console/enterprise-query` 接收 `agent_id` 和 `question`，由 Hub 定位当前员工的个人运行时，并签发本次查询的授权。运行时使用所选智能体的模型，查询期间关闭模型回退。取数仍由 AKB 或 enterprise-mcp 核验员工、工作负载及资源权限。Hub 在交付答案前再次复核员工会话。没有成功取数时，页面显示拒绝或服务错误，并丢弃模型生成的答案。

即时查询只在本次请求的内存上下文中处理问答，结果不写入 QwenPaw 会话、项目文件、长期记忆或后台任务。普通聊天不会注入企业查询授权。即时查询响应禁用缓存，员工可清除问答，切换标签页也会清除。模型端及上游服务的日志和留存按各自部署策略管理。每次查询最长 60 秒，最多发起六次企业读取。同一员工运行时最多同时处理两条即时查询。

**升级前已有的资料**　M3 普通会话里的企业内容可能已存在于对话、记忆、摘要和导出中。M4 即时查询不读取这些历史，但原聊天、记忆及其索引仍按既有保留策略工作。需要停止普通聊天继续引用旧资料时，按企业留存要求定位并处理受影响的会话、派生记忆和索引，备份及导出需单独处理。

## 第五里程碑 · 接入检查与查询审计

管理员打开 **Hub → 企业应用 → 接入检查**，点击 **运行接入检查**。`POST /api/hub/admin/enterprise/check` 使用当前管理员的员工身份，返回本次检查时间、认证来源和即时查询开关。企业应用尚未配置时，也可以从该页确认各项配置状态。

| 检查项 | 检查内容 |
| --- | --- |
| Active Directory | 使用已配置的会话读取账号做 LDAPS 绑定，并读取配置的搜索基准。 |
| AKB | 使用员工身份列出当前可见的知识库，页面仅显示数量。 |
| Jira | 使用 MCP `tools/list` 检查工单详情和近期列表工具。 |
| OA | 使用 MCP `tools/list` 检查工单查询和提交办理申请工具是否可见。检查过程不会提交申请。 |

检查报告区分配置缺失、工具部分可见、权限拒绝、限流、超时和服务不可用。报告仅反映当前管理员账号，员工的知识库、项目、工单授权仍按各自身份核验。检查测试的是目录读取及工具发现，具体工单读取与审批写入需要分别验收。若 Hub 启动失败或目录故障导致管理员无法认证，从 Hub 服务日志定位配置或连接问题。

已认证的即时查询在响应头 `X-QwenPaw-Enterprise-Query-Id` 带回查询编号，员工可以从页面复制。管理员在 **审计日志** 搜索该编号，可看到 `enterprise.query` 和已获授权的 `enterprise.read` 事件。查询事件表示 Hub 返回的状态，读取事件表示具体连接器的结果，包括网关用业务状态返回的权限拒绝。常见状态为 `403` 权限拒绝、`429` 限流、`502` 服务或模型失败和 `504` 超时。失败请求可以没有上游读取事件，例如个人运行时启动失败。

审计记录只保存员工身份、查询编号、时间、服务和状态，沿用 Hub 审计数据库和管理员访问权限。问答、业务资源编号、工具参数、令牌和连接地址不写入这些事件。若审计存储暂时不可用，Hub 记录日志并保留查询原有结果。

## 验收

使用两名员工和部分不重叠的知识库、Jira 项目及 OA 工单。分别验证知识目录与检索、固定单库兼容、项目列表、单工单查询及越权拒绝。验证 OA 审批前无写入，审批后有回执，重复执行返回原回执。撤销一名员工的网关登记后，验证另一名员工可继续使用。切换为实际企业服务前验证真实 Jira 与 OA 的个人或受限账号、权限、状态映射和回执。

提交新 OA 申请后刷新页面并重启 Hub，再用原员工会话打开记录。检查同事的列表与续办接口均无法访问该申请。审核通过后从列表执行两次，OA 台账只有一笔写入。撤销已批准申请的工作负载登记后，续办应被拒绝。模拟首次响应丢失，验证申请记录仍可通过列表找到。

在 **智能体即时查询** 分别用两个员工账号查询相同编号，核对返回与各自权限一致。先查询一条有权记录，再撤销该工作负载或项目权限。使用同一问题发起新查询，应得到拒绝结果。确认普通聊天历史、长期记忆和项目目录未新增查询内容，切换标签页再返回也没有旧答案。尝试用即时查询办理 OA 工单时，确认 OA 台账无写入。关闭 `chat_tools_enabled` 并重启后，检查即时查询入口关闭，确认企业工作台的原有查询流程可用。

在管理员账号下运行接入检查，核对 AD、AKB、Jira 和 OA 的结果与实际配置一致。用普通员工访问检查接口应被拒绝。分别记录成功和撤权后失败的查询编号，在审计日志中搜索并核对各读取服务和状态。重启 Hub 后应仍可查询原审计记录，且记录中没有问答或业务对象编号。
