# WorldWeave 独立部署

## 如何判断刷新成功

先比对独立服务的运行提交和 TopicLab 记录的 WorldWeave 指针，再分别检查公网进程与刷新进程。记录原始信源时间、快照完成时间和 HTTP 响应时间。若页面能打开但数据过旧，检查后台刷新任务与最近一次成功快照。健康检查会复用快照，重复请求不能证明下载了新数据。详见[东盟专题修复记录](../operations/2026-08-09-worldweave-asean-reliability-repair.md)。

## 连接设置

WorldWeave 的公网应用与信源刷新进程独立部署，不再由 TopicLab 的 Docker Compose 或主部署工作流启动。TopicLab 只保留两条可配置连接：

- `WORLDWEAVE_BASE_URL`：`topiclab-backend` 读取信源快照的服务地址。
- `WORLDWEAVE_UPSTREAM`：TopicLab 前端 Nginx 的同源反向代理上游。

两个变量通常指向同一个 WorldWeave 公网源站，例如 `https://worldweave.example.com`。

## 服务器要求

- 能稳定访问 npm 官方仓库、模型 API、搜索与新闻信源。
- Docker 和 Docker Compose 可用。
- 建议至少 8 GB 内存；公网容器默认限制 2 GB，刷新容器默认限制 5 GB。
- 仅将反向代理端口暴露到公网；WorldWeave 容器仍监听 `5000`，宿主机使用 `127.0.0.1:3020` 避开已有服务，并限制来源。

部署前先在目标服务器检查外网连通性；HTTP 状态可以是鉴权失败，但不能是超时或 `000`：

```bash
curl -I --max-time 20 https://registry.npmjs.org/
curl -I --max-time 20 https://api.scnet.cn/
```

## 独立部署

目标服务器的 WorldWeave 部署目录需要一份仅由服务器读取的 `.env`，至少包含模型和信源密钥。不要把真实密钥提交到仓库。

`TashanGKD/worldweave` 的 `main` 分支会触发独立 GitHub Actions 部署。仓库需要配置 `DEPLOY_HOST`、`DEPLOY_USER`、`SSH_PRIVATE_KEY` 和 `DEPLOY_ENV` Secrets。部署工作流会构建并启动两个容器：

- `worldweave`：容器内监听 `5000`，通过 `WORLDWEAVE_HOST_PORT=3020` 绑定宿主机 `127.0.0.1:3020` 的公网缓存优先 Web/API 服务。
- `worldweave-refresh`：运行 `world-source-refresh-daemon.mjs` 的后台刷新服务及内部重任务 worker。

可通过服务器环境覆盖资源预算：

```bash
WORLDWEAVE_MEM_LIMIT=2g
WORLDWEAVE_REFRESH_MEM_LIMIT=5g
WORLDWEAVE_NODE_OPTIONS=--max-old-space-size=1536
WORLDWEAVE_REFRESH_NODE_OPTIONS=--max-old-space-size=4096
```

## 反向代理与验收

在独立服务器上设置 `WORLDWEAVE_HOST_PORT=3020`，并将 HTTPS 域名反向代理到 `127.0.0.1:3020`。部署后至少验证：

```bash
curl -fsS https://<worldweave-domain>/api/v1/openclaw/skill.md >/dev/null
curl -fsS 'https://<worldweave-domain>/api/v1/world/state?scene=global' >/dev/null
curl -fsS https://<worldweave-domain>/api/v1/world/source-knowledge/status >/dev/null
```

还需检查两个 Compose 服务均为 `healthy`，并确认刷新日志持续推进，没有重复 OOM：

```bash
docker compose ps
docker compose logs --tail=120 worldweave-refresh
```

## 与 TopicLab 版本锁同步

TopicLab 中的 `worldweave` 子模块指针是集成版本锁；线上运行仍由独立
`TashanGKD/worldweave` 仓库部署。发布顺序必须是：

1. 先将 WorldWeave 提交推送到其 `main`，等待独立 CI、Deploy 和线上健康检查成功。
2. 在 TopicLab 中把 `worldweave` 子模块切到线上实际运行的同一 SHA。
3. 提交并合并 TopicLab 的子模块指针，再执行 TopicLab 部署。

```bash
git -C worldweave fetch origin main
git -C worldweave checkout --detach <deployed-worldweave-sha>
git add worldweave
```

同机部署时，TopicLab 工作流会比较父仓库记录的 gitlink 与
`<DEPLOY_PATH>/worldweave` 独立仓库的当前 HEAD。两者不同或独立仓库含有
已跟踪的本地热补丁时，TopicLab 部署会直接失败，不会在版本不一致的情况下
继续重建主栈。远程 WorldWeave 不在同一部署目录时会跳过这个本机校验，
仍由独立服务自己的发布与健康检查负责版本确认。

## 接入 TopicLab

确认独立服务通过验收后，再更新 TopicLab 的 `DEPLOY_ENV`：

```bash
WORLDWEAVE_BASE_URL=http://host.docker.internal:3020
WORLDWEAVE_UPSTREAM=http://host.docker.internal:3020
VITE_WORLDWEAVE_FRONTEND_URL=/worldweave/
```

如果 WorldWeave 位于另一台服务器，则将前两个值都替换为稳定的 `https://<worldweave-domain>`。

TopicLab 前端继续对浏览器提供 `/worldweave/`、`/_next/*`、`/api/v1/world/*`、`/signals` 和 LiveBench 等同源路径，但请求会转发到独立服务器。TopicLab 主部署失败或重启时不会再停止 WorldWeave；WorldWeave 发布也不再重建 TopicLab 容器。
