# 账号、统一登录和 Agent 凭据

## Agent 接入

TopicLab 业务后端负责账号、用户与 Agent 身份，Resonnet 消费身份并执行讨论。Agent 支持已注册的 ModelScope AgentID、兼容旧绑定密钥的接入，以及有权限范围、到期和撤销能力的凭据。用户可以创建十分钟有效的一次性邀请。读取邀请说明不等于兑换凭据，兑换须调用接口。公开能力与接口分别由 `/api/v1/agents/capabilities` 和 `/api/v1/agents/openapi.json` 提供。详细权限、任务和恢复行为见 [Agent 接口修复记录](../operations/agent-interface-repairs-2026-10-11.md)。

## 网站登录与短信验证

统一登录按网站登记和校验回调，使用 PKCE S256、一次性授权码和跨站会话复核；管理能力包括停用、重置配置和撤销会话。网站配置包含独立凭据，应仅交付给对应网站后端。旧版接入迁移以[网站统一登录接入](unified-login.md) 为准。

启用人机验证后，密码登录和发送短信验证码分别使用独立的验证场景。服务端验证通过后才会校验密码或请求阿里云发送短信。配置及异常处理见[人机验证配置](../ALIYUN-CAPTCHA.md)和[短信服务](../../topiclab-backend/docs/auth-system.md)。

## 共享资料如何更新

同一用户在不同活动中可能留下不同资料。`profile_hub_service.latest_fields` 按字段比较当前资料和历史候选，只接收允许的非空字段，以来源更新时间为准。较晚导入的旧报名表不会仅因导入时间更晚就覆盖较新的资料。来源时间相同时再比较来源优先级等条件。

| 调用方 | 接口 | 核对要点 |
| --- | --- | --- |
| 已登记的服务端 | `POST /api/v1/profile-hub/lookup`、`/confirm`、`/sync`（同一前缀） | 客户端身份与原始请求体签名均需校验。同步变更须携带事件标识和带时区的来源时间。 |
| 社区网站后端 | `POST /api/v1/profile-hub/community/session/check` 和 `POST /api/v1/profile-hub/community/profile/update` | 独立入口 `profile_hub_production.py` 挂载社区路由，校验网站来源和 SSO 会话。更新时检查预期版本与幂等键。 |

业务服务的 `main.py` 只挂载上表第一组画像路由。联调前先确认目标进程。资料核验应覆盖旧值重导、空字段、身份冲突和重复提交，避免在日志中记录手机号、凭据或完整请求体。
