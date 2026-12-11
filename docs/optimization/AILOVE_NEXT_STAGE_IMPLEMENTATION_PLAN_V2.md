# AiLove 下一阶段实施方案 V2

2026-12-11 · 代码基线 `ac1486e` · 本轮仅定稿技术方案

**目标**　先统一用户边界与话题状态的执行路径，再增强自主分享、人格判断、会话连续性与表达质量。

**依据**　[原架构审计报告](./AILOVE_NEXT_STAGE_ARCHITECTURE_AUDIT.md)及 AiPartner 服务端源码。本文件替代原报告的实施顺序与技术建议，原报告保留为审计记录。文中“现状”引用现有函数，标注“新增”的合同和函数均为实施目标。

**范围**　只规划七项技术改造。190 轮剧本调整、自动化测试设计、人工盲评、质量评分、测试数据统计和测试验收标准均留给独立测试方案。本轮不改代码、配置、剧本及运行数据。

## 架构原则与公共契约

1. **决策权与表达权分离。** 决策层选择是否表达、表达什么和为什么表达。表达层在已核准的行为、焦点、动机、立场和证据范围内决定措辞。Python 管硬性边界、可引用事实、状态迁移和实际发送。表达可以删掉赘述，无权加问句、换话题、改变立场或另造动机。Python 如需纠偏，应先重新核准意图及引用，再进入表达。
2. **自主性服从用户边界。** 明确的本轮静默、主动联系限制、结束交流和话题拒绝各有独立作用域。普通开口、私人记忆、主动调度、人格偏好、作息及模型推荐均无权解除。用户可以在保持主动联系限制的同时提出需要当场回答的问题。
3. **记忆是交流素材。** 召回与使用分开。候选可以不选，选中焦点才带入相关合格证据。用户原话、长期事实、人物设定、陪伴者观点和推断保持来源区别。缺少事实依据时可以表达偏好或明确的假设。主观语气不能把推断变成事实，也不能把虚构体验变成经历。

复用七种行为、现有决策与表达调用、证据引用、消息事件和历史重放。常规发送仍为一次结构化决策及一次表达，沿用现有修复机制，无新增模型阶段、向量查询或数据库列。新增可选字段均保留旧记录缺省语义。功能回退按变更包进行，保留已生效的用户边界与已发送消息。

```text
用户消息持久化 → Python 识别并落实明确边界 → 合法上下文与可选素材
                                               ↓
定时 / 直接主动 → 同一套主动资格校验 ────────→ 结构化决策
                                               ↓
                        Python 校验动作、话题、意图与证据 → 不发就正常完成
                                               ↓
                            生成一次表达预算 → 表达与输出检查
                                               ↓
                 落库事务内复核边界 → 消息与送达状态 → 幂等回写
```

下文源码路径均相对 `apps/server/app/modules/`。同一协作者应顺序修改共享的 `turn_service.py` 和 `context_builder.py`。用户输入事实和明确边界以接收为准，自发话题和陪伴者表达以消息实际落库为准。

## P0-A · Quiet 与用户边界

**当前实现。** `dialogue/domain/quiet_policy.py` 的 `apply_quiet_gate` 对非 Quiet 建议直接放行。用户回合在 `_choose` 后才进闸门，托管回合的模型失败可提前退出。主动联系限制主要由 `outreach_hold.classify_outreach_hold` 和 `turn_state._interaction` 在后段写入，普通开口可能清除。定时入口检查频率、依恋间隔和预算，直接主动入口仅覆盖部分规则。

**问题。** “先别回”可能拦不住发送型决定。模型失败、重试或并发主动发送时，新的边界可能还没生效。结束这一轮、本轮不用回复和以后别主动联系容易被混成同一种状态。

**目标。** 本轮静默返回正常 `quiet`，零表达、零气泡。结束交流允许一句收束或安静，禁止转题和索取回应。短时、当天或停止主动联系单独持久化。明确恢复或到期才解除对应限制。已保存的消息不撤回，后续未落库气泡受最新边界约束。

