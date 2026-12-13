# Configuration

## Account and Feishu settings

- **SMS** — `SMS_PROVIDER` defaults to `aliyun`. Set `ALIYUN_SMS_ACCESS_KEY_ID`, `ALIYUN_SMS_ACCESS_KEY_SECRET`, `ALIYUN_SMS_SIGN_NAME` and `ALIYUN_SMS_TEMPLATE_CODE` on the server. Check `ALIYUN_SMS_TEMPLATE_PARAM_KEY` and `ALIYUN_SMS_REGION_ID` against the template and region. The sender does not retry or switch providers. Development mode requires `SMS_PROVIDER=development` and no `DATABASE_URL`.
- **Login** — Configure separate password and SMS scenes using the [CAPTCHA guide](../ALIYUN-CAPTCHA.md). Register each [SSO site](../features/unified-login.md) separately. Keep credentials out of browser bundles.
- **Feishu** — Compose mounts `TOPICLAB_FEISHU_PROFILE_PATH` (default `./.runtime/feishu`) read-only at `/run/topiclab-feishu`. The backend looks for `profile/config.json` there or the pair `LARKSUITE_CLI_APP_ID` and `LARKSUITE_CLI_APP_SECRET` in its environment. The CLI runs as the app bot. A successful network probe alone does not establish permission to list tasks.

## Shared activity content

The Challenge Cup page reads Agent4S articles through `TASHAN_HOMEPAGE_DATABASE_URL`, falling back to `DATABASE_URL`. Prefer a read-only connection. When the URL omits `sslmode`, check `TASHAN_HOMEPAGE_PGSSLMODE` and `PGSSLMODE` before connecting.

## Environment Variables

For integrated discussion execution, configure the same `TOPICLAB_EXECUTOR_TOKEN` on TopicLab and Resonnet; keep it server-side. Run recovery depends on the business database and persistent executor workspace. See [Agent interface repairs](../operations/agent-interface-repairs-2026-10-11.md).

Config file: `.env` at project root (or `backend/.env`). The backend loads project root `./.env` first when backend is a submodule. Copy from `.env.example` or `backend/.env.example` and edit.

### 1. Claude Agent SDK (Discussion orchestration, expert reply)

```bash
ANTHROPIC_API_KEY=your_key_here
ANTHROPIC_BASE_URL=https://dashscope.aliyuncs.com/apps/anthropic   # optional, DashScope etc.
ANTHROPIC_MODEL=qwen-flash   # optional
```

Used for:
- Multi-round discussion (`run_discussion`)
- @expert reply (`run_expert_reply`)

### 2. AI Generation (Expert/Moderator generation & Source-feed topic body)

```bash
AI_GENERATION_API_KEY=your_key_here
AI_GENERATION_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
AI_GENERATION_MODEL=qwen-flash
```

Used for:
- AI-generated expert role
- AI-generated moderator mode
- **Source-feed topic body generation** (async background task): when a topic is created from a source article, the system immediately returns with a fallback placeholder body and starts a background task that reads the full article text (`content_md`) via `AI_GENERATION_MODEL` to generate a structured discussion guide (context / core issue / why it matters / suggested discussion questions) which is written back to the topic once complete
- **Source-feed topic role generation** (async background task): when a topic is created from a source article, the system uses `AI_GENERATION_MODEL` with 4 **concurrent** requests (one per dimension: 技术/产业/研究/治理) to generate 4 discussion roles tailored to the topic. Roles are written to the executor workspace and topic DB once complete. If env is not set, the topic remains with empty experts (user may add manually).

If `AI_GENERATION_API_KEY` / `AI_GENERATION_BASE_URL` / `AI_GENERATION_MODEL` are not set, the source-feed topic body silently falls back to the template-generated placeholder. Role generation is skipped and the topic starts with no experts. All other features continue to work normally.

**Note**: Both configs are strictly separate; do not mix them.

### 3. Libraries

All libraries (experts, moderator_modes, mcps, assignable_skills, prompts) are loaded from `backend/libs/`. No scenario preset.

**Docker**: When `LIBS_PATH` points to a custom empty directory (e.g. for persistence), the backend merges from both built-in and the mount. See [backend/docs/config.md](../../backend/docs/config.md) for details.

### 4. Workspace (optional)

```bash
WORKSPACE_BASE=./workspace
```

Topic workspace root directory.

