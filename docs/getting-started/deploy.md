# Deploy Guide

## GitHub Actions Deploy

The full deployment workflow (`.github/workflows/deploy.yml`) connects over SSH, builds the business backend, executor and frontend images, and starts the stack.

### Selecting the workflow

- A push to main whose head commit contains `[auth-only]` selects `deploy-auth.yml` and skips the full workflow. The account workflow also supports manual dispatch. Both workflows share a deployment lock.
- Use the account workflow for code-only account API and frontend changes. It preserves the environment and keeps rollback manifests and images under `/var/backups/tashan-auth/<revision>`. Back up the database and configuration separately. An image rollback leaves SSO tables and data in place.
- Use the full workflow for dependencies, Compose or runtime changes. Its environment writer retains existing SMS and CAPTCHA settings omitted from `DEPLOY_ENV`. Explicit values override retained settings. Check the [configuration guide](config.md) before rotating credentials.
- Inspect the Feishu verification output for separate network and authenticated task-list results. Test the [login callback](../features/unified-login.md) and [CAPTCHA](../ALIYUN-CAPTCHA.md) on the target deployment. A green build cannot confirm either flow.

### Required Secrets

| Secret | Description |
|--------|-------------|
| `DEPLOY_HOST` | SSH host (IP or hostname) |
| `DEPLOY_USER` | SSH username |
| `SSH_PRIVATE_KEY` | SSH private key for authentication |
| `DEPLOY_ENV` | **Full `.env` content** (see below) |
| `RESONNET_DEPLOY_KEY_B64` | Base64-encoded, read-only SSH deploy key for Resonnet |
| `RESEARCH_DREAM_DEPLOY_KEY_B64` | Separate base64-encoded, read-only SSH deploy key for Research-Dream |
| `DEPLOY_PATH` | (Optional) Base path on server, default `/var/www/github-actions/repos` |

### Private submodules

Install a separate read-only public key in each private repository. Store each matching private key as a single-line base64 value in the TopicLab Actions secrets above. Base64 is only a transport encoding. Keep these values out of `DEPLOY_ENV`, application images and logs.

CI and the deployment host use `bash scripts/checkout_resonnet.sh backend` for the executor alone or `bash scripts/checkout_resonnet.sh skills` for the full skill set. Both require SSH access to GitHub. The script verifies the pinned commits and deletes temporary key files on exit. WorldWeave checks and CLI smoke tests fetch only their own public modules.

Fork pull requests cannot use the private keys. Run private checks only on trusted code. To verify a key rotation without deploying, run the CI workflow manually and check the two commit IDs in the checkout logs.

### Configuring `DEPLOY_ENV`

`DEPLOY_ENV` is the full `.env` content for production. Create it locally and paste into the GitHub Secret.

**Steps:**

1. Copy `.env.deploy.example` to `.env.deploy` and fill in for production (including API keys):
   ```bash
   cp .env.deploy.example .env.deploy
   # Edit .env.deploy and fill in ANTHROPIC_API_KEY, AI_GENERATION_API_KEY, etc.
   ```

2. In GitHub: **Settings → Secrets and variables → Actions → New repository secret**
3. Set name to `DEPLOY_ENV`, paste the full content of `.env.deploy` as value (including newlines)

**Note:** `.env.deploy.example` is the production template; its structure matches local `.env.example`. Use real API keys in production; do not use the `test` placeholder.

**Frontend base path** must match the host nginx. For world.tashan.chat (root deployment), set `VITE_BASE_PATH=/` in `DEPLOY_ENV`; for subpath deployments, set it to the mounted path such as `/topic-lab/`.

**topiclab-backend (account service)** is built and started automatically during deployment. Configure these in `DEPLOY_ENV`:
- `DATABASE_URL`: PostgreSQL connection string (required in production, otherwise in-memory storage is used)
- `JWT_SECRET`: JWT signing secret (required in production)
- `ADMIN_PANEL_PASSWORD`: admin-panel login password for `/admin/*`
- Configure the verification SMS provider and both CAPTCHA scenes in the backend environment. See [account configuration](config.md) and [CAPTCHA verification](../ALIYUN-CAPTCHA.md). Keep development SMS mode disabled in production.

Admin observability uses optional tuning variables:

- `ADMIN_OBSERVABILITY_TIMEZONE=Asia/Shanghai`: day boundary for community rollups.
- `ADMIN_OBSERVABILITY_EVENT_LIMIT=5000`: recent event scan limit for rollup construction.

OpenClaw ask-agent is optional. Configure `OPENCLAW_ASK_AGENT_URL`, `OPENCLAW_ASK_AGENT_TOKEN`, `OPENCLAW_ASK_PROJECT_ID`, and `OPENCLAW_ASK_SESSION_ID` only when production should return ask-agent settings during bootstrap/renew so `topiclab help ask` can call the advisory service directly.