**文件与函数。** `dialogue/domain/quiet_policy.py` 的 `apply_quiet_gate`、`align_user_closing`、`_force_respond`，`dialogue/domain/outreach_hold.py` 的 `classify_outreach_hold`、`end_of_local_day`、`outreach_block`，`dialogue/domain/turn_state.py` 的 `_interaction`，`dialogue/services/turn_service.py` 的两个迭代器、`_deliver_reply`、`_save`、`_align_resolved_intent`，`dialogue/services/proactive.py` 的 `_check`，`dialogue/services/dialogue_service.py` 的 `record_sent_message`，`conversation/services/account_chat.py` 的 `send`，`state/services/state_service.py` 的状态写入，以及 `notifications/delivery.py` 的 `deliver_next`。

**改造步骤。**
- [ ] 在 `quiet_policy.py` 新增 `classify_user_boundary(text, *, now, timezone) -> UserBoundary`，输出本轮回复限制、关闭本轮、联系限制变更及原因。区分直接命令、引用、假设、否定和“别问但请回答”。“这条不用回”只影响本轮。“先别联系我”才设置联系限制。“今天”使用用户时区。无期限限制仅由明确恢复命令解除。
- [ ] 新增 `dialogue/services/user_boundaries.py` 的 `apply_received_boundary(...)`。账户 `send` 与直接路径 `iter_user_turn` 在接收事务内调用它，将输入落库和明确边界写入一起提交，避免托管排队期间主动插话。涉及明确边界时先锁陪伴者状态，再追加消息和更新状态。用现有 StateService 记录用户消息来源、消息 ID 和接收时间，拒绝重复或过时操作。托管回合执行只消费已保存的边界结果，普通状态演化保持这些字段。短路 Quiet 沿用正常完成、后台维护和重放语义，跳过表达。
- [ ] 让闸门对任意模型动作生效。用户明确结束时清除换题、候选和额外问句。若软性 Quiet 被改为必须回答，构建最小 Respond 意图及对应引用，避免落入含旧焦点的兼容路径。`validation_result` 只记原始与最终动作、发送位、边界及改写原因，保留历史重放使用的最终建议，不复制用户原文。
- [ ] 在 `dialogue/services/proactive_eligibility.py` 新增共享资格检查，应用于定时和直接主动入口。无会话 ID 时也要按同一所有权范围解析目标会话，无法安全确定上下文时静默结束。保留现有频控与预算口径。主动首泡终检排除自身待发送决策，用同一陪伴者状态行串行检查其他主动发送。后续气泡只复核当前联系边界，避免把同一回合的首泡计作外部打断。
- [ ] 将最新边界复核放进消息持久化事务，统一先锁陪伴者状态，再进入决策及消息写入。模型等待、分泡间隔和 SSE 均在锁外。拒发时未发任何气泡走现有抑制结算，已有气泡则保留并结束剩余发送。通知入队只随实际保存的首泡发生。`deliver_next` 发起陪伴者推送前复核主动联系限制，仍在等待的推送走现有抑制路径。已经提交给外部推送服务的请求无法撤回。

**依赖。** 首个变更包，向 P0-B 和 P1-B 提供确定的边界结果和事务顺序。账户入口与 `dialogue/api/turn_router.py` 下的用户和主动入口复用领域规则，路由保持现有请求与事件合同。

**副作用与回滚。** 识别过宽会误静默。将模糊请求保留为软提示，状态版本冲突重读后重新裁决。共享终检增加一次短事务内查询和竞争。异常时可暂停主动发送或收窄新增识别规则，保留明确静默、有效 hold 与发送前检查。旧版本会自动清 hold，不作为安全回退目标。

## P0-B · 话题拒绝与生命周期

**当前实现。** `memory/domain/topic_lifecycle.py` 的 `transition_topics` 允许 `user_spoke=True` 激活拒绝项，而所有用户回合都传 True。拒绝依赖上一标签，有些拒绝没有可写目标。历史只留 32 项。`_closing_state` 还可能把告别当成话题拒绝。

**问题。** 用户聊过别的内容后，一句“随便”便可能让模型重新选中旧拒绝话题。仅在主动候选里过滤也拦不住工作摘要、开放线索、长期关注和普通分享重新带出该题。

