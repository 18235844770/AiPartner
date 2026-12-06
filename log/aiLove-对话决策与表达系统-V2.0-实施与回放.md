# aiLove 对话决策与表达系统 V2.0 实施与回放

实施基线为 `abc843b`，开发分支为 `codex/dialogue-v2`。历史回放使用 2026-12-06 导出的 20 个回合。报告只记录汇总数据，原始对话和语音导出留在工作区。

## 源码审计与实施记录

- **阶段 0 · 源码审计。** 核对了 `context_builder.py` 的决策与表达 Prompt，`turn_service.py` 的模型调用和业务门控，`DialogueDecision` 与 `WorkingMemory` 的持久化，现有候选评分、历史发送查询和三个 TTS 厂商的请求格式。确认表达上下文携带未经仲裁的动机，主动候选没有统一数量上限，语音情绪取自长期状态。在数据库尚未启动时测得基线 314 通过、80 跳过。
- **阶段 1 · 决策与表达。** 现有决策调用输出 `resolved_intent`。模型在同一次调用内取舍动机并自检语义。程序校验动机处置互斥、行为兼容和业务门控后的意图一致性。表达使用生效意图，原始认知、暂缓和舍弃动机保存在决策审计中。最近已送达回合中的显性人格标签供决策判断重复。阶段定向测试 12 通过、14 因当时数据库不可用跳过。
- **阶段 2 · 话题与主动发送。** 会话工作记忆保留活跃、搁置、关闭、拒绝、归档状态。换题后旧话题降权，用户重提时可恢复。开放线索使用语义键及本地文本相似度去重，摘要可用同一语义键关闭被改述的线索。未回复状态由已送达的主动消息与用户互动时间推导。一次补充联系需等待至少 45 分钟，后续暂停至用户互动或达到 8 小时时段间隔，同时仍受既有时间、频率和静默门控。候选在进模型前过滤、排序、去重，最多注入 12 个。阶段定向测试 26 通过。
- **阶段 3 · 语音与上下文。** 从同一次决策取得有界的话语语气，随已交付消息传给 TTS。Fish 使用英文语气提示，豆包使用简短中文指令，百炼使用现有情绪枚举并对未映射语气回退。旧消息沿用历史兼容映射。语音日志记录背景情绪、话语语气、发送给厂商的指令、语速及支持的音高参数。决策去掉重复的证据副本和整批开放线索，表达筛选已选证据并保留有效称谓及相关的已引用证据。阶段定向测试 49 通过。
- **调用预算。** 正常路径仍为一次交流决策和一次表达生成。现有的异常修复路径保留，主动发送被提前拦截时无需调用决策或表达。七种主行为继续有效。

## 优化前后验证

- **历史数据。** 15 次普通决策平均输入 12,338.5 Token，5 次主动决策平均输入 31,646.4 Token。决策和表达合计 45 次调用，输入 450,755 Token。主动候选数量为 198、200、201、204、207。历史语音主情绪为 `comfort` 的比例是 20/20。
- **按时间顺序回放。** 20/20 个历史决策对象可由新结构读取。按导出中的用户互动重放主动发送门控，4 次检查通过这道门，1 次因等待回复而拦截。通过仅表示未回复状态允许进入后续决策。
- **候选压力测试。** 以历史最大候选量为量级构造合成线索。未限规模的候选生成得到 210 项，V2 筛选得到 12 项。候选 JSON 由 62,813 字节降至 2,691 字节，降幅 95.7%。该结果衡量候选字段的序列化体积，完整 Prompt 的线上 Token 降幅仍待实测。
- **语音与表达。** 自动化覆盖长期 `comfort` 状态下的中性与好奇话语、三个厂商的映射和降级、已选证据筛选及禁止把暂缓动机发给表达层。使用真实厂商音频的盲听和真实模型的逐句语义评分仍待验证。
- **原有模型对照脚本。** 在基线和 V2 分别运行已有的离线模拟传输。两边均通过 8/9 项行为检查，均为 0 项接口或结构错误。真实模型 A–F 对照未运行，现有对照脚本的专用 `DECISION_EVAL_DEEPSEEK_API_KEY` 未配置。

回放命令从 `apps/server` 运行。

```powershell
python scripts/dialogue_v2_replay.py <历史对话导出 JSON 的路径>
```

## 回归与数据库迁移

- 服务端全量回归覆盖隔离 PostgreSQL 和 Redis，含账户、推送及通知集成。最终 400 项通过、3 项因本地 BGE-M3 快照不完整跳过。
- 语音 Worker 回归 10 项通过。
- 在独立 PostgreSQL 上验证 `0029_app_releases → 0030_working_topic_states → 0029_app_releases → 0030_working_topic_states`。对 144 行测试工作记忆校验旧字段整体哈希与旧行新增字段空数组默认值。
- 迁移只增加 `working_memories.topic_states`。发布时先升级数据库。回退程序时可保留新增列；执行降级迁移会删除该列及已累计的话题状态。

## 修改文件

以下路径相对仓库根目录。

- 决策协议、上下文与门控。 `apps/server/app/modules/dialogue/domain/context_builder.py`、`decision.py`、`proactive.py`、`suggestion.py`、`apps/server/app/modules/dialogue/services/dialogue_service.py`、`proactive_topic_reconcile.py`、`proactive_topic_selection.py`、`turn_service.py`。
- 工作记忆与迁移。 `apps/server/app/modules/memory/api/context_schemas.py`、`apps/server/app/modules/memory/domain/summary.py`、`topic_lifecycle.py`、`apps/server/app/modules/memory/repositories/models.py`、`apps/server/app/modules/memory/services/context_service.py`、`summary.py`、`apps/server/alembic/versions/0030_working_topic_states.py`。
- 语音与消息元数据。 `apps/server/app/modules/audio/domain/expression.py`、`preset_voices.py`、`apps/server/app/modules/audio/services/audio_expression_service.py`、`audio_manager.py`、`apps/server/app/modules/conversation/api/schemas.py`。
- 验收。 `apps/server/tests/test_dialogue_v2.py`、`apps/server/scripts/dialogue_v2_replay.py`。

## 遗留验收

20 轮历史回放足以复现本次主动重复问题。300–500 轮的多角色真实模型复测、表达语义一致率、旧话题污染率、完整 Prompt 的 Token 降幅和真实语音盲听仍未取得验收数据。隔离环境的 BGE-M3 缓存缺少可用的分词器文件，补取超时。正式数据库与线上配置未执行迁移或切换。
