# QwenPaw Hub 企业单点登录

企业可以给 QwenPaw Hub 配置受信的 OIDC 身份提供方。员工从登录页选择 **使用企业单点登录**，登录后继续使用原有的个人智能体、工作区、知识库映射和企业工作负载。Hub 通过 ID Token 中的 AD `objectGUID` 找到同一个员工。账号状态和管理员资格由当前 AD 目录决定。

有企业身份中心的团队可以分别为 QwenPaw Hub 和 Octop 建立 OIDC 客户端。每个客户端拥有独立受众、秘密和回调，AKB 与 enterprise-mcp 继续使用各入口原有的员工与工作负载映射。身份提供方已启用 Windows 集成认证时，域主机上的浏览器按身份提供方策略完成认证。

## 接入

1. 在 Hub 开启 LDAPS 会话复核，配置管理员组、只读会话账号和 AD CA。使用只读会话账号验证员工的 `objectGUID`、UPN、启用状态及管理员组。[AD 部署指南](HUB_AD_zh.md)
2. 设置 `control_plane.public_base_url` 为员工访问的 HTTPS 地址。反向代理将浏览器流量转发给 Hub。若外部地址有路径前缀，回调和登录页使用同一前缀。
3. 在身份提供方创建保密型 OIDC Web 客户端，使用 Authorization Code、PKCE S256、`RS256`、`client_secret_basic` 与 `openid`。精确登记 `{public_base_url}/api/auth/oidc/callback` 为查询参数回调地址。配置客户端 ID Token 中的 `ad_object_guid` 为受信 LDAP 映射生成的规范 UUID 字符串。员工登入后可用同一个 AD GUID 识别，员工账号、密码和角色继续由企业目录管理。
4. 将客户端秘密写入部署服务账号可读的文件，在 `QWENPAW_HUB_OIDC_CONFIG_FILE` 设置下列 JSON 的绝对路径，重启 Hub。`issuer` 值应与身份提供方声明完全一致。授权、令牌和 JWKS 地址从企业身份提供方元数据取得，由部署者固定。私有 CA 供 Hub 核对身份提供方证书。

```json
{
  "issuer": "https://sso.example.org/realms/company",
  "authorization_endpoint": "https://sso.example.org/realms/company/protocol/openid-connect/auth",
  "token_endpoint": "https://sso.example.org/realms/company/protocol/openid-connect/token",
  "jwks_uri": "https://sso.example.org/realms/company/protocol/openid-connect/certs",
  "client_id": "qwenpaw-hub",
  "client_secret_file": "/run/secrets/qwenpaw-oidc-client",
  "ad_guid_claim": "ad_object_guid",
  "password_login_enabled": true,
  "ca_file": "/run/config/company-ca.pem"
}
```

使用系统信任的证书链时可省略 `ca_file`。`password_login_enabled` 默认允许域密码与单点登录并用，便于试点切换。单点登录通过现场验收后，可设置为 `false`，重启使浏览器和 API 都只接受本 Hub 配置的企业单点登录。维护外部地址时更新启动配置及身份提供方注册，再一起切换。已运行的 Hub 设置页面保留当前单点登录外部地址。

## 登录与撤权

- 员工选择 **使用企业单点登录**，完成企业登录后回到发起时的页面。授权流程最长五分钟。回调由发起浏览器接收，登录页在同源 HTTPS 连接上消费 45 秒内有效的一次性票据。Hub 会话从登录 API 响应交给客户端。
- AD 同一 `objectGUID` 的 UPN 改名后仍归属原有员工。AD 停用、过期或管理员组变更后，会话按 Hub 在线复核窗口失效。网络或目录故障由登录页反馈，恢复后可重新发起。
- 在 **Hub → 账号区 → 退出所有 Hub 会话** 确认后，同一员工现有的 Hub 会话和基于原会话签发的即时查询授权失效。个人工作区、目录账号及其他员工会话保留。身份提供方本身的会话按企业策略管理。

| 接口 | 用途 |
| --- | --- |
| `GET /api/auth/status` | 获取 Hub 登录方式和单点登录入口。 |
| `GET /api/auth/oidc/start` | 创建当前浏览器的授权流程。可提供 Hub 内相对目标地址。 |
| `GET /api/auth/oidc/callback` | 用授权码、PKCE 和配置的客户端证明换取 ID Token，验证固定签发方及公钥并生成浏览器交接票据。 |
| `POST /api/auth/oidc/finish` | 同源完成交接，在线检查 AD 后领取 Hub 会话。 |
| `POST /api/auth/sessions/revoke` | 使用本人 Hub 会话使已发会话失效。 |

## 验收与运维

```bash
qwenpaw hub-maintenance check --config /etc/qwenpaw/hub.yaml --probe-directory --probe-oidc
```

`--probe-oidc` 通过 HTTPS 检查固定 JWKS 地址和可用的签名公钥。反向代理与身份提供方的访问日志仅记录回调路径和状态，回调参数交由认证链路处理。Hub 审计记录 `auth.oidc_login` 和 `auth.revoke_sessions` 及安全分类。轮换身份提供方签名键时可并存发布旧公钥和新公钥。Hub 在下一次授权码交换时检查当前 JWKS。

现场验证两名员工和一名目录管理员。核对已有员工的工作区、AKB 权限和网关登记，域密码与单点登录应映射到相同 Hub 主体。变更管理员组或停用员工后复验撤权。分别演练身份提供方和 AD 不可用、单点登录重启、旧票据过期、退出全部会话以及从 RC1 控制面快照恢复。Hub 快照保存员工与 GUID 的映射。恢复时一同备份并重新配置独立的 OIDC JSON、客户端秘密和 CA。

可通过部署配置撤回单点登录启用项并重启，恢复既有 AD 登录路径。仅使用单点登录的部署需在变更窗口安排目录管理员复验访问。使用生产业务系统前，按发布基线验收真实提供方、目录和目标服务。

[产品发布基线](HUB_ENTERPRISE_RELEASE_zh.md) · [M447–M546 开发与验收](HUB_ENTERPRISE_M447_M546_zh.md)