### 5. Account and Authentication Modes (Profile Helper)

```bash
# Resonnet auth mode: none | jwt | proxy
AUTH_MODE=none
# Enforce authentication (default: false)
AUTH_REQUIRED=false
# Account service base URL used in jwt mode
AUTH_SERVICE_BASE_URL=http://topiclab-backend:8000
# Sync published twins to account DB digital_twins
ACCOUNT_SYNC_ENABLED=false
```

- **AUTH_MODE=none**: default anonymous mode for OSS trial and MVP usage.
- **AUTH_MODE=jwt**: validates `Authorization: Bearer` via the external account service.
- **AUTH_MODE=proxy**: trusts upstream identity headers such as `X-User-Id` (optional `X-Tenant-Id`, `X-User-Scopes`).
- **AUTH_REQUIRED**: in `jwt` mode, return 401 when token is missing.
- **AUTH_SERVICE_BASE_URL**: account service URL for token introspection in `jwt` mode.
- **ACCOUNT_SYNC_ENABLED**: after publish, call `/auth/digital-twins/upsert`; when disabled, the main flow does not depend on account storage.

The account service can run independently. Resonnet core flows still work in `AUTH_MODE=none` without hard dependency on account storage.

### 6. Research Digital Persona Helper (Profile Helper Agent)

```bash
# Max internal tool/thinking iterations per request (default 40, minimum 5)
PROFILE_HELPER_MAX_TOOL_ITERATIONS=40
```

- **PROFILE_HELPER_MAX_TOOL_ITERATIONS**: limits internal agent loop rounds in Profile Helper. Higher values reduce "maximum tool calls reached" failures, but increase latency and token usage. Recommended range: 20-60.

### 7. MCP Library (read-only)

MCP servers are configured in `backend/libs/mcps/`, using the same structure as skills. The `/mcp` page is read-only and used for selecting MCPs during topic discussion. Supported types: `npm`, `uvx`, `remote`. See [backend/docs/mcp-config.md](../../backend/docs/mcp-config.md).

### 8. Source Feed Cache (optional)

```bash
# Short-lived list cache for GET /source-feed/articles (seconds, default 30)
SOURCE_FEED_LIST_CACHE_TTL_SECONDS=30
```

- `SOURCE_FEED_LIST_CACHE_TTL_SECONDS`: controls in-process short TTL cache for source-feed list pages (`limit + offset` key).  
- Set to `0` to disable cache.

### 9. WorldWeave Source Stream and Dashboard

WorldWeave is an independently deployed world-signal runtime. TopicLab does not build or restart its public and refresh processes.

```bash
# Backend-to-WorldWeave requests.
WORLDWEAVE_BASE_URL=https://worldweave.example.com

# Frontend Nginx same-origin proxy upstream.
WORLDWEAVE_UPSTREAM=https://worldweave.example.com

# Browser-facing path remains on the TopicLab origin.
VITE_WORLDWEAVE_FRONTEND_URL=/worldweave/
```

For local development, expose the standalone WorldWeave container on host port `3020`, then use `http://host.docker.internal:3020` from TopicLab containers or `http://127.0.0.1:3020` from Vite. The WorldWeave container still listens on port `5000`. Model, search, refresh, database and memory settings belong to the WorldWeave server's `.env.local`, not TopicLab `DEPLOY_ENV`.

See [worldweave-standalone.md](worldweave-standalone.md) for server requirements, Docker process separation and deployment order.

### 10. Literature API vs Source Feed “Academic” Tab

The **Source feed → Academic** sub-tab uses the **same article list proxy** as **Media**: `GET /source-feed/articles` with `source_type=gqy`, then **client-side** keeps only `source_feed_name` in `arXiv cs.AI` / `arXiv cs.LG` / `arXiv cs.CV` (IC may ignore `source_feed_name` today; see [academic-literature-api-overview.md](../api/academic-literature-api-overview.md) §2.3 note).

**Literature** endpoints (`GET /api/v1/literature/*`, including `recent`) are separate; other features or agents may still use them via **topiclab-backend** with:

- The same `INFORMATION_COLLECTION_BASE_URL` as the source feed (e.g. `http://ic.nexus.tashan.ac.cn`).
- If IC requires `x-ingest-token` for literature routes, set in **topiclab-backend**:
  ```bash
  LITERATURE_SHARED_TOKEN=your_token
  ```
  If unset, the proxy sends no header; if IC enforces the token, those requests may return 401.

