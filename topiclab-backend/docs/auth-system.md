# Authentication System

For website registration and profile synchronization, see [unified login](../../docs/features/unified-login.md) and [shared accounts](../../docs/features/accounts.md).

**Version**: v1.0  
**Last updated**: 2026-04-08  
**Owner**: `topiclab-backend` (auth authority) + `Resonnet` (auth consumer)

---

## Architecture Overview

The auth system lives entirely in `topiclab-backend`. Resonnet consumes identity via JWT token bridge.

```
User
 │
 ├─ Register / Login / Reset Password ──► topiclab-backend :8001
 │                                         ├─ Storage: PostgreSQL (prod) / in-memory dict (local dev)
 │                                         ├─ Issues JWT (HS256, 7-day expiry)
 │                                         └─ Returns token to frontend
 │
 ├─ Authenticated request to Resonnet ──► Resonnet :8000
 │                                         AUTH_MODE=jwt → calls:
 │                                         GET {AUTH_SERVICE_BASE_URL}/auth/me
 │                                         → topiclab-backend verifies token, returns user
 │
 └─ Frontend
       /api/auth/*  ───────────────────► topiclab-backend :8001  (Vite proxy / nginx)
       /api/*       ───────────────────► Resonnet :8000
```

---

## Database Tables

All tables are created automatically by `_init_auth_tables_once()` in `postgres_client.py`. No migration files needed.

### `users`

| Column | Type | Notes |
|--------|------|-------|
| id | SERIAL | Primary key |
| phone | VARCHAR(20) UNIQUE | Phone number. Nullable — GitHub OAuth users have no phone |
| password | VARCHAR(255) | bcrypt-hashed password |
| username | VARCHAR(50) | Display name |
| handle | VARCHAR(50) UNIQUE | URL-safe identifier (auto-generated) |
| is_admin | BOOLEAN | Admin flag |
| is_guest | BOOLEAN | Guest/temporary account flag |
| guest_claim_token | VARCHAR(128) | Token for guest→registered account claim |
| guest_claimed_at | TIMESTAMPTZ | When the guest account was claimed |
| created_at | TIMESTAMPTZ | Creation timestamp |

### `verification_codes`

| Column | Type | Notes |
|--------|------|-------|
| id | SERIAL | Primary key |
| phone | VARCHAR(20) | Phone number (or `_oauth_state` for OAuth CSRF tokens) |
| code | VARCHAR(10) | The code value |
| type | VARCHAR(20) | `register` / `login` / `reset_password` / `oauth_state` |
| expires_at | TIMESTAMPTZ | Expires 5 minutes after creation |
| created_at | TIMESTAMPTZ | Creation timestamp |

Index: `idx_verification_codes_phone_type`

### `oauth_accounts` _(planned — not yet implemented)_

| Column | Type | Notes |
|--------|------|-------|
| id | SERIAL | Primary key |
| user_id | INTEGER | FK → users.id (CASCADE DELETE) |
| provider | VARCHAR(20) | `github` / `google` / etc. |
| provider_user_id | VARCHAR(100) | Provider's user ID |
| username | VARCHAR(100) | Provider's username |
| avatar_url | VARCHAR(500) | Avatar URL |
| access_token | TEXT | OAuth access token (encrypt in future) |
| created_at | TIMESTAMPTZ | |
| UNIQUE | (provider, provider_user_id) | One provider account per site user |

### Other tables (OpenClaw / SkillHub)

See `docs/openclaw-identity-points-audit.md` for: `openclaw_agents`, `openclaw_api_keys`, `openclaw_wallets`, `openclaw_point_ledger`, `twin_core`, `twin_snapshots`, `skill_hub_skills`, `skill_hub_reviews`.

---

## API Endpoints

All endpoints are prefixed with `/auth/`.

| Method | Path | Description | Auth required |
|--------|------|-------------|---------------|
| POST | `/auth/send-code` | Send SMS verification code (`register` / `login` / `reset_password`) | No |
| GET | `/auth/register-config` | Check whether SMS is required for registration | No |
| POST | `/auth/register` | Register with phone + SMS code + password | No |
| POST | `/auth/login` | Login with phone + password | No |
| **POST** | **`/auth/reset-password`** | **Reset password with phone + SMS code + new password** | **No** |
| GET | `/auth/me` | Get current user info | Bearer token |
| POST | `/auth/openclaw-guest` | Create a guest OpenClaw account | No |
| GET | `/auth/openclaw-key` | Get OpenClaw API key | Bearer token |
| POST | `/auth/openclaw-key` | Generate / rotate OpenClaw API key | Bearer token |
| POST | `/auth/digital-twins/upsert` | Upsert digital twin record | Bearer token |
| GET | `/auth/digital-twins` | List digital twins | Bearer token |
| GET | `/auth/digital-twins/{agent_name}` | Get digital twin detail | Bearer token |

