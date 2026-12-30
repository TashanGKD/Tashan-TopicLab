# 他山统一认证的通知邮箱

## 登录和补填

创建他山账号时可选填通知邮箱。填写后与账号一并保存，不需要邮箱验证码。留空可完成注册。手机号和短信要求不变。

注册后的邮箱补填仅为已配置的来源启用。Gaia 生产来源为 `https://gaia.tashan.ac.cn`。用户登录、注册或复用他山登录态时，已有格式正常的邮箱可直接返回 Gaia。缺少邮箱时，授权接口返回 HTTP 428 和 `EMAIL_REQUIRED`，页面提示填写邮箱。点击“保存并继续”后，`POST /auth/sso/email` 按用户资料版本更新 `user_profiles.email`，随后正常授权。手机号登录、短信注册流程保持不变。

邮箱只检查格式。系统不要求收件人提供验证码或点击链接，不把填写的邮箱作为身份凭证、账号找回依据或已验证的联系方式。账号资料已更改时需要重新确认。其他站点不触发补填。

## 两类邮件

- 注册时填写邮箱或首次补填成功后，账号服务在响应返回后尝试发一封“欢迎来到他山”，发件人显示为“他山”。欢迎邮件提供纯文本和 HTML 两种正文。HTML 版用一张内嵌 PNG 呈现他山 Logo、标题和青山背景，避免依赖 Outlook 的 CSS 背景支持。正文和按钮仍为 HTML。素材或标题更新后，用装有中文字体和 Playwright Chromium 的环境运行 `python3 scripts/render_welcome_banner.py`，检查并提交生成的 `banner.png`。邮件中的社区入口指向 https://tashan.ac.cn/ 。欢迎邮件不含验证码、个人信息或赛事文案。已有邮箱不补发。账号和收件地址分别去重，最多每分钟 60 封，失败或限流不阻塞登录。记录表 `sso_welcome_mail` 中的 accepted 表示 SMTP 服务受理，无法据此判断用户已读或邮箱归属。
- 后续由授权运营方选定赛事成员及内容，服务端内部函数 `send_gaia_notice(uid, subject, content)` 只向该他山账号当前登记的邮箱发信。它检查 Gaia 成员资格、账号使用策略和地址格式。发件人显示为“星语 · 盖亚太空望远镜科学发现 AI 挑战赛”，主题自动添加同名赛事前缀，正文附比赛名称和官网。无自动群发任务，无对外通用发信接口。批量操作前需另行确认收件范围、去重、退信及退订策略。
- 欢迎邮件使用 `welcome@auth.tashan.ac.cn`，赛事通知使用 `notice@gaia.tashan.ac.cn`。两套 SMTP 账号分别认证，邮件头和信封发件人保持一致，配置缺失时不切换到另一个账号。因未验证邮箱归属，不要在通知中附带个人敏感信息或登录凭据。

## 发信和部署

使用阿里云邮件推送杭州区的触发邮件地址，账号服务通过 `smtpdm.aliyun.com` 的 465 端口建立 TLS 连接。服务器以 0600 权限原子写入 `/etc/tashan/sso-mail.env`，目录由 root 管理。每行一项 KEY=value，无引号。禁止把密钥写进仓库、通用 .env、前端、日志或构建产物。

| 配置 | 内容 |
| --- | --- |
| SSO_MAIL_REQUIRED_ORIGINS | 生产仅填写 Gaia 的精确 HTTPS 来源，无尾斜杠。空值关闭补填 |
| SSO_MAIL_SENDER | 他山欢迎信 `welcome@auth.tashan.ac.cn` |
| SSO_MAIL_PASSWORD | 他山欢迎信独立 SMTP 密码 |
| GAIA_MAIL_SENDER | 赛事通知 `notice@gaia.tashan.ac.cn` |
| GAIA_MAIL_PASSWORD | Gaia 独立 SMTP 密码，不与他山共用 |
| SSO_MAIL_CODE_SECRET | 沿用原配置名，用于欢迎邮件收件地址去重，至少 32 字节随机数的无填充 URL 安全 Base64 编码 |

发布前运行 `python3 scripts/deploy/check-sso-mail.py` 并分别测试两个 SMTP 账号登录。回滚到单发件账号版本时，须同步恢复该版本的邮件配置备份并重建账号服务，保持去重密钥不变。认证专用和全量发布均加载 `scripts/deploy/sso-mail.yml`，只给账号后端附加配置，需要 Compose 2.24 或更高版本。手工重建账号服务时也要加载该覆盖文件。

发布后核对镜像、服务就绪状态、唯一生效来源、未登录拒绝写入和浏览器跳转。停用补填时清空 SSO_MAIL_REQUIRED_ORIGINS 并重建账号服务。回滚保留新增记录表。旧版邮箱验证码接口已移除，历史验证表不再参与登录。
