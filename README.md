# AI Companion

当前进度见 [开发进度.md](开发进度.md)。第一到第六阶段已实现，第七阶段已做现场验证；桌面端长时间运行和全量后台调度还没有验收。

第一版本地桌面端。当前包含工程骨架、FastAPI、数据库公共层、Model Adapter，以及 Identity、Conversation、Persona、Memory、State、Dialogue 和 Infrastructure。用户消息和主动交流先做结构化决策，Quiet 不生成回复。后台任务先写入 PostgreSQL，再由 ARQ 投递。用户消息提交后会安排记忆提取，结果只先记为候选；写入后会记录重要性评估。来源可靠且与当前话题相关的候选可以进入本轮决策，但不会因此升为正式记忆。当前这句话会作为即时事实进入同一回合。

## 本地基础设施

```powershell
docker compose -f infrastructure/docker/docker-compose.yml up -d
```

## 后端

```powershell
cd apps/server
copy .env.example .env
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
uv run arq app.modules.infrastructure.worker.WorkerSettings
```

## 桌面端

```powershell
cd apps/desktop
pnpm install
pnpm dev
```

桌面端默认使用账号模式。在启动前，把 `COMPANION_ACCOUNT_URL` 设置为移动端使用的账号服务地址（例如 `http://127.0.0.1:8000`），再执行 `pnpm dev`。开发页面通过 `https://127.0.0.1:5173` 加载，API 经 Vite 同源转发。首次启动需有 OpenSSL（Windows 可使用 Git for Windows 自带的版本）。项目会生成本地 HTTPS 证书，Electron 只信任与此开发地址匹配的证书。服务端设置 `ACCOUNT_MODE=true`。登录后，桌面端会读取该账号的陪伴者和聊天记录。

如果账号服务通过内测 HTTPS 网关访问，在启动 Vite 的环境中同时设置 `COMPANION_GATEWAY_USER` 和 `COMPANION_GATEWAY_PASSWORD`。本地 Caddy 证书还可通过 `COMPANION_GATEWAY_CA_FILE` 指定根证书文件。邀请凭据只由开发代理转发。

若使用打包的客户端，在账号服务所在项目中运行桌面端的 `pnpm exec vite build`。账号服务启动时会挂载 `/desktop/`，Electron 从同一服务加载该页面。

需要运行原来的本地调试工作区时，先设置 `VITE_COMPANION_DESKTOP_LEGACY=1`，再执行 `pnpm dev`。调试模式由 Electron 启动独立本地 Python 服务。

## 多用户移动 Web

先在 `apps/mobile` 目录执行 `pnpm install --frozen-lockfile` 和 `pnpm build`，然后在 `apps/server` 目录运行以下命令。启动前需准备 PostgreSQL、pgvector 和 Redis。

```powershell
uv sync --locked
uv run alembic upgrade head
$env:ACCOUNT_MODE = "true"
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

另开一个终端，在同一目录设置 `ACCOUNT_MODE=true` 并运行 `uv run arq app.modules.infrastructure.worker.WorkerSettings`。使用浏览器打开 `http://127.0.0.1:8000/mobile/`。对外部署由 HTTPS 反向代理在同一域名转发 `/mobile/` 和 `/api/`，并为 SSE 关闭响应缓冲。API 与 Worker 应连接同一 PostgreSQL、Redis 和音频存储。多用户模式提供账号、聊天和通知管理 API。本地 Electron 使用默认模式和独立开发数据库。

开发移动页面时，可在 `apps/mobile` 执行 `pnpm dev` 并打开 `http://127.0.0.1:5174/mobile/`。Vite 会将 API 请求代理到已启动的账号服务。

移动端使用用户名和密码。注册后客户端继续登录，服务端返回初始化状态。可使用 `PROACTIVE_DAILY_BUDGET` 设置每位伴侣每 24 小时的主动评估上限，默认 24。`ACCOUNT_INTEGRATION_TESTS=1` 可启用真实 PostgreSQL 和 Redis 的账号集成用例。

邀请制内测使用 [HTTPS 容器部署说明](infrastructure/docker/BETA.md)。

移动聊天可从相册选择一张 JPEG、PNG 或 WebP，附带文字或单独发送。上传上限为 8 MB。服务端会校验并压缩图片，移除原始 EXIF。图片在历史消息中可点开，访问需要同一账号登录。

陪伴者直接查看已保存的图片，不再先生成文字摘要。带图片的决策、回复和修复使用多模态模型：配置了 `CHATANYWHERE_MODEL` 时用该模型，否则用 `DEEPSEEK_VISION_MODEL`。纯文字聊天仍使用数据库里的文本模型。可用 `MULTIMODAL_MODEL` 和 `MULTIMODAL_PROVIDER` 单独指定看图模型。最近 5 轮里最多再带 2 张历史图片，当前这轮的图片始终带上；用户明确换话题后不再附带旧图。这两个范围可以用 `IMAGE_CONTEXT_TURNS` 和 `IMAGE_HISTORY_LIMIT` 调整。

### iPhone 主屏幕安装

通过 Safari 打开移动端的 HTTPS `/mobile/` 地址，轻点分享，再选择「添加到主屏幕」。从主屏幕启动后，可使用同一账号登录。断网时显示离线提示。聊天和登录仍需要连接服务端。

