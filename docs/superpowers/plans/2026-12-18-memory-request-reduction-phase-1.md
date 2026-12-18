# 第一阶段开发任务：降低记忆系统 AI 模型请求次数

> 优先级 P0，状态：**阶段一代码已完成（2026-12-18）**；30 轮真实对照与迁移实测待本地 Beta 数据库可用后收尾。适用于 `uat1.0` 分支的 AiPartner 服务端。

**目标** — 将逐条提取、逐轮摘要、独立评分和频繁关联改造为按需触发的批量记忆处理，在保持陪伴者长期记忆能力的前提下降低外部模型请求量。

**架构** — 复用 Memory Engine、Model Adapter 和现有 PostgreSQL 后台任务、ARQ Worker。将批量输入、记忆评分以及工作记忆摘要合并到一次结构化模型请求，业务服务继续负责校验、持久化和证据记录，记忆关联按实际新增内容触发。

**技术栈** — Python、FastAPI、SQLAlchemy 2.x、Pydantic v2、PostgreSQL、Alembic、Redis、ARQ、pytest。

**需求依据** — [项目开发规则](../../../规则.md)、[上一轮任务对话归档](../../交接/2026-12-18-任务对话归档.md)、[30 轮日常对话测试报告](../../../log/艺/艺-INTJ-本地30轮日常对话测试报告-20261218.md)。

## 1. 当前情况和优化目标

2026-12-18 本地 Beta 的 30 轮测试中，26 轮成功回复，外部文本模型共记录 138 次调用尝试。

| 调用阶段 | 成功 | 失败 | 合计 |
| --- | ---: | ---: | ---: |
| 对话决策 | 26 | 8 | 34 |
| 对话表达 | 26 | 0 | 26 |
| 记忆提取 | 29 | 4 | 33 |
| 记忆评估 | 10 | 0 | 10 |
| 记忆关联 | 9 | 0 | 9 |
| 记忆摘要 | 26 | 0 | 26 |
| 合计 | 126 | 12 | 138 |

记忆处理占 78 次调用尝试（56.5%）。另外有 30 次失败的本地向量模型调用，独立统计。历史测试中存在额度不足，138 次只能用于说明实际负担，正式验收必须重新建立同条件、无额度阻塞的基线。

本阶段验收目标如下。

- 同一 30 轮完整日常对话中，外部文本模型总请求次数下降至少 30%，争取达到 40%。
- 记忆模型请求次数下降至少 60%。统计真实请求尝试，包含失败、重写、重试和最终异步处理。
- 正常批次的提取、评分、摘要只发出 1 次模型请求，相关记忆确实存在时允许额外 1 次关联请求。
- 保持近期对话连续、重要长期事实可召回、用户更正有效、未完成事项可延续。

## 2. 本阶段范围

| 实施事项 | 优先级 | 交付结果 |
| --- | --- | --- |
| 批量提取与摘要 | P0 | 一次读取一段消息并统一提取与总结 |
| 合并记忆评估 | P0 | 在候选记忆输出中附带现有维度的评分 |
| 关联触发优化 | P0 | 候选关联过滤、批内去重、按批处理 |
| 后台调度与一致性 | P0 | 持久化进度、超时处理、重启恢复、幂等 |
| 调用统计与回归 | P0 | 自动化测试、30 轮真实对照报告 |

对话决策、表达和原生多模态回复继续使用现有机制。状态更新、主动交流的核心触发规则、长期记忆的候选与正式状态、记忆来源与版本机制沿用现有业务规则。主动交流优化限于合并同批记忆变更所产生的重复检查事件。

所有外部模型请求均经过 `ModelAdapter` 并使用已配置的 `ModelConfigKey.MEMORY`。开发和验收在本地 Beta 执行，线上 UAT 运行配置由后续发布任务处理。

## 3. 目标流程

```mermaid
flowchart TD
    A[用户消息正常入库] --> B[现有对话决策与表达]
    B --> C[即时回复]
    A --> D[标记会话存在待处理内容]
    C --> D
    D --> E{达到批次条件}
    E -->|等待| D
    E -->|满足| F[读取未处理消息与相关记忆]
    F --> G[一次记忆模型结构化请求]
    G --> H[提取候选、评分、摘要、未完成事项]
    H --> I[事务校验与写入]
    I --> J{存在关联候选}
    J -->|有| K[一次批量关联请求]
    J -->|无| L[完成处理]
    K --> L
```