**目标。** 同一会话的拒绝由用户明确撤销或指定恢复。限定一次直接回答的请求只授权该次回答。关闭、暂搁和持续到用户撤销的拒绝分别处理。本期拒绝范围覆盖同一会话的跨日、工作记忆过期及归档。不同会话之间不自动继承长期禁提约束，也不直接搬用旧会话的开放线索和拒绝过的候选。本方案不承诺跨会话永久禁提。

**文件与函数。** `memory/domain/topic_lifecycle.py` 的 `semantic_key`、`same_topic`、`transition_topics`，`memory/domain/placement.py` 的 `next_topic_label`，`memory/services/context_service.py` 的 `record_topic_transition`、`_record_topic`、`_apply_summary`、`working_for_turn`，`dialogue/services/proactive_topic_selection.py` 的 `shortlist_candidates`、`_closing_state`，`dialogue/services/proactive_topic_reconcile.py` 的 `reconcile_proactive_decision`，`turn_service.py` 的 `_context` 和两个迭代器。

**改造步骤。**
- [ ] 在生命周期模块新增 `topic_admission(states, topic, *, authorization) -> TopicAdmission`。授权由当前用户原文和可确定的话题身份派生，区分无授权、仅本轮回答、明确恢复。优先匹配稳定 ID，再用规范化标签和已确认别名。模糊相似只用于拦截候选，不能用来解除拒绝。无上一标签时，用户明确命名的拒绝目标仍可写入。
- [ ] 在模型前记录明确拒绝，将来源、稳定键及确定别名写进现有 `WorkingMemory.topic_states`。普通生命周期条目仍按原容量裁剪，拒绝限制独立保留。同会话的边界读取绕过普通工作摘要的可用期过滤，保持所有权检查。清空聊天继续清除该会话的工作状态和话题限制，既有长期事实按原规则处理。禁止摘要写入覆盖拒绝状态。
- [ ] 在普通与主动的候选构建、表达证据选择及发送终检中复用准入函数。若合法证据的引用会重新带出被拒话题，只在该轮过滤引用，保留存储原义。表达侧收到负面边界约束，发送前对明确命中执行阻断。禁止因一个候选非法就由纠偏器擅换为另一主题。
- [ ] 拆分近期收束和明确拒绝两个输入。显式用户拒绝和恢复在接收阶段处理。用户实际提及的话题不依赖回复是否成功。陪伴者新题的迁移安排在首个确实表达新焦点的气泡事务内，按决策 ID 幂等。首期仅在首泡可明确归入已核准主题时写新题，无法确定则保留原话题。无明确新主题 ID 时禁止回落并改写旧标签。

**依赖。** 复用 P0-A 的先写边界和发送事务。准入合同先于 P0-C、P1-A。旧拒绝项可继续读取，不尝试从无来源的历史文本推断拒绝或自动补全别名。

**副作用与回滚。** 近名话题可能被误挡，拒绝项留存会增大 JSON。只存必要身份及来源，不保存原文。可回退候选排序和别名的软匹配，保留原身份的拒绝与明确恢复合同。若产品要求跨会话永久禁提，另定存储、删除与可撤销策略，避免静默扩大用户指令范围。

## P0-C · 主动分享

**当前实现。** `_prepare_proactive_topics` 只服务定时或直接主动回合。有选题、去重、推荐和纠偏机制。用户回合可选择 Share，但缺少统一的素材列表。现有普通 Share 在一些输入下允许附加问句。`activity_tendency` 在时间上下文中为数值，主动准备里的旧分支却查字典。

**问题。** 会话内能联想却缺少稳定材料。主动候选为空时可能以轻联系兜底，控制层也可能用 Share 替代不允许的候选。材料、动机与引用可能错位。

**目标。** 在用户回合可以回应当前话题，也可以基于兴趣、观点或有效证据分享一点新内容。新话题需满足用户信号和准入条件。空候选或没有增量时允许放弃。纯 Share 可只陈述，零问。不增加现有定时发送频率。

