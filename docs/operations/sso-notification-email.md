# 他山统一认证的通知邮箱

## 用户流程

启用的网站按统一认证登记的 HTTPS 来源精确匹配。Gaia 的来源为 `https://gaia.tashan.ac.cn`。登录、注册或复用他山登录态后，首次授权前需要验证通知邮箱。页面预填已有地址，用户可以修改。点击发送才会发出一封验证码邮件。验证码有效期 10 分钟，每次最多尝试 5 次，重发间隔 60 秒，重发成功后旧码失效。Gaia 登录请求本身有效期 5 分钟，若已超时，从 Gaia 重新登录即可复用已验证的地址。

邮箱验证完成后才会更新统一账号的 `user_profiles.email` 和资料版本。并发修改资料需要重新确认。更换邮箱后，受保护站点的旧会话在下次复核时失效。上线前已有的未验证用户也会在下一次会话复核时被要求重新登录。未列入配置的站点继续原流程。

## 发信和部署

阿里云邮件推送杭州区使用已启用的触发邮件地址。后端通过 `smtpdm.aliyun.com` 的 465 端口建立 TLS 连接，使用发信地址及其独立 SMTP 密码认证。Gaia 邮件的发件人显示名为「星语 · 盖亚太空望远镜科学发现 AI 挑战赛」，主题为「【星语 · 盖亚太空望远镜科学发现 AI 挑战赛】邮箱验证码」。只发送固定的验证邮件，不开放任意收件人、主题或正文的通用发信接口。

在服务器上以 0600 权限原子写入 `/etc/tashan/sso-mail.env`，目录由 root 管理。使用每行一项的 KEY=value 格式，无引号。不要写入仓库、通用 .env、前端、日志或构建产物。

| 配置 | 内容 |
| --- | --- |
| SSO_MAIL_REQUIRED_ORIGINS | 已批准的网站来源，逗号分隔，无尾斜杠。空值关闭 |
| SSO_MAIL_SENDER | 已验证的触发邮件发信地址 |
| SSO_MAIL_PASSWORD | 独立的 SMTP 密码，使用 20 位随机大小写字母和数字 |
| SSO_MAIL_CODE_SECRET | 独立随机密钥，使用至少 32 字节随机数的无填充 URL 安全 Base64 编码 |

上线前运行 `python3 scripts/deploy/check-sso-mail.py` 并从生产网络测试 SMTP 登录。连接认证成功仅说明凭据可用。实际投递需单独授权收件人，并检查收件箱。认证专用发布和全量发布均加载 `scripts/deploy/sso-mail.yml`，只给账号后端附加配置，需要 Compose 2.24 或更高版本。未配置文件的环境默认关闭。手工重建账号后端时也要加载该覆盖文件。

发布后核对镜像版本、账号服务就绪状态、已启用来源、未登录拒绝发码以及浏览器跳转。紧急停用时清空 SSO_MAIL_REQUIRED_ORIGINS 并按相同配置重建账号后端。回滚时可使用认证发布保存的镜像和回滚清单，保留新增记录表。不要打印解析后的生产 Compose 配置。

## 未来筛选赛事通知对象

由获授权的后台按赛事实际收件范围筛选。当前 Gaia 的他山用户以 `gaia.members.provider = 'topiclab'` 和 `topiclab_user_id` 关联统一账号。只选择非访客、账号策略允许、当前邮箱和验证记录一致的账号。可用以下只读统计核对范围，不返回个人邮箱。发信前仍要按赛事范围、用户偏好和退信记录过滤并去重。验证邮箱不代表订阅推广邮件。

```sql
SELECT count(DISTINCT p.email)
FROM gaia.members AS m
JOIN public.users AS u ON u.id = m.topiclab_user_id
JOIN public.user_profiles AS p ON p.user_id = u.id
JOIN public.sso_verified_emails AS v ON v.user_id = u.id
LEFT JOIN public.sso_user_policy AS policy ON policy.user_id = u.id
WHERE m.provider = 'topiclab' AND NOT u.is_guest
  AND coalesce(policy.enabled, 1) = 1
  AND v.email_hash = encode(sha256(convert_to(p.email, 'UTF8')), 'hex');
```

验证码表仅保存带密钥的校验值，过期后不能使用。每次发码清理超过一天的请求记录，无需新增定时任务。