### 3.1 批次触发规则

以下初始值属于本阶段默认实施参数，后续可根据测试数据调整。

| 条件 | 行为 |
| --- | --- |
| 累计 3 条未处理用户消息 | 形成批次 |
| 累计 8 条可见未摘要消息（含陪伴者气泡） | 形成批次，优先覆盖即将离开近期上下文的内容 |
| 最新未处理消息空闲 90 秒 | 处理剩余不足一个批次的内容 |
| 首条未处理消息等待达到 180 秒 | 处理当前剩余内容，避免持续聊天造成无限延迟 |
| 用户明确要求记住信息、明确更正已有事实、取消或修改临近日程 | 尽快触发包含该消息及相关上下文的后台批次 |
| 只有语气词、寒暄、表情或纯图片，且没有其他待处理事实 | 不单独发起提取请求，必要时随摘要批次处理 |
| 会话切换或正常归档 | 处理已形成的待处理记忆，遵守现有工作记忆的归档规则 |

普通批次最多读取 12 条新的可见消息，按 `sequence_number` 排序。超出时连续分批覆盖剩余内容。长文本使用现有适配器输入预算，超预算的单条文本允许按语义片段处理，同一来源仍保留原消息标识。近期历史原文继续供对话决策与表达使用，后台维护不能阻塞用户回复。

明确记忆请求使用保守的确定性触发规则，例如“记住”“以后记得”“刚才说错了”“改成”，这些词只用于加快处理。普通批次继续覆盖其他隐含偏好、习惯与事件，不能因为关键词未命中而永久遗漏信息。

### 3.2 合并模型输入与输出

请求输入包含有序消息（消息 ID、序号、角色、内容和必要的时间锚点）、已有工作记忆摘要、未完成事项、与新内容相关的现有记忆及其合法标识。纯图片使用已存在的图片消息标记，陪伴者从图片得出的观察不作为用户明示事实。

一次结构化响应包含以下字段。

```json
{
  "memories": [
    {
      "action": "create",
      "target_memory_id": null,
      "memory_type": "semantic",
      "category": "preference",
      "subject": "咖啡",
      "explicit": true,
      "content": "用户喜欢冰美式",
      "summary": "喜欢冰美式",
      "reason": "用户直接表达",
      "source_message_ids": ["<本批合法用户消息UUID>"],
      "assessment": {
        "importance": 0.7,
        "stability": 0.6,
        "repetition": 0.3,
        "relatedness": 0.5,
        "freshness": 1.0,
        "confidence": 0.9,
        "relevance": 0.8,
        "reason": "明确表达的偏好"
      }
    }
  ],
  "summary": "正在聊周末逛书店的计划。",
  "open_threads": []
}
```

沿用 `ExtractedMemory` 的类别、操作和校验，沿用 `MemoryScore` 的评分范围和 `importance_points()` 映射，沿用 `SummaryOutput` 的摘要、未完成事项字段；批量 schema 适配来源 ID 和尚未生成的数据库记忆 ID。`memories` 允许为空，候选记忆数量上限结合批次大小制定，并验证高密度事实不会因截断而被标为已处理。摘要在仅需提取或工作记忆已经归档时可为空。

每条新增、补充、更正候选必须关联本批真实且属于该用户的原始用户消息。多个来源均应写入 `MemorySource`，新旧信息冲突时按消息时间顺序确认最后明确更正。未知来源、未知目标、越界评分或助手推测均须经过现有校验及失败处理。新增记忆仍按现有规则作为候选写入，评分不能自行改变记忆状态。

### 3.3 记忆关联

先从已存在的记忆及本批实际新增或更新的记忆中筛选关联候选，复用现有记忆检索、排序和语义相关性逻辑。以消息证据、明确共同主体、相关主题及更正关系作为依据。当前本地向量模型不可用时，仍应使用文本、主体和原有结构化关系筛选。