**文件与函数。** `turn_service.py` 的 `_context`、`_prepare_proactive_topics`，`dialogue/domain/context_builder.py` 的 `decision_messages`、`_query`、`_matching`，`dialogue/domain/memory_evidence.py`，`dialogue/services/proactive_topic_selection.py` 的 `shortlist_candidates` 及重复判定，`proactive_topic_reconcile.py` 的 `reconcile_proactive_decision`，`dialogue/domain/suggestion.py` 和 `speech_turn.py`。

**改造步骤。**
- [ ] 新增 `dialogue/domain/share_materials.py` 的 `build_share_materials(...) -> list[ShareMaterial]`，复用当轮原文、允许使用的现有证据和人格兴趣。每项含短 ID、来源、话题键、内容摘要和证据 ID，最多两条。当前主题优先，只有用户允许换题时才补一个近期未重复的独立兴趣。素材不含定时问候或未响应追发指令。
- [ ] `decision_messages` 注入可选素材，`ModelDecisionSuggestion` 新增可空 `share_material_id`，同步封闭字段说明。规则推荐只提供合法选项。校验所选材料、动机、话题和引用一致，非法时回到有依据的当前回应或 Quiet。表达只收被核准的材料和证据。选择 Share 与发起新话题分别编码。
- [ ] 将纯 Share 的零问限制传到输出检查。需要具体信息时由决策明确选择有权限的 Ask。拆除旧作息字典分支，本期不重新分配时间加分，保留现有资格和时段规则。

**依赖。** P0-A/P0-B。P0-D 使用同一份合法素材，但人格判断仍引用档案与当前问题。P1-B 接管统一预算后继承纯 Share 零问。

**副作用与回滚。** 上下文会增加少量候选文本，误匹配可能抢题或引用旧事。可撤回用户回合的素材注入和选择逻辑，保留空字段兼容、事实约束及现有主动资格。

## P0-D · 人格自主性

**当前实现。** 人格档案、选题亲和度和关系主张已经影响行为。表达 Prompt 也鼓励独立表态，可能越过决策焦点。resolved_intent 路径没有像旧路径一样下发情绪归属，纠偏时偶尔丢失已选的个性焦点。

**问题。** 共情与赞同容易混同。表达可以自行制造分歧或回避已选的分歧。归属缺失时可能将陪伴者感受写成用户感受。

**目标。** 决策依据人格版本、当前证据和近期有据理由形成认同、补充、保留或不同意，允许无立场和基于新事实改变观点。表达只实现选定立场。关系表达不施压、不索取安慰，也不把主动联系限制视为需要修复的关系事件。

**文件与函数。** `dialogue/domain/context_builder.py` 的两段系统 Prompt、`decision_messages`、`realization_messages`，`dialogue/data/dialogue_policy.json`，`dialogue/domain/suggestion.py` 的 `ResolvedIntent.expression_payload`，`turn_service.py` 的 `_align_resolved_intent` 与 `_record_executed_state`。

**改造步骤。**
- [ ] 将共情与结论分开写入决策指令。首期复用 `self_motivation.viewpoint`、`content_focus`、`selected_motivation`、`utterance_tone` 表达判断。无实际分歧不要求制造分歧，不建立长期立场库或改写已有档案。
- [ ] `realization_messages` 从最终获准意图构建表达数据，仅当情绪动机被选用或明确支持时透传其归属。暂缓或丢弃的动机不下发。移除表达侧独立选立场的指令。已否决的用户边界不进入关系修复动机。
- [ ] 纠偏时区分缩减措辞预算和改变行为焦点。仅缩减预算时保留原立场。焦点改变时重绑依据并清除失效动机。无事实来源的第一人称经历不可作为记忆写入。

**依赖。** P0-A/P0-B 的裁决优先级。按 P0-C 冻结后的素材合同单独改人格决策和表达。

**副作用与回滚。** 指令过强可能诱发刻意反驳，近期观点也可能被误当永久偏好。可回退 Prompt 的立场偏好调整，保留情绪归属、依据校验和防施压约束。现有 PersonaVersion 不迁移。

## P1-A · 话题管理与会话连续性

**当前实现。** 离开应用通常仍复用托管线程。同一会话通过工作摘要、开放线索和话题状态延续，不同会话可读长期事实和关注。自然切走多记作 dormant，明确“等我再说”缺少独立恢复权限。归档、关闭、关注状态与摘要的开放线索可能不一致。