在 `apps/mobile` 运行 `node --test tests/service-worker.test.mjs` 可检查离线回退和通知点击处理。启用 Web Push 时，为 API 和 Worker 配置同一组 `WEB_PUSH_PUBLIC_KEY`、`WEB_PUSH_PRIVATE_KEY` 和 `WEB_PUSH_SUBJECT`（如 `mailto:admin@example.com`）。使用 P-256 VAPID 密钥，公钥为 Base64URL 编码的未压缩公钥，私钥放在服务端秘密配置中。使用受信任的 HTTPS 打开应用，在「通知设置」开启设备通知并发送测试通知。iPhone 和 iPad 需要先把应用添加到主屏幕。

通知管理 API 需要数据库迁移 `0028_notifications`。账号模式的 OpenAPI 提供设备注册与订阅管理、通知列表和已读状态，以及通知偏好。设备订阅和账号推送开关分别设置，账号开关默认关闭。客户端切换账号前应在旧账号注销当前设备的订阅，再为新账号注册和绑定。

### Android 调试 APK

在装有 Node.js 22、JDK 21 和 Android SDK API 36 的环境中，配置 `JAVA_HOME` 与 `ANDROID_HOME`，然后在 `apps/mobile` 执行 `pnpm install --frozen-lockfile` 和 `pnpm apk:debug`。构建结果位于 `android/app/build/outputs/apk/debug/app-debug.apk`。

默认 APK 用于验证打包和启动。若要在调试 APK 中验证登录和聊天，构建前将 `COMPANION_ANDROID_DEBUG_ORIGIN` 设置为已部署移动端与账号 API 的同一 HTTPS 源，例如 `https://companion.example.com`。应用会打开该源的 `/mobile/`。该调试入口要求 Android 信任服务端证书，并由应用账号系统完成登录。

正式 APK 在执行 `pnpm build:android` 前将 `COMPANION_ANDROID_RELEASE_ORIGIN` 设置为同一 HTTPS 源，随后使用 Release 构建及已确认的正式签名。该配置会将 `/mobile/` 作为启动页面，禁止明文通信。

启用 Android 推送时，在 Firebase 中注册 Android 应用 `com.ailove.companion`，把该应用的 `google-services.json` 放在 `apps/mobile/android/app/` 后重新打包。后端配置同一项目的 `FCM_PROJECT_ID`，凭据通过 Application Default Credentials 或私有环境变量 `FCM_SERVICE_ACCOUNT_JSON` 提供。使用带 Google Play 服务的 Android 设备，在应用内授权并发送测试通知。

### Android APK 版本管理

账号服务迁移至 `0029_app_releases` 后，可检查已发布 Android 版本。连接同源账号服务的 Android 容器支持自动检查、设置页手动检查、历史记录、强制更新、下载进度和安装前校验。未包含 `AppUpdate` 原生插件的旧 APK 需要先通过原有签名发布方式进行一次覆盖安装。APK 更新不会注销账号或删除聊天记录；必须保持相同应用 ID、签名及 WebView 服务源。正式签名、发布工具使用与存储配置见 [HTTPS 容器部署说明](infrastructure/docker/BETA.md)。PWA 的更新提示独立于 APK。

## 对话决策模型对照

本地启用 ChatAnywhere 时，在 `apps/server/.env.local` 设置 `CHATANYWHERE_API_KEY` 和 `CHATANYWHERE_DECISION_MODEL`，然后在 `apps/server` 执行 `uv run alembic upgrade head` 和 `uv run python scripts/init_model_configs.py --activate-decision`。激活会创建一个新的默认决策版本，保留历史版本供回滚。正在运行的 API 和 Worker 要重新启动才能读取本地密钥。

要切换决策、回复和记忆的文本模型，在同一个文件设置 `CHATANYWHERE_API_KEY` 和 `CHATANYWHERE_MODEL=gpt-4o-mini`，再执行 `uv run python scripts/init_model_configs.py --activate-chatanywhere`。命令先发送一条合成 JSON 验证请求，成功后一次切换三个文本模型的默认版本，供 API 和 Worker 重启后使用。带图片的决策、回复和修复也会读取 `CHATANYWHERE_MODEL`，因此该模型需要支持图片输入、JSON 输出和流式回复。没有图片的请求仍使用数据库中的文本模型。可用 `MULTIMODAL_MODEL` 单独更换看图模型。保留的 `CHATANYWHERE_DECISION_MODEL` 可单独覆盖文本决策模型；图片决策不使用这个文本槽位。

在 `apps/server` 运行 `uv run python scripts/decision_model_ab.py --conversation-model smoke-expression`，可以离线检查成对回放和连续对话流程。场景使用合成对话，报告里的定性标准需要人工核对。

实测时传入 `--live --baseline` 和 `--candidate` 的实际模型 ID，并通过 `DECISION_EVAL_DEEPSEEK_API_KEY` 提供基线凭据。跨供应商测试还需指定 `--candidate-endpoint` 和 `DECISION_EVAL_CANDIDATE_API_KEY`。如需连续回放，用 `--conversation-model` 为两组指定同一个表达模型。