- 没有实际写入的批次、无可关联候选或纯摘要批次，关联模型请求次数为 0。
- 同一批次只安排 1 个关联任务，复用已有关系类型、来源与目标约束、重复关系检查。
- 关联任务独立重试。关联失败后，已成功保存的提取与摘要无需重新调用模型。
- 同一批次的相关记忆变化只通过确定性事件键安排一次主动检查，保留后续独立关联成功后确有新的业务变化时的事件处理。

## 4. 数据一致性与兼容要求

新增会话级维护进度，优先独立表 `memory_maintenance_progress`，字段至少包括会话与陪伴者标识、最后成功处理的用户消息序号、最后成功总结的可见消息序号、待处理起止时间、正在处理的批次标识和下一次可执行时间。采用现有会话范围约束和原始消息序号作为数据依据。迁移需要同步检查新增任务类型、模型用途枚举及数据库 CHECK 约束。

后台任务建议使用 `BackgroundTaskType.MEMORY_MAINTENANCE` 和 `ModelUsageTask.MEMORY_MAINTENANCE`，关联任务保留现有用途或按批次另行记录任务类型。模型日志按一次真实请求记录一次。请求范围固化于任务 payload，包含会话、起止序号和相应快照标识，而不是将聊天正文复制到后台任务表。

以下情况必须通过测试验证。

1. 同一会话存在多个同时到达的消息、多个 Worker 时，只允许一个批次认领同一段记录。沿用 PostgreSQL 行锁、TaskExecutor 幂等键与现有任务基础设施。认领及提交使用短事务，外部模型调用期间不持有对话入库或待处理进度登记所需的行锁。最终提交时重新校验批次标识、会话和消息来源仍有效。
2. 批次执行中收到新消息时，成功推进的序号仅到本次快照结束位置，之后的消息仍待处理。摘要更新保留期间发生的最新话题状态和用户拒绝话题记录。
3. 有效的空提取结果也记录成功处理进度。模型超时、取消、格式错误、数据库事务失败时，旧记忆和进度保持可重试状态，重复执行不重复创造记忆、版本、来源或评分。
4. 模型请求失败使用现有有限重试策略。明确额度或权限错误停止该批次的即时反复请求，保留待处理数据及可恢复状态，间隔退避后或配置恢复时继续。避免同一失败范围不断生成新任务。
5. 客户端重复发送及失败回复重试时，只处理原始消息一次。即便对话模型失败，已正常入库的用户消息仍能在后续被记忆处理。
6. 删除聊天、重置会话、注销账号时，清理或取消对应批次，防止处理已经删除的消息；遵守现有归档、账号数据擦除和跨用户隔离约束。检查 `erase_companion_account` 的迁移定义及新增表外键行为。
7. 通过服务端配置 `memory_maintenance_batch_enabled` 控制模式，默认关闭。启用前处理或明确交接已有旧任务，进度以切换点初始化，历史空提取结果不被全量重跑。旧任务处理器在迁移期继续有效，关闭新模式时先安全处理或交接待处理范围，再恢复旧调度。

## 5. 开发任务拆分

### Task 1 — 构建批量调度和持久化进度

**文件范围**

- 新增 `apps/server/app/modules/memory/services/maintenance_schedule.py`、`apps/server/app/modules/memory/repositories/maintenance_repository.py`。
- 修改 `apps/server/app/modules/memory/repositories/models.py`、`apps/server/app/modules/infrastructure/domain/enums.py`、`apps/server/app/modules/infrastructure/repositories/models.py`、`apps/server/app/modules/infrastructure/worker.py`、`apps/server/app/config/settings.py`。
- 新增 Alembic 迁移 `0031_memory_maintenance`（若执行时已有新迁移，以当时 head 为准）。
- 新增 `apps/server/tests/test_memory_maintenance_schedule.py`。

**服务接口**

- `MemoryMaintenanceSchedule.mark_pending(session, *, user_id, companion_id, conversation_id, message_id) -> None`，同一原始消息重复登记安全。
- `MemoryMaintenanceSchedule.schedule_due(*, now=None, limit=50) -> int`，挑选到期会话并创建去重任务。