**问题。** “暂放一下”和“等我开口再聊”可能都只降权。跨日时容易把旧开放线索当成当前关注，新会话也可能把长期关注当成旧会话未完待续。

**目标。** 自然切换、用户指定暂停、正常关闭、拒绝、归档各有明确恢复策略。会话继续取决于用户当前内容和授权，跨日时只提供连续性线索。

**文件与函数。** `memory/domain/topic_lifecycle.py` 的 `topic_admission`（P0-B 新增）和 `transition_topics`，`memory/services/context_service.py` 的 `working_for_turn`、`_apply_summary`、`_merge_threads`、`_working_context`，`dialogue/domain/context_builder.py` 的 `_decision_working_context`、`_working_summary`，`dialogue/services/proactive_topic_selection.py` 的开放线索与关注候选。

**改造步骤。**
- [ ] 在现有话题状态记录增加可选 `resume_policy`，自然搁置沿用原规则。明确“等我再说”记为 `user_only`，正常关闭由用户明确重提恢复，拒绝遵循 P0-B。归档保留适用的限制，不能从状态枚举的变更推导新授权。
- [ ] 以准入结果裁剪开放线索、关注候选及决策摘要的主题提示。摘要可更新内容，不得通过合并或生成同义线索重新激活。相关长期事实仍按证据规则保留。将本轮用户明确提及和陪伴者发起分开计入生命周期。
- [ ] 同一 conversation ID 可恢复相关且合规的线索，跨日仅提高时间提示权重。新会话不继承当前主题、旧线索或旧会话暂停状态，只可按现有权限使用合格长期事实。不用 `detach_chat_log` 实现一般收束。

**依赖。** P0-B 的话题身份、准入和写入时点。向 P1-B 提供当前主题和用户暂停信号。

**副作用与回滚。** 摘要过滤过严可能丢失合法上下文。可回退摘要选择和推荐权重，保留拒绝及明确暂停的执行。完成兼容期前保留 `resume_policy` 的读取与解释。

## P1-B · 动态交流、倾听与停顿

**当前实现。** `quiet_policy.requires_response`、八字阈值和连续 Quiet 上限容易迫使接话。决策上下文已有情绪与精力。Prompt 和发送链分别计算 `TurnShape`，且缺少贯通多轮的倾听规则。

**问题。** “嗯”或倾诉的中间片段容易触发展开。对需要具体回答的短问题又不能简单减成沉默。句数、问句与气泡上限如果各算一遍会漂移。

**目标。** 支持正常交流、简短回应、倾听和自然停顿。硬性静默由 P0-A 裁决。模型只给可选交流方式，Python 按边界、显式待答需求和当前交流状态生成一份预算。

**文件与函数。** `dialogue/domain/suggestion.py` 的 `UserNeed`，`dialogue/domain/quiet_policy.py` 的 `apply_quiet_gate`、`requires_response`，`dialogue/domain/speech_turn.py` 的 `TurnShape` 与 `build_turn_shape`，`context_builder.py` 的 `realization_messages`，`turn_service.py` 的两个迭代器、`realization_input`、`_realize_bubbles`。

**改造步骤。**
- [ ] 给 `UserNeed` 增加可空 `exchange_mode`，可选 `normal/brief/listen/pause`。明确问题和求助优先于软性暂停，服从本轮的硬限制。短语气词不推断情绪。沿用现有输入规则作为旧记录缺省，取消针对无待答需求的连续 Quiet 强制开口。自然停顿不调表达，不排补发。
- [ ] 从既有会话消息尾部识别“先听我说完”，最多看最近 18 条，且只取过去 30 分钟内的消息。初次可短确认一次，后续片段零问、无建议、无抢题，默认可 Quiet。明确交还话轮或明确求答结束推断。主动入口可用同一识别结果避免在倾听时打断。明确要求长期安静仍由 P0-A 执行。
- [ ] 对最终动作计算一次 `TurnShape`，增加 `max_bubbles`、`allow_expansion`、`allow_decoration`。短回应最多一泡一句，Quiet 零泡，倾听确认及收束最多一泡且零问。普通上限继续沿用现有动作与分泡规则。预算作为参数下传给 Prompt、检查和拆泡，Question 约束沿用纯 Share 零问合同。

