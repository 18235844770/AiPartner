# Android APK 版本更新实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在现有 Android APK、移动 Web 和账号后端上提供安全、可回滚发布配置的版本更新能力。

**Architecture:** 保留 Capacitor 8.6.3、Vue 3、FastAPI 和 PostgreSQL；新增独立 updates 模块，版本发布通过离线运维工具管理。APK 使用原生下载与系统安装器，PWA 使用独立 service worker 更新机制。

**Tech Stack:** Capacitor / Java / Vue / TypeScript / FastAPI / SQLAlchemy / Alembic / Docker / Caddy。

**Spec:** 用户在「新增版本更新功能」会话提供的 P0/P1/P2 要求及当前分支架构审计。

## Global Constraints

- 分支 `version-manage`；保留现有项目改动与应用包名 `com.ailove.companion`。
- versionCode 为正整数，Android 版本比较不依赖 versionName 字符串。
- 不生成、替换或读取生产签名密钥，不发布实际 APK，不改变登录态或聊天数据。
- APK 文件不可被客户端任意指定路径；服务端只提供已发布版本对应文件。
- 更新服务独立于通知服务，设备上报复用 `user_devices`，不改变推送订阅。
- 不自动开放 Caddy 内测认证；生产下载访问方式须明确授权。

## Review Focus

- 当前版本高于最新发布：不得降级。
- 文件丢失或校验失败：不可进入安装器；强制更新保留重试入口。
- APK 签名、包名或版本不匹配：拒绝安装，不卸载旧应用。
- 网络断开、未发布版本、用户拒绝安装权限：明确可恢复状态。
- PWA 与 Android 更新相互隔离；更新检查失败不清除账号数据。

## P0 — 服务端发布与检查

### Task 1: 发布模型与版本政策

**Files:** `apps/server/app/modules/updates/{models,schemas,repository,service}.py`, `apps/server/alembic/versions/0029_app_releases.py`, `apps/server/alembic/env.py`, `apps/server/tests/test_updates.py`.

- [ ] 新增失败测试：未发布返回无更新；current=1/latest=2/minimum=1 为可选；minimum=2 为强制；current>=latest 不更新；无效最低版本、重复 versionCode、非法 SHA-256 拒绝。
- [ ] 运行 `uv run pytest tests/test_updates.py -q`，确认失败原因是模块缺失。
- [ ] 实现 app_releases 模型：platform、channel、version_code、version_name、minimum_version_code、release_notes、apk_filename、apk_size、sha256、published_at；唯一约束 platform/channel/version_code；正值、最低版本不高于发布版本的检查约束。仅查询已发布记录。
- [ ] 实现 `evaluate_update(current_version_code: int, release: AppRelease | None) -> UpdateCheckResponse`，状态 `none|optional|required`。
- [ ] 验证 pytest、Alembic 单一 head、离线升级 SQL；真实 PostgreSQL 集成验证数据库约束。

### Task 2: API、文件与发布运维

**Files:** `apps/server/app/modules/updates/router.py`, `apps/server/app/main.py`, `apps/server/app/config/settings.py`, `apps/server/.env.example`, `apps/server/scripts/publish_android_release.py`, `infrastructure/docker/compose.beta.yml`, `infrastructure/docker/BETA.md`.

- [ ] 测试 `/api/updates/android/check?version_code=1` 返回最新版本、更新状态、更新日志、下载地址、大小、哈希；没有发布返回 none；下载未发布或文件缺失返回错误；路径遍历不可访问。
- [ ] 注册 account-mode 独立 router；检查请求禁用缓存；下载仅通过版本记录映射固定 APK 文件名。
- [ ] 使用 `APK_STORAGE_DIR` 明确存储位置，容器持久化；提供本地发布工具检查文件、SHA-256、包名、版本和签名身份，未确认生产签名时拒绝实际发布。
- [ ] 验证更新 API、配置、离线路径和失败行为；不操作真实生产存储或凭证。

## P1 — Android 更新体验

### Task 3: 原生更新能力

**Files:** `apps/mobile/android/app/src/main/java/com/ailove/companion/AppUpdatePlugin.java`, `MainActivity.java`, `AndroidManifest.xml`, `res/xml/file_paths.xml`; Android tests.

- [ ] 测试版本来自 PackageManager，下载进度、长度上限、SHA-256 不符、包名不符、签名不符、版本不符、权限拒绝与取消安装。
- [ ] 注册专用 Capacitor 插件，暴露 `getVersion`、`download`、`install` 及进度事件；限定 HTTPS 受信任发布源、应用私有缓存、校验文件后使用 FileProvider 授权系统安装器；不卸载、不清除应用数据。
- [ ] 验证 Android 项目编译、模拟器或真机安装交互；真实同签名升级验收待现有签名流程确认。

### Task 4: 更新 UI

**Files:** `apps/mobile/src/services/updates.ts`, `apps/mobile/src/components/updates/UpdateDialog.vue`, `apps/mobile/src/App.vue`, mobile tests.

- [ ] 测试 native 启动检测、普通更新可稍后、强制更新无法绕过、网络失败可重试、进度和校验错误显示。
- [ ] 统一调用 check API 和原生插件，展示 release_notes 和版本；强制阻断正常应用入口但保留重试；检测异常不伪造强制状态。
- [ ] `pnpm typecheck`、`pnpm build`、`pnpm build:android` 和现有测试。

## P2 — 更新入口、历史、统计与 PWA

### Task 5: 设备版本、历史、手动检查

**Files:** `apps/server/app/modules/notifications/{schemas,service,repository}.py`, `apps/server/app/modules/updates/{router,service}.py`, `apps/mobile/src/pages/settings/SettingsPage.vue`, `apps/mobile/src/services/{updates,notifications}.ts`.

- [ ] 测试无通知权限设备仍能上报版本，旧设备兼容，账号隔离，历史仅含已发布版本，运维统计按版本聚合且不暴露个人信息。
- [ ] 复用设备注册公开接口和 app_version；必要时单独 Alembic 迁移添加 versionCode；版本统计通过设备模块公开只读接口，不依赖通知投递。
- [ ] 设置页新增手动检查和发布历史；版本统计由受控运维命令输出，未经授权不公开管理端点。
- [ ] 运行后端相关测试、前端类型检查和构建。

### Task 6: PWA 更新与整体验证

**Files:** `apps/mobile/public/sw.js`, `apps/mobile/src/main.ts`, `apps/mobile/src/services/pwaUpdate.ts`, `apps/mobile/tests/service-worker.test.mjs`, `README.md`.

- [ ] 测试 waiting worker 提示、用户确认后激活与一次刷新、首次安装不提示、Android 不注册 SW、保留已有通知和离线回退。
- [ ] 增加独立 service worker 更新提示，不调用 APK 接口；保留现有账号和聊天数据。
- [ ] 运行全量相关测试、Python 静态检查、移动 Web/Android 构建、数据库迁移检查、git diff --check，并汇总未通过或未执行项目。

## 发布前须确认

1. 现有已安装 APK 的签名证书指纹及正式签名流程；无需把密钥交给代码或聊天。
2. APK 存储路径及部署权限。
3. Caddy 全站 Basic Auth 下，原生下载如何获得合法访问：保持认证并使用授权下载凭证，或只对发布检查与 APK 下载提供匿名只读路径。默认不放宽现有认证。
