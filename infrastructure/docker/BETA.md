# AiPartner 邀请制内测部署

该部署覆盖移动 Web、FastAPI、ARQ、PostgreSQL + pgvector、Redis 和 HTTPS 网关。内测入口使用网关邀请凭据，注册和聊天继续使用各自的应用账号。默认关闭主动评估，便于控制小规模验收的模型调用。

## 启动

1. 复制 `infrastructure/docker/beta.env.example` 为仓库根目录的 `.env.beta`。填入 `CHATANYWHERE_API_KEY`，默认使用 `CHATANYWHERE_MODEL=gpt-6.1-terra` 和 `CHATANYWHERE_DECISION_MODEL=gpt-6.2-sol`。带图片的对话会直接把图片交给该 ChatAnywhere 模型，模型需要支持图片、JSON 和流式输出。另填入仅含字母和数字的随机 `BETA_DB_PASSWORD` 以及 `BETA_INVITE_HASH`。用 `docker run --rm -it caddy:2-alpine caddy hash-password` 交互生成邀请密码哈希，保留配置示例中的单引号。
2. 本地使用示例的回环地址和端口。对外邀请时，将 `BETA_SITE_ADDRESS` 设为已解析到部署机的域名，将 `BETA_BIND_HOST` 及 HTTP/HTTPS 端口设为服务器实际入口，确保 Caddy 能签发证书。只对外暴露网关端口。
3. 从仓库根目录执行以下命令。首次启动会构建移动端和后端镜像、迁移数据库，并初始化决策、对话、记忆和本地向量模型的默认配置。初始化时根据 ChatAnywhere 环境配置激活决策、回复和记忆的默认模型，停用历史 DeepSeek 配置，并保留其调用历史。

```sh
docker compose --env-file .env.beta -f infrastructure/docker/compose.beta.yml up -d --build --wait
docker compose --env-file .env.beta -f infrastructure/docker/compose.beta.yml ps
```

本地访问 `https://localhost:8443/mobile/`。Caddy 为 localhost 生成测试证书，验证时使用它的根证书。可用 `docker compose --env-file .env.beta -f infrastructure/docker/compose.beta.yml cp gateway:/data/caddy/pki/authorities/local/root.crt ./beta-local-root.crt` 导出，再用 `curl --cacert beta-local-root.crt --user tester https://localhost:8443/health` 检查。公开域名使用正式证书。初次向量生成需要下载 Qwen3 Embedding 0.6B 的量化权重，应用与 Worker 共用持久化缓存。内测初始化会将旧的 BGE-M3 默认配置升级为当前支持的模型。已有记忆文本保留，检索仅比较同模型的向量。

## 发布和恢复

线上 UAT 主机使用 `bash ~/deploy/aipartner/deploy-uat.sh` 手动发布 `uat1.0`。服务器从 GitHub 获取分支最新提交，使用提交号标记镜像，确认数据库备份可读，随后运行迁移并等待 API 和 Worker 健康。首次安装时，将 `infrastructure/docker/deploy-uat.sh` 复制到上述路径。运行账户需要有现有部署所用的非交互式 Docker 权限。

- 发布前保留当前 `BETA_APP_IMAGE` 的镜像标签，对 PostgreSQL 做自定义格式备份。用 `pg_dump -Fc` 生成备份，例如通过 `docker compose exec -T postgres pg_dump -U companion -Fc -f /tmp/companion.dump companion` 和 `docker compose cp postgres:/tmp/companion.dump ./companion.dump`。两条命令都需要使用上述 Compose 文件和环境参数。
- 将备份恢复到独立的空数据库后校验 Alembic 版本和用户、会话、消息、记忆的行数。若涉及音频，另备份 `audio` 卷。发布后的向后不兼容迁移通过备份恢复并切回旧镜像处理。
- `ps` 检查 API 与 Worker 健康状态，`logs --tail 100 api worker gateway` 排查异常。外部用户访问只分发邀请凭据和 HTTPS 地址。账号注销后还应按内测约定处理备份副本的保留周期。

## 内测验收

使用两个测试账号及独立浏览器会话。验证邀请入口、注册与伴侣配置、实际模型回复、同账号换设备恢复和跨账号隔离。停止 Worker 后提交消息并确认返回已接受，再启动 Worker 验证同一回合得到处理。发送一个明确的测试事实，确认记忆提取、摘要和召回，最后注销测试账户并检查其会话撤销及后台清理。

云端语音合成由 Compose 的 `audio-worker` 在内部网络提供。部署前将所需厂商凭据写入 `~/deploy/aipartner/.env.audio`，权限设为 `0600`。可用 `AUDIO_WORKER_ENV_FILE` 指定其他位置。该文件支持 `FISH_API_KEY`、`VOLCENGINE_API_KEY`、`DASHSCOPE_API_KEY` 和 `DASHSCOPE_WORKSPACE_ID`，仅加载到 Audio Worker。发布脚本验证 API 容器能访问 Worker；随后可用测试账号为一条短回复生成语音并播放。

如果服务器需要通过已授权的 HTTP 或 HTTPS 出站代理访问 Fish Audio，在同一文件设置 `FISH_PROXY_URL` 后重新创建 Audio Worker。代理地址必须能从容器内访问。该设置只用于 Fish Audio，HTTPS 证书验证保持开启。

## Android APK 版本检查（开发中）

版本记录迁移为 `0029_app_releases`。`APK_STORAGE_DIR=/data/apk` 使用独立 `apk` 持久卷，API 只读挂载；文件命名为 `android-<version_code>.apk`。只有 PostgreSQL 中 `android/stable` 已发布的版本才可访问。现有 Caddy Basic Auth 保持不变。

接口：`GET /api/updates/android/check?version_code=1`，返回 `status` (`none`、`optional`、`required`)、`latest` 和 `download_url`。APK 下载为 `GET /api/updates/android/<version_code>/apk`；历史记录为 `GET /api/updates/android/history`。Android 使用已认证的同源 WebView 请求流式下载，原生插件写入私有缓存并验证长度、SHA-256、包名、版本及签名。不要公开下载路由或转移内测凭据。

运维发布工具：在 `apps/server` 执行 `uv run python -m scripts.publish_android_release --help`。指定现有已签名 APK、Android SDK 的 aapt/apksigner 路径及经确认的现有生产证书 SHA-256 指纹；默认只检查并输出元数据，只有显式指定 `--publish` 才写入配置的存储和数据库。API 挂载为只读，运维需使用单独获授权的可写环境。统计：`uv run python -m scripts.android_version_stats`（仅输出聚合，不提供公开管理 API）。

Android 版本由 Gradle 属性 `companionVersionCode` 和 `companionVersionName` 指定，默认仍为现有 1 / 0.1.0。正式升级必须使用相同应用 ID、签名及 WebView 服务源，且 versionCode 严格递增；签名密钥不在本仓库生成或保存。