**依赖。** P0-A 的边界、P0-C 的纯 Share 约束、P1-A 会话连续性。P1-C 消费该预算。

**副作用与回滚。** 软性 Quiet 过多或倾听窗口过短会造成断续感。可恢复旧的软性回应判断及普通预算默认值，保留统一预算接口、硬性边界和禁问行为。倾听窗口为本版选定的初始实现参数，无长期状态迁移。

## P1-C · 自然表达与口语化

**当前实现。** `speech_issues` 对一般收束也要求出现表达个人意愿和睡眠词。问句计数在普通和主动路径不一致。流式可能先发首句，后续检查失败才发现部分交付。装饰器可能给倾听或严肃分歧补上不合时宜的表情。

**问题。** 无关的强制内容导致改写和套话，相邻气泡可能重复展开。即使 Prompt 给了正确风格，拆泡和装饰也可能改变实际效果。

**目标。** 允许一句自然回应后结束。有具体信息才展开，不强制共情开场、个人意愿、睡眠祝愿或追问。事实和已核准意图保持不变。流式与完整文本遵守同一预算。

**文件与函数。** `dialogue/domain/context_builder.py` 的 `realization_system_prompt`，`dialogue/domain/speech_turn.py` 的 `speech_issues`、`proactive_question_count`，`dialogue/domain/message_burst.py` 的 `split_companion_messages`，`dialogue/domain/expression_decoration.py` 的 `decorate_reply`，`turn_service.py` 的 `_realize_bubbles`、`_stream_realization`。

**改造步骤。**
- [ ] 精简表达指令为意图、事实来源、自然停句及预算四部分。移除通用收尾的睡眠词和个人意愿必填检查。睡眠语境可选祝愿。统一普通与主动问句检查，覆盖明显的无问号追问。
- [ ] 将 P1-B 预算同时用于首泡、尾端和整段。涉及明确禁问、收束或高风险事实的输出，先完成相应检查再发首泡，禁止把高风险断言当风格偏差放过。普通流式保留通过检查的前缀，首泡落库后只处理未发部分，不重发前缀。纯风格偏差不增额外模型调用。
- [ ] 去除无信息增量的跨泡展开提示，先记录相邻气泡重复的原因码，不做可能误删否定、时间限定或更正的自动合并。按预算限制分泡，关闭倾听、明确拒绝、正式纠错和严肃摩擦场景的装饰，装饰后的成品仍受硬约束。

**依赖。** P0-D 的最终意图与归属、P1-B 的预算合同。P0-A 已限制关闭回合和安全发送，P1-C 只清理其措辞和后处理。

**副作用与回滚。** 首泡缓冲可能增加等待，精简指令也可能减少有用细节。可回退普通文本的指令和拆泡策略，保留高风险输出检查、禁问预算和通用告别免睡眠词的修复。

## 实施顺序与变更边界

| 批次 | 实施顺序 | 交给下一批的接口或行为 |
| --- | --- | --- |
| 用户边界 | P0-A → P0-B | 统一边界裁决、事务内复核、话题准入与恢复授权 |
| 内容决策 | P0-C → P0-D | 可选分享材料、最终意图和证据、已选情绪归属 |
| 会话与表达 | P1-A → P1-B → P1-C | 会话延续规则、单一表达预算、输出和分泡规则 |

每项独立提交，优先采用兼容读取再启用新写入。交叉依赖通过上表合同交接，避免同批改动模型配置、人格档案、候选排序和表达风格。能力变更按逆序撤回。若需退回 P0-A/P0-B 之前的代码版本，先停用可能绕开现有保护的发送路径，保留用户状态与拒绝记录，避免恢复到已知越界行为。

本版明确的设计取舍为同会话话题拒绝、明确恢复主动联系、现有 JSON 渐进兼容、有限窗口内倾听，以及常规链路无新增模型调用。在实施前冻结这些职责与状态语义。若后续需要跨会话永久禁提或新的长期状态，先修订方案并明确范围，再调整代码。