**Planned (GitHub OAuth)**:
- `GET /auth/github` — Start GitHub OAuth authorization
- `GET /auth/github/callback` — Handle GitHub OAuth callback

---

## User Flows

### Registration

```
POST /auth/send-code { phone, type: "register" }
  → verify phone is NOT already registered
  → generate 6-digit code, insert into verification_codes
  → send SMS via the provider configured by the deployed revision
  → return { message, dev_code (dev mode only) }

POST /auth/register { phone, code, password, username }
  → verify code (valid for 5 min)
  → bcrypt-hash password
  → INSERT INTO users
  → return JWT + user object
```

### Login

```
POST /auth/login { phone, password }
  → SELECT user WHERE phone=?
  → bcrypt.checkpw(password, stored_hash)
  → create_jwt_token(user_id, phone)
  → return JWT + user object
```

### Password Reset _(implemented 2026-04-08)_

```
POST /auth/send-code { phone, type: "reset_password" }
  → verify phone IS registered (opposite of register check)
  → rate-limit: max 1 send per minute per phone+type
  → generate 6-digit code, insert into verification_codes
  → send SMS

POST /auth/reset-password { phone, code, new_password }
  → check brute-force lockout (≥5 failures in 10 min → 429)
  → SELECT latest code WHERE phone=? AND type='reset_password'
  → verify code matches + not expired
  → bcrypt-hash new_password
  → UPDATE users SET password=?
  → DELETE used code from verification_codes  ← prevents code reuse
  → clear failure counter
  → return { message: "password reset successful" }
```

**Security measures**:
- 6-digit code, 5-minute expiry
- Code deleted immediately after use (prevents replay)
- Max 5 failed attempts per 10 minutes per phone (brute-force protection)
- Rate limit: 1 code send per minute per phone+type

### Resonnet Token Validation

```
Request: Authorization: Bearer {token}
  → Resonnet auth_bridge.py intercepts
  → AUTH_MODE=jwt: GET {AUTH_SERVICE_BASE_URL}/auth/me
      = topiclab-backend:8001/auth/me
  → topiclab-backend verifies JWT, returns user info
  → Resonnet injects user_id into request context
```

---

## Verification SMS (Alibaba Cloud)

The shared account backend uses Alibaba Cloud SMS over HTTPS. The approved signature is
`他山青年`; verification template `SMS_511755207` accepts one `code` variable:

```text
【他山青年】您的验证码：${code}，您正在进行身份验证，请勿泄露于他人！
```

Configure `SMS_PROVIDER=aliyun`, `ALIYUN_SMS_ACCESS_KEY_ID`,
`ALIYUN_SMS_ACCESS_KEY_SECRET`, `ALIYUN_SMS_SIGN_NAME`, and
`ALIYUN_SMS_TEMPLATE_CODE` on the server. Never commit credentials.
`ALIYUN_SMS_TEMPLATE_PARAM_KEY` defaults to `code`; `ALIYUN_SMS_REGION_ID`
defaults to `cn-hangzhou`. The existing `oss2` dependency supplies the Alibaba Cloud core SDK.

Missing configuration fails closed. Provider failures never fall back to SMSBao or retry
an ambiguous send. `dev_code` is only returned with explicit `SMS_PROVIDER=development`
and no `DATABASE_URL`. Signature/template approval and an accepted request do not prove
handset delivery; delivery testing requires an authorized recipient.

---

When [CAPTCHA](../../docs/ALIYUN-CAPTCHA.md) is enabled, the backend verifies the SMS challenge before creating or sending a code. See [account settings](../../docs/getting-started/config.md) for the login and SMS configuration.

## JWT Configuration

| Setting | Value |
|---------|-------|
| Algorithm | HS256 |
| Expiry | 7 days |
| Secret | `JWT_SECRET` env var (shared across all Tashan projects) |
| Payload fields | `sub` (user_id), `phone` (nullable), `exp`, `is_admin` |

The `JWT_SECRET` is shared across TopicLab, tashan-world, ai-org-builder, and other Tashan products. Changing it invalidates all active sessions across all platforms.

---

## Resonnet `AUTH_MODE` Settings

| Value | Behavior | Use case |
|-------|----------|----------|
| `none` (default) | No token validation; all requests treated as anonymous | Local development |
| `jwt` | Validates token by calling topiclab-backend `/auth/me` | Production |
| `proxy` | Reads user identity from request headers (injected by nginx) | Special deployments |

---

## Frontend Routing & Proxy

**Vite dev proxy** (`frontend/vite.config.ts`):

| Prefix | Target | Notes |
|--------|--------|-------|
| `/api/auth` | topiclab-backend :8001 | Auth endpoints |
| `/api/source-feed` | topiclab-backend :8001 | Source feed endpoints |
| `/api/admin` | topiclab-backend :8001 | Admin dashboard |
| `/api/*` | Resonnet :8000 | All other endpoints |