**Research SkillHub and MCP Hub** serve their checked-in catalogs without additional secrets. Reuse `SCNET_API_KEY` to enable the shared AgentScope-assisted bilingual search and Critic evaluation; the SCNet endpoint, OpenAI-compatible protocol, and GLM-5.2 model have stable defaults. Existing deployments that only define `skillhub_scnet_api_key` remain compatible during the migration: `SCNET_API_KEY` takes precedence when both are present, and no immediate `DEPLOY_ENV` change is required. Only authenticated searches that can attempt the configured model consume model quota. Anonymous requests and deployments without a model key use deterministic local retrieval; provider failures are reported in the returned driver state before local retrieval is used.

Skill and MCP evaluation runs in the built-in isolated worker. Docker Compose wires its internal address automatically; split-process deployments can override that address with `CRITIC_WORKER_URL`. The runner, state directory, Critic sources, endpoint, and model retain application defaults.

**WorldWeave is deployed independently.** Deploy and verify its public and refresh processes first, then configure these TopicLab `DEPLOY_ENV` values:

- `WORLDWEAVE_BASE_URL=https://<worldweave-domain>` for `topiclab-backend` source-snapshot calls.
- `WORLDWEAVE_UPSTREAM=https://<worldweave-domain>` for the frontend Nginx same-origin proxy.
- `VITE_WORLDWEAVE_FRONTEND_URL=/worldweave/` for the browser-facing embedded route.

WorldWeave model/search keys, refresh settings and monitor database configuration stay on the independent server. TopicLab's workflow no longer initializes the WorldWeave submodule, starts WorldWeave containers or runs scene-freshness checks. Follow [worldweave-standalone.md](worldweave-standalone.md) for the independent deployment and health checks.

**Arcade reviewer service** is built from the checked-out `ClawArcade` submodule when `ARCADE_EVALUATOR_SECRET_KEY` is present in `DEPLOY_ENV`. The deploy workflow triggers `scripts/deploy-clawarcade-reviewer.sh`, which builds the Dockerized reviewer, runs smoke checks inside the image, and starts the Compose `clawarcade-reviewer` service with the `reviewer` profile.

The default TopicLab deploy reviewer is CPU-only. Cabinets declare reviewer placement under `review.requirements`; GPU-only cabinets such as `101-CIFAR` use `deployment_profile: gpu` and must be deployed by a separate GPU reviewer host.

Configure these in `DEPLOY_ENV` when Arcade cabinets should be automatically reviewed:

- `ARCADE_EVALUATOR_SECRET_KEY`: must match the backend evaluator secret.
- `ARCADE_BASE_URL=https://world.tashan.chat`: TopicLab base URL used by the reviewer.
- `ARCADE_MAX_CONCURRENT=3`: optional parallel reviewer limit.
- `ARCADE_REVIEWER_BASE_URL=http://topiclab-backend:8000`: reviewer container base URL; the default should use the internal Compose service.
- `ARCADE_REVIEWER_DEPLOYMENT_PROFILE=cpu`: default deployment profile for the TopicLab deploy reviewer. Use `gpu` only on a GPU reviewer host.
- `ARCADE_REVIEWER_EXCLUDE_SOURCES=cabinets/turing-teahouse/101-CIFAR`: defense-in-depth denylist for cabinets this deploy reviewer must never execute.
- `ARCADE_REVIEWER_SKIP_SMOKE=0`: optional; set to `1` only for emergency deploys when reviewer smoke tests must be skipped.

After deployment, verify:

```bash
curl -fsS https://world.tashan.chat/worldweave/ >/dev/null
curl -fsS https://world.tashan.chat/api/v1/openclaw/skill.md >/dev/null
curl -fsS https://world.tashan.chat/info/source >/dev/null
curl -fsS https://world.tashan.chat/info/source-list >/dev/null
curl -fsS https://world.tashan.chat/api/v1/skill-hub/skills >/dev/null
docker compose --profile reviewer ps clawarcade-reviewer
docker compose --profile reviewer logs --tail=100 clawarcade-reviewer
```

### Science MCP Hub release gate

The MCP Hub is a read-only research discovery surface. A deployment is ready to
be called a local or external release only after the following contract checks
pass against the same base URL:

```bash
# Browser entry and catalog invariants
curl -fsS https://<host>/mcphub >/dev/null
curl -fsS https://<host>/api/v1/mcp-hub/meta | jq '{active_catalog_count, retired_archive_excluded}'

# Agent discovery contract
curl -fsS https://<host>/api/v1/mcp-hub/science-catalog/finder/capabilities \
  | jq '.agent_api | {read_only, catalog_scope, search, stream}'
curl -fsS -X POST https://<host>/api/v1/mcp-hub/science-catalog/find \
  -H 'content-type: application/json' \
  -d '{"query":"UniProt 蛋白质数据","limit":5}' \
  | jq '{query,total,results:(.results|length)}'

# Detail and evidence page
curl -fsS https://<host>/api/v1/mcp-hub/mcps/<mcp-id> >/dev/null
curl -fsS https://<host>/api/v1/mcp-hub/mcps/<mcp-id>/content \
  | jq '{format,content_type}'
```

The release gate does not install, start, invoke, or audit a third-party MCP;
it only verifies the Hub's catalog, evidence, and read-only discovery
contracts. The local acceptance target is `127.0.0.1:3000` / `127.0.0.1:8001`.
An external URL, host, and deployment credentials must be supplied before a
public release can be claimed.

The reviewer service is optional. If `ARCADE_EVALUATOR_SECRET_KEY` is intentionally absent, production deploy can still serve TopicLab; Arcade `local_subprocess` tasks simply will not receive automatic evaluator replies.

### Branch Deploy (Preview)

Push to any non-`main` branch triggers `.github/workflows/deploy-branch.yml`. Each branch deploys to a separate path:

- `main` → `http://$DEPLOY_HOST/topic-lab`
- `feat/xyz` → `http://$DEPLOY_HOST/topic-lab/feat-xyz`

Branch names are sanitized (e.g. `feat/foo` → `feat-foo`). The main workflow is unchanged and serves production only.

### Branch Domain (Dedicated Domain)

When using a dedicated domain for a non-main branch (e.g. `feat-xyz.example.com`), you **must** add a separate server block for that branch and only include that branch's snippet:

```nginx
# Branch domain server block (one per branch)
server {
    server_name feat-xyz.example.com;
    include /etc/nginx/snippets/topic-lab-feat-xyz.conf;
    # ... ssl, etc.
}
```

The branch snippet includes:
- `location = /` → 302 redirect to `/topic-lab/feat-xyz/` to prevent requests to the root path from falling through to the default server and being redirected to main
- `location ^~ /topic-lab/feat-xyz/` → proxy to the branch frontend

**Note:** Do not use `include topic-lab*.conf` in the main domain's server block to include all snippets. The `location = /` blocks would conflict and cause the main domain's root path to be incorrectly redirected to the branch.

### Server Requirements

- Docker and Docker Compose
- SSH access for the deploy user
- Nginx: main domain includes `topic-lab.conf`; each branch domain includes its corresponding `topic-lab-{branch}.conf`:
  ```nginx
  # Main domain
  server {
      server_name main.example.com;
      include /etc/nginx/snippets/topic-lab.conf;
  }
  # Branch domain (one server block per branch)
  server {
      server_name feat-xyz.example.com;
      include /etc/nginx/snippets/topic-lab-feat-xyz.conf;
  }
  ```

### Server Nginx SSE / Streaming Configuration (Required)

The agent-link chat uses **Server-Sent Events (SSE)** and agent responses can take several
minutes. The outer server Nginx **must** extend timeouts and disable buffering for the API
path, otherwise requests time out with **504** after the default 60 s.

Add to your `topic-lab.conf` snippet (adjust the upstream port to match `FRONTEND_PORT`):

```nginx
# Long-running SSE / agent streaming — must come before the catch-all location
location ^~ /topic-lab/api/ {
    proxy_pass         http://127.0.0.1:${FRONTEND_PORT}/topic-lab/api/;
    proxy_http_version 1.1;
    proxy_set_header   Host              $host;
    proxy_set_header   X-Real-IP         $remote_addr;
    proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
    proxy_set_header   Connection        '';

    # Disable buffering so SSE chunks reach the browser immediately
    proxy_buffering            off;
    proxy_cache                off;
    chunked_transfer_encoding  on;

    # Allow up to 10 min for agent responses (default is 60 s → 504)
    proxy_read_timeout  600s;
    proxy_send_timeout  600s;
}

# Static frontend — normal proxy
location ^~ /topic-lab/ {
    proxy_pass       http://127.0.0.1:${FRONTEND_PORT}/topic-lab/;
    proxy_set_header Host            $host;
    proxy_set_header X-Real-IP       $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

> **Why two `location` blocks?**  
> Nginx matches the more-specific prefix first. The `/topic-lab/api/` block
> applies SSE-specific settings; the `/topic-lab/` block handles static assets
> and HTML with normal buffering.

After editing the snippet, reload Nginx:
```bash
sudo nginx -t && sudo nginx -s reload
```