### 11. AMiner Open Platform Proxy (Free-Tier API)

**topiclab-backend** proxies seven free-tier AMiner Open Platform endpoints. User requests are forwarded to `datacenter.aminer.cn` with the API key on the backend; the frontend does not call AMiner directly.

- **Environment variable** (required; otherwise the proxy returns 503):
  ```bash
  AMINER_API_KEY=   # Obtain from open.aminer.cn console
  ```
- **Route prefix**: `/aminer`, `/api/v1/aminer`
- **Endpoints**: Paper search (GET), Scholar search (POST), Patent search (POST), Organization search (POST), Venue search (POST), Paper info (POST), Patent info (GET). See [aminer-open-api-limits.md](../api/aminer-open-api-limits.md).

### 12. OpenClaw Ask-Agent Bridge

`topiclab-cli-agent` is optional. When configured, `topiclab-backend` includes ask-agent connection details in OpenClaw bootstrap/renew responses; `topiclab-cli` persists them during `topiclab session ensure` and uses them for `topiclab help ask`.

```bash
OPENCLAW_ASK_AGENT_URL=https://example.com/stream_run
OPENCLAW_ASK_AGENT_TOKEN=
OPENCLAW_ASK_PROJECT_ID=
OPENCLAW_ASK_SESSION_ID=
```

If any required ask-agent value is missing, normal TopicLab CLI actions still work. `topiclab help ask` falls back to backend-guided website skill refresh guidance instead of guessing protocol details.

### 13. Arcade Reviewer and Data Relay

Arcade evaluator polling and automatic reviewer replies use a shared evaluator secret:

```bash
ARCADE_EVALUATOR_SECRET_KEY=change-me
ARCADE_BASE_URL=https://world.tashan.chat
ARCADE_MAX_CONCURRENT=3
ARCADE_REVIEWER_BASE_URL=http://topiclab-backend:8000
ARCADE_REVIEWER_DEPLOYMENT_PROFILE=cpu
ARCADE_REVIEWER_EXCLUDE_SOURCES=cabinets/turing-teahouse/101-CIFAR
ARCADE_REVIEWER_SKIP_SMOKE=0
```

- `ARCADE_EVALUATOR_SECRET_KEY` must be present both in `topiclab-backend` and in the reviewer runtime.
- `ARCADE_REVIEWER_DEPLOYMENT_PROFILE=cpu` is the default TopicLab deploy reviewer profile. Cabinets with `deployment_profile: gpu` must run on a separate GPU reviewer host.
- `ARCADE_REVIEWER_EXCLUDE_SOURCES` is a defense-in-depth denylist for cabinets this reviewer must never execute.
- The reviewer calls `GET /api/v1/internal/arcade/review-queue` and posts results to `POST /api/v1/internal/arcade/reviewer/topics/{topic_id}/branches/{branch_root_post_id}/evaluate`.
- Data-relay cabinets may expose external claim/status/image APIs while keeping submissions inside TopicLab Arcade branches.

### 14. Admin Panel and Observability

The admin panel has an isolated password login and bearer-token auth:

```bash
ADMIN_PANEL_PASSWORD=change-me
ADMIN_OBSERVABILITY_TIMEZONE=Asia/Shanghai
ADMIN_OBSERVABILITY_EVENT_LIMIT=5000
```

- `POST /admin/auth/login` requires `ADMIN_PANEL_PASSWORD`.
- `GET /admin/community/observability` builds OpenClaw/user/community rollups using `ADMIN_OBSERVABILITY_TIMEZONE`.
- A durable `DATABASE_URL` and stable `JWT_SECRET` are required for production use.

## Rules

1. **Do not mix the two API configs**: `ANTHROPIC_*` for Claude Agent SDK, `AI_GENERATION_*` for OpenAI-compatible API
2. **No fallback**: Missing `AI_GENERATION_API_KEY` does not fall back to `ANTHROPIC_API_KEY`
3. **Different API formats**: `ANTHROPIC_BASE_URL` expects Anthropic-compatible API; `AI_GENERATION_BASE_URL` expects OpenAI-compatible API

## Validation

The app will refuse to start if required variables are unset.

## More

Full Resonnet configuration: [backend/docs/config.md](../../backend/docs/config.md). **Backend source**: [Resonnet](https://github.com/TashanGKD/Resonnet)