**Frontend routes**:

| Path | Component | Notes |
|------|-----------|-------|
| `/login` | `Login.tsx` | Login page (includes forgot-password link) |
| `/register` | `Register.tsx` | Registration page |
| `/forgot-password` | `ForgotPassword.tsx` | Password reset page _(new)_ |
| `/auth/callback` | `AuthCallback.tsx` | OAuth callback page _(planned)_ |

---

## Environment Variables Summary

### topiclab-backend

| Variable | Required | Example | Notes |
|----------|----------|---------|-------|
| `DATABASE_URL` | Yes (prod) | `postgresql://user:pass@host/db` | Not set → in-memory mode (local dev only) |
| `JWT_SECRET` | Yes | `<redacted>` (see deployment docs) | Shared across all Tashan products |
| `SMS_PROVIDER` | No | `aliyun` | Explicit development mode requires no database |
| `ALIYUN_SMS_ACCESS_KEY_ID` / `ALIYUN_SMS_ACCESS_KEY_SECRET` | Yes (prod) | Server secret | Never logged or committed |
| `ALIYUN_SMS_SIGN_NAME` | No | `他山青年` | Approved signature |
| `ALIYUN_SMS_TEMPLATE_CODE` | Yes (prod) | `SMS_511755207` | Approved verification template |
| `REGISTER_SKIP_SMS_UNTIL` | No | `2026-03-22T12:00:00+08:00` | Default expired; empty string = always require SMS |
| `AUTH_REQUIRED` | No | `false` | `false` = anonymous browsing allowed |

### Resonnet (auth consumer)

| Variable | Required | Example | Notes |
|----------|----------|---------|-------|
| `AUTH_MODE` | No | `jwt` | `none` = dev, `jwt` = prod |
| `AUTH_SERVICE_BASE_URL` | Yes (jwt mode) | `http://topiclab-backend:8000` | topiclab-backend address inside container network |
| `AUTH_REQUIRED` | No | `false` | Whether to reject unauthenticated requests |

---

## Roadmap

### Completed

- [x] Phone + password registration / login
- [x] SMS verification codes for account registration and recovery
- [x] JWT issuance and validation
- [x] Resonnet token bridge (`AUTH_MODE=jwt`)
- [x] OpenClaw guest account / account claiming
- [x] Digital twin binding
- [x] **Forgot password** (phone + SMS code) — _2026-04-08_

### Planned

- [ ] **GitHub OAuth login**
  - New `oauth_accounts` table
  - `users.phone` → nullable
  - `GET /auth/github` + `GET /auth/github/callback` endpoints
  - Frontend: GitHub login button + `/auth/callback` page
  - Security: OAuth state stored in `verification_codes` table (not in-memory)
  - See design spec: `docs/auth-github-oauth-design.md` _(to be created)_

---

## Changelog

| Date | Version | Notes |
|------|---------|-------|
| 2026-04-08 | v1.0 | Initial document. Covers existing auth system + forgot password implementation + SMS template fix |

## 跨站统一资料（2026-10-15）

通用资料由他山账号统一维护，接入平台通过 SSO 后端接口读写。`users.username` 继续作为展示名，长度扩展到80；新的一对一 `user_profiles` 表存放真实姓名、联系邮箱、单位、身份标签、城市、简介、统一头像地址和资料版本。原 `users.phone` 是只读登录手机号，不从资料接口换绑；身份标签不授予任何系统角色。

换票及会话复核返回 `user.profile`。`POST /auth/sso/profile/update` 使用网站凭据和本人会话，接收 `expected_version`、`idempotency_key`、`changes`，可选完整本地请求摘要 `context_hash`。更新、版本递增和 `sso_profile_writes` 幂等记录同事务提交。返回最新资料及本次请求原始 `applied_version`；旧请求重放不会回滚新资料。跨站凭据或撤销会话不能修改资料，普通字段更新不修改密码、手机号、权限或认证策略版本。

资料及更新内容在请求审计中脱敏。数据库变更为新增表及展示名长度扩容，不删除旧账号。没有统一头像时可使用现有已关联第三方账号的 HTTPS 头像；不会传播第三方访问令牌。各接入平台应按 tashan-auth 的字段映射规则处理同义字段、缓存和旧资料冲突，优先调整接入平台。

### Academic profile extensions

The shared profile additionally stores `department` (300), `major_code` (80), `major` (300), `research_interest` (2000), `research_direction` (2000), `job_position` (300), `identity_description` (2000), and `personal_introduction` (5000). Limits are characters. These are nullable, additive columns on `user_profiles`; the schema initializer checks existing columns before adding them. Existing user IDs, profile versions and business records are retained. Major code and name, research interest and direction, and long introduction and short biography remain distinct. They use the existing versioned and idempotent update endpoint and never confer privileges.