- [x] 增加调度测试，分别验证 2 条用户消息仍等待、第 3 条触发、8 条可见消息触发、90 秒空闲触发、180 秒最长等待触发、明确记忆请求立即满足条件。
- [x] 实现进度模型、迁移、任务类型、安全配置和批次认领；Worker 复用现有 15 秒后台派发机制并添加周期扫描，达到阈值后应在后续调度周期及时入队。
- [x] 将正常 API 入库和账户聊天的消息登记纳入原有入库事务；回复完成和主动回复后的摘要需求由同一服务登记。重复登记不形成重复批次。
- [ ] 验证新旧配置切换、并发认领、重复消息、Worker 重启及删除数据后的恢复行为。使用延迟返回的模型替身测试慢速模型请求期间仍可正常登记新用户消息。

### Task 2 — 合并提取、评估和摘要模型调用

**文件范围**

- 新增 `apps/server/app/modules/memory/domain/maintenance.py`、`apps/server/app/modules/memory/services/maintenance.py`。
- 复用或调整 `apps/server/app/modules/memory/domain/extraction.py`、`evaluation.py`、`summary.py` 及对应服务。
- 复用 `memory_service.py` 的来源、候选、版本、评分写入和 `context_service.py` 的工作记忆更新接口。
- 新增 `apps/server/tests/test_memory_maintenance.py`。

**服务接口**

- `MemoryMaintenanceService.process(session, *, user_id, companion_id, conversation_id, batch_id, task_id) -> dict[str, object]`，处理已认领的不可变批次范围。
- `MaintenanceOutput` 结构化模型结果，包含候选记忆及来源和评分、工作记忆摘要、未完成事项。

- [x] 增加 fake adapter 测试，3 条消息需要更新记忆、评分与摘要时断言外部模型调用数恰好为 1，并断言相应记录及其来源完整。（集成测在 PostgreSQL 可用时执行）
- [x] 实现合并提示词及 Pydantic 校验，保证实际用户事实、助手发言、图片观察和时间信息区分正确。
- [x] 复用现有提取落库、评分校验、临时事项放置及摘要合并逻辑，保持每条证据的来源和更正版本可追踪。
- [ ] 实现同一事务校验和更新批次进度。测试空结果、同批纠正、跨批纠正、多来源、多个候选、纯图、未知 ID、模型输出无效及数据库回滚。
- [ ] 验证批次执行中有新消息和最新话题变化时，下一批仍能处理新增内容，且旧摘要没有覆盖新话题状态。

### Task 3 — 按需关联及正式接入用户对话

**文件范围**

- 修改 `apps/server/app/modules/memory/services/relation.py`、`apps/server/app/modules/dialogue/services/turn_service.py`、`apps/server/app/modules/conversation/services/account_chat.py`、`apps/server/app/modules/conversation/services/conversation_service.py`、`apps/server/app/modules/infrastructure/worker.py`。
- 检查 `apps/server/app/modules/dialogue/services/proactive_schedule.py` 的事件去重接入，以及账号擦除 SQL 对新增表的处理。
- 扩展 `apps/server/tests/test_memory_relation.py`、`apps/server/tests/test_dialogue_turn.py`、`apps/server/tests/test_memory_maintenance.py` 及账户聊天相关测试。

- [x] 实现批级关联候选筛选和独立关联任务，在无候选测试中断言 0 次关联请求，有候选且多条记忆测试中断言 1 次关联请求。（批级 `memory-relation-batch` 任务）
- [x] 将 Worker handler 接入新调度，启用批量配置后关闭同一消息的 `MEMORY_EXTRACT`、`MEMORY_SUMMARIZE` 和独立 `MEMORY_EVALUATE` 新任务创建；旧任务仍可按兼容方案完成。
- [x] 合并批次记忆变化触发的重复主动检查事件。保留现有主动交流限制与计划到期行为。
- [ ] 实测普通用户消息、用户连续发送、静默回合、主动回复、失败重试及纯图/图文消息入口，确保即时回复路径的模型调用和状态处理遵循原有逻辑。
- [ ] 验证关联失败只重试关联任务，数据清理及模式切换不产生遗漏或重复记忆。

### Task 4 — 补足模型调用统计与回归验证

**文件范围**

- `apps/server/app/modules/infrastructure/services/model_call_log_service.py` 及现有模型用量展示涉及新枚举的调用方。
- `apps/server/tests/test_model_adapter.py`、`apps/server/tests/test_memory_retrieval.py`、`apps/server/tests/test_memory_integration.py`、`apps/server/tests/test_memory_consistency_dialogue.py`、`apps/server/tests/test_proactive_check.py`。
- 本地 Beta 对照测试报告保存到 `log/艺/`，包含每阶段实际请求数和原始对话结果。

- [x] 新增 `memory_maintenance` 用途统计及每批日志，至少包括批次 ID、会话 ID、消息数量、触发原因、调用耗时、结果计数。使用现有模型日志记录 Token、状态、重试次数和失败原因。（`ModelCallScope.context_versions` + `usage_task=memory_maintenance`）
- [ ] 在 `apps/server` 执行针对性回归命令。

  ```powershell
  uv run pytest tests/test_memory_maintenance_schedule.py tests/test_memory_maintenance.py tests/test_memory_extraction.py tests/test_memory_evaluation.py tests/test_memory_summary.py tests/test_memory_relation.py tests/test_dialogue_turn.py -q
  ```

- [ ] 执行 `uv run pytest -q` 完整测试，记录失败和跳过原因。验证 Alembic 升级、现有数据库历史数据读取、兼容模式和 Batch 模式。
- [ ] 修复或确认本地向量缓存目录权限问题后再执行长期记忆召回实测；优先查找已有修复，如仍存在仅处理验证所必需的缓存路径问题。
- [ ] 在同一 Beta 环境用相同人格、模型配置、脚本、初始记忆和独立等价测试账号，分别执行逐条处理和批量处理的 30 轮对照测试。等待全部相应后台任务完成再统计；有限重试和关联请求都计入调用总数。
- [ ] 交付测试报告，报告请求总量、各用途、成功率、端到端平均及 P95 耗时、记忆结果与失败原因、Token 使用和验证状态。

## 6. 最终验收标准

| 验收场景 | 通过条件 |
| --- | --- |
| 30 轮完整普通聊天 | 全部正常回复；合并后整体外部文本模型请求减少至少 30% |
| 记忆系统请求 | 记忆用途请求减少至少 60%，每批核心请求 1 次 |
| 日常互动 | 近期话题、笑点及上下文连续，未因分批而产生明显重复提问 |
| 长期记忆 | 主动分享的真实偏好、人物及事件，在批次处理结束后准确召回 |
| 明确记忆与纠正 | 原文可追溯，纠正后只召回正确的当前事实，历史版本保留 |
| 未完成事项与日程 | 继续、取消或更改事项正确生效，临近日程不因延迟而漏触发 |
| 用户连续发送 | 每条合法用户来源覆盖一次，模型失败的用户消息可在恢复后处理 |
| 图片交互 | 多模态回复沿用现有行为；记忆中没有从图片或助手推测伪造用户事实 |
| 进程重启及并发 | 无重复候选、评分、来源或漏处理的消息范围 |
| 额度不足、超时和关联失败 | 请求次数受控、日志明确、恢复后可继续，已保存记忆有效 |
| 隔离与删除 | 不读写其他账号的消息，清除会话及账号后批次不能恢复被删数据 |
| 现有功能回归 | 全量测试无新增失败，必要的长期向量召回已经实测 |

如果额度不足或环境故障导致部分测试场景无法完成，报告中将其列为未验收项，并在恢复后继续验证，不能把失败轮计为成功对话或作为降请求率的依据。

## 7. 交付清单与实施顺序

预计依次完成 Task 1（调度）、Task 2（核心合并）、Task 3（关联与接入）、Task 4（验证）。先实现批量模式并在本地 Beta 开启验证，再评估是否适合成为后续线上默认模式。

- [x] 服务端实现及数据库迁移。（`0031_memory_maintenance`）
- [x] 可配置、可恢复的批量记忆调度。
- [x] 兼容旧任务和现有历史记忆数据。（默认关闭批量模式）
- [ ] 完整自动化测试和 30 轮真实对照测试报告。
- [ ] 本地 Beta 验收结果、当前已启用的配置和后续发布说明。

本文件是第一阶段开发任务及验收依据，后续具体的对话决策与表达合并由第二阶段单独设计。
