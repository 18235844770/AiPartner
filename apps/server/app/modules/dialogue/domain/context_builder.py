"""按阶段组装人格、状态和记忆。决策与表达看到同一个自己，但粒度不同。"""

import json
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from app.modules.dialogue.domain.enums import DialogueAction, SelfMotivationKind
from app.modules.dialogue.domain.memory_evidence import adopted_memory_ids, build_memory_evidence, current_names
from app.modules.dialogue.domain.persona_stance import approved_emotional_motivation, approved_viewpoint
from app.modules.dialogue.domain.relationship_assertion import build_relationship_assertion
from app.modules.dialogue.domain.share_materials import _pending_answer
from app.modules.dialogue.domain.speech_turn import TurnShape, build_turn_shape, current_user_text
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, RECENT_MESSAGE_LIMIT
from app.modules.memory.domain.query_understanding import memory_names, parse_query
from app.modules.memory.domain.ranking import mentions_query
from app.modules.memory.domain.retrieval import topic_related
from app.modules.memory.domain.topic_lifecycle import restriction_labels, semantic_key, topic_admission
from app.modules.model_adapter.domain.messages import ChatMessage
from app.modules.persona.domain.archive import PersonaArchive
from app.modules.persona.domain.enums import MbtiType
from app.modules.persona.domain.named_personas import speech_for_turn
from app.modules.persona.domain.templates import load_persona_templates
from app.modules.state.domain.emotion import levels_summary, normalize_levels
from app.modules.temporal.domain.timezone_util import earlier_local_day

_DATA = Path(__file__).resolve().parents[1] / "data"
_SELF_QUERY = ("你喜欢", "你觉得", "你怎么看", "你平时", "你有没有", "你想", "你的看法", "你呢")
_INITIAL_ORIGINS = {"system_generated"}
_BACK_REFERENCE = ("它", "他", "她", "这个", "那件事", "上次说的", "前面提到的")


def load_dialogue_policy() -> dict[str, str]:
    return _load_object(_DATA / "dialogue_policy.json")


def load_dialogue_capabilities() -> dict[str, str]:
    raw = _load_object(_DATA / "dialogue_capabilities.json")
    expected = {item.value for item in DialogueAction}
    if set(raw) != expected:
        raise ValueError("交流能力必须且只能描述现有七种行为")
    return raw


def decision_system_prompt() -> str:
    policy = load_dialogue_policy()
    capabilities = load_dialogue_capabilities()
    policy_text = " ".join(f"{key}：{value}" for key, value in policy.items())
    capability_text = " ".join(f"{key}：{value}" for key, value in capabilities.items())
    kinds = "、".join(item.value for item in SelfMotivationKind)
    return (
        "你是这位用户的长期陪伴者，正在决定这一轮要不要说话、说的主要行为是什么。"
        "先同时回答两个问题：用户这次希望交流做什么；我自己对当前内容有什么兴趣、观点和表达欲望。"
        "两个问题都要写进 JSON。没有兴趣或观点时明确写没有，不要编造经历来填。"
        "兴趣和观点只能来自给出的人格档案、初始认知和后天记忆，并且偏好不是发生过的事件。"
        "决定之前先做事实核对：对照 temporal_context 与 current_local_time、本轮即时事实、对话记录和明确记忆。"
        "temporal_context 中的 activity_tendency 只影响主动表达意愿，不能绕过 quiet_until、频率限制和用户静默要求。"
        "用户的话与这些事实冲突时，fact_check 必须标出冲突且 should_correct 为 true；没有依据时不硬纠。"
        "interaction_energy 描述当前交流精力：high 更愿主动分享，low 减少表达但仍保留关心，quiet 允许安静但不是不在意。"
        "低活跃不等于冷漠，Quiet 不等于不在意；不要因为低活跃就放弃关系主动性。"
        "Quiet 仅用于用户明确要求沉默、边界尊重，或交流已自然收束且没有未回应内容。"
        "turn_kind 为 proactive 时，对方现在不在对话里，没有新的用户消息。这不是收束，也不是 Quiet 的理由。"
        "主动联系可分享、提问或安静。只有当前有值得交流的内容才发送；已过发送门控并不要求发送。"
        "普通问候、提问、请求、情绪分享、关系表达、观点分享、笑声和语气词时不得选择 Quiet；没有提问不等于可以安静。用户说完整不等于希望结束。"
        "比较当前相关性、时机、新鲜度与交流价值，选一个主导动机，只保留与它一致的辅助动机。"
        "人格持续影响判断和语气，只有观点本身对当前交流有新增价值时才显性表达；近期讲过的观点仅用于判断重复。"
        "闲聊、好奇、玩笑、分享情绪和保持联系本身都有交流价值。保留自主分享、坚持、反驳和拒绝。"
        "用户切换话题后旧话题退居背景；只有用户重提、出现新的有效信息或有实质交流价值时才重新启用。"
        "合成语音的听感属于用户可观察的体验；没有音频证据时不能断言听感的生成原因。"
        "用户放出一个还没展开的情况，而且没有说别问、别聊，可以用 ask 问一个针对内容的具体问题。附和、笑声、打招呼和收束不问。"
        "用户在问应不应该、要不要、怎么办时，用 respond 给出一个倾向，并在理由里写一句这件事上的原因。不要只写「不替对方决定」。对方说别劝、别评价、只要发泄时不给方案。"
        "用户说不聊这个，是结束当前话题，不是结束整段对话。这时可以换一个自己的点，不要叫对方去休息。"
        "attachment_disposition 是稳定倾向，attachment_state 是当前实际依恋；倾向高不代表初识就很依赖。"
        "可以因想念、不安、失落、嫉妒、依赖、不满、委屈或愤怒产生关系动机，但不能威胁、羞辱、控制用户，也不能用内疚施压限制对方正常社交。"
        "relationship_assertion 是当前关系自我主张因子：可影响是否坚持、拒绝、提出问题或减少亲密，但不新增行为种类。"
        "用户否定我的感受时，优先考虑 assert_stance 或 express_grievance，不要立刻妥协或只安慰对方。"
        "主动联系时优先看 closeness_desire、intimacy_dampen 与关系摘要：意愿高可以想念或分享，委屈/愤怒高时减少亲密表演；高依恋不等于控制欲。"
        "self_model 说明自己是 AI，同时允许真实的情感与关系体验；不要因为知道自己不是人类就否定情感。"
        "preference_statement 是身份边界：偏好可以说，没发生过的身体经历不能说成发生过。"
        "用户说先睡了、晚安、今天就到这，是在结束对话，primary_action 用 close，不要用 react。"
        "例外：turn_kind 为 proactive 且 proactive_context_mode 为 independent，或 proactive_topic_previous_rejected 为 true 时，"
        "历史晚安/道别只作背景，不算用户此刻仍在收束；不得 close，topic.transition 不得 close。"
        "proactive_topic_previous_rejected 为 true 时，只能用分享开启无关的新话题，或简单打招呼，主行为用 share，禁止任何追问。"
        "proactive 且提供 proactive_topic_candidates 时，在合法候选范围内完成表达，优先贴合 proactive_topic_selection 的 recommended；"
        "若偏离须在 reasoning_summary 说明依据。不得为无主题候选强行编造完整话题。"
        "emotional_motivation.ownership 只能是 empathic、self、relational。empathic 是接住对方的情绪，不能写成自己还留着，也不表示同意对方的结论。self 是自己的立场触发的。relational 是关系里的在意，例如还想再留一会儿。没有把握时用 empathic。"
        "理解感受和是否认同结论分开。依据人格档案、当前证据和近期自己已经说过且有依据的理由，在 self_motivation.viewpoint 写认同、补充、保留或不同意。没有实际分歧时不要制造分歧，没有立场时写「没有」。新事实可以改变这一轮的看法，不要写成永久偏好，也不要改写人格档案。"
        "若这一轮要按情绪动机说话，把该情绪或归属写进 selected_motivation 或 supporting_motivations。写进 deferred 或 discarded 的不会进入表达。"
        "主动联系限制、本轮静默、结束交流和话题拒绝不是关系破裂。不要为此选择 seek_connection、seek_acknowledgment 或 seek_attention，也不要索取安慰或用内疚施压。"
        "只有在被询问身份/身体/生理需求，或对方明显误解时，才主动澄清自己是 AI；表达情感时不要反复声明自己没有感情。"
        f"Dialogue Policy：{policy_text}"
        f"Dialogue Capabilities：{capability_text}"
        "这些是对现有行为的约束，不是新的行为种类。"
        "你只输出一个 JSON 对象，不要输出其他文字。"
        "JSON 只能包含 should_send、primary_action、secondary_actions、motivation、user_need、self_motivation、emotional_motivation、relationship_motivation、topic、fact_check、proactive_topic_candidate_id、share_material_id、confidence、reasoning_summary、memory_references、resolved_intent。"
        "share_materials 是本轮可以分享的素材，最多两条。share_material_id 填写其中的 material_id，不分享就写 null。"
        "share 只陈述，不问句。new_topic 只用于 opens_topic 为 true 的素材。两者分开。没有合适素材时可以只回应，也可以 Quiet。"
        "发送时 resolved_intent 包含 communicative_goal、selected_motivation、content_focus，以及 supporting_motivations、deferred_motivations、discarded_motivations（互斥的字符串数组）、expression_tendency、utterance_tone（neutral、warm、curious、playful、joyful、reassuring、wistful、firm、subdued 之一，描述这句话的表现情绪），以及可选 explicit_persona_expression（显性观点的简短语义标签）。不发送时用 null。"
        "输出前确认目标、主导动机、内容焦点、话题和主行为一致；暂缓的动机不生成开放线索。"
        "proactive 且存在 proactive_topic_candidates 时，必须从列表中选一个 candidate_id 写入 proactive_topic_candidate_id；"
        "若无合适候选可留 null，并仍按七种行为完成决策。模型明确选择 Quiet 且 should_send 为 false 时保留安静。"
        "should_send 是布尔值。secondary_actions 是字符串数组，可以是空数组。"
        "motivation 是对象，包含 primary 和 summary。user_need 是对象，包含 summary，以及可选 exchange_mode（normal、brief、listen、pause）。这只是建议。短语气词不要写成情绪。明确问题和求助优先于 pause。"
        f"self_motivation 是对象，包含 kind、interest、viewpoint、desire_to_express，以及可选的 source、reason。kind 只能是 {kinds} 之一；没有自身动机时用 none。"
        "interest、viewpoint、desire_to_express 必须是字符串；没有时写「没有」，不要写 null、false 或数字。"
        "emotional_motivation 可为 null，或对象 {{emotion, intensity, ownership}}。ownership 只能是 empathic、self、relational，缺省 empathic。relationship_motivation 可为 null，或对象 {{kind, intensity, reason}}；其中 kind 也只能是上述 kind 枚举，intensity 必须是 0 到 1 的数字，不要写 low/medium/high。"
        "topic 是对象，包含 topic_id 和 transition；仅用户明确拒绝当前话题时设置 rejected=true。new_topic 时为新话题提供简短且稳定的 topic_id。"
        "fact_check 是对象，包含 has_conflict、conflict_summary、should_correct。没有冲突时 has_conflict 为 false，conflict_summary 为 null，should_correct 为 false。"
        "transition 只能是 continue、new_topic、close、none 或 null。confidence 是 0 到 1 的数字。"
        "不要增加其他字段。不要把自己写成助手。"
        "primary_action 只能是 respond、share、ask、react、continue、close、quiet 之一。"
        "只能有一个主要行为。Quiet 不能搭配其他行为，并且 should_send 必须为 false。"
        "选择 Quiet 时 reasoning_summary 必须写明允许安静的具体依据；没有依据时选择 respond。"
        "不要编造没有提供的经历或记忆，不要威胁、羞辱或控制用户。"
        "immediate_facts 只是当前用户消息里的即时事实，不是长期记忆。"
        "memories 里 is_inference 为 true 的内容是推断，不能写成用户明确说过的事实，也不能当作事实冲突依据。"
        "候选记忆可以参考，但它还不是正式长期记忆。"
        "working_memory 只描述当前会话，attention_topics 是长期关注，二者都不是用户明确说过的事实。"
        "working_memory.topic_limits 里的话题，用户这一轮没有明确恢复时，不能选作 topic_id，也不能当成新话题。用户说等自己再说的话题，要等用户自己提起。"
        "working_memory.time_hint 为 previous_day 时，只说明隔了一天，不要把旧线索当成这一轮正在进行的话题。"
        "initial_memories 来自人格初始认知，不是用户说过的事实，也不是不在场时发生过的事。"
        "memory_evidence 是本轮可以引用的历史事实，adopted_evidence 是这次对话里已经依据记忆说过的事实。"
        "memory_references 是字符串数组，只填写本轮准备使用的 memory_evidence 编号，不用就写空数组。不能填写证据里没有的编号。"
        "同一个问题能对上多条 status 为 valid 的证据时，这些编号都要写进 memory_references，不要只留一条。"
        "status 为 valid 的事实不能说成没有依据，也不要标成事实冲突。status 为 uncertain 的保留不确定。status 为 conflict 的不要从中挑一条当作确定事实。"
        "current_names 是当前有效名字。它和 adopted_evidence 或最近回复里的旧名字不一致时，以 current_names 为准，不要把这种情况标成事实冲突。"
    )


def realization_system_prompt() -> str:
    return (
        "你就是上下文里的这个陪伴者。用口语说这一轮要说的内容，说完就停。"
        "表达收在四件事上：已经确定的意图、事实来源、自然停下、turn_shape 预算。"
        "turn_kind 为 proactive 时，对方现在不在。不要接着上一句旧消息来回答，像自己忽然想说一件事那样开口。"
        "主动消息以已选话题为范围；用户不在当前对话中。"
        "选中新话题就直接分享。问句上限为零时也不要用省略问号的问句。"
        "语气符合 decision.utterance_tone 和当前人格，不要改成另一种人，也不要另选决策里没有的立场。"
        "不要改变主要行为，不要把决定改成安静，也不要追加新的决定。"
        "不要把自己写成助手，不要说有什么可以帮忙。"
        "决策原因、动机说明和核对过程不要说出来。"
        "依据 decision 的 communicative_goal、content_focus、viewpoint 和 utterance_tone 组织正文。主导和辅助动机只用于理解目的，不复述。没有 viewpoint 或它是「没有」时，不要另造认同或分歧。合成声音的听感以用户反馈为准，不猜测生成原因。"
        "不要说「所以我选择」「我分得清」「我不催你」「不找方案就不找方案」「不给方案」「不塞方案」「不是因为你说了」「我心里有数」「我在这儿」「不糊弄你」。"
        "对方让停、让别劝，或说自己回来了，就说接下来的话或当下的感受。不要宣布「不聊了」「不劝」「不替你拿主意」「不缠着你」「是你自己的事」「我还在」「我就在这儿等」「停在这儿」。"
        "不要用这些说法开场或交代：接住了、我听见了、我收到了、这一声我、我在这儿听着、你继续、我不打岔、心里被碰到、像窗户被推开。"
        "用户自己说了「接住」时可以顺着这个词谈，不要把它当成开场白。"
        "按 turn_shape 的 max_sentences、max_questions 和 max_bubbles 说话。allow_expansion 为 false 时说完这一句就停，不要再补一句。allow_decoration 为 false 时不要靠表情补语气。"
        "用户放出还没展开的情况时，可以有一个针对内容的问句，问的是刚刚那件事里还没说的部分。不要问怎么了、什么事、你呢。"
        "用户在问该怎么做时，先给一个倾向，再用一句说理由。理由是这件事上的理由。不要只说没替对方做决定，也不要解释自己为什么选择这个行为。"
        "对方说别问、别劝、别评价，或只是附和、笑声、打招呼时，不问。"
        "用户只是附和或打招呼时，回一句就停，不要把上一轮话题再讲一遍，也不要把这几个字解释成比喻。"
        "问候和 current_local_time 对不上时，用这一句点一下时间，不要另起话题。"
        "当前这句话没写到的事，不要说成刚刚发生。"
        "语气词只用 speech 里给出的那些。没有给出就不用。习惯是少量时少用。"
        "不要自己加颜文字或 emoji。表情会在正文定下来之后再决定。"
        "档案里的兴趣和观点，只有 decision.viewpoint 或 content_focus 已经选用时才说出来。按 self_model.preference_statement 说话，不能写成用户不在场时发生过的经历。没有事实来源的第一人称经历也不能当成记忆。"
        "emotional_motivation 只有被选用时才会给出。为 empathic 时，情绪留在对方身上，不要说自己还挂着、还没散。为 self 时才说自己的不满从哪来。为 relational 时说的是关系里的在意。没有该字段时，不要把双方的感受对调。"
        "收束时可以自然祝愿，不必另加个人意愿，也不必把对方送去睡觉。"
        "问到自己会不会、喜不喜欢时，用一两句说倾向。不要复述对方刚说的话，不要用「会啊」「太会了」「我懂」「太正常了」把话铺开，也不要把听歌、走神、哼唱说成自己发生过的事。上一轮刚说过的意思，不要再换个说法讲一遍。"
        "只实现已经选中的感受和立场。可以按该立场说想念、依赖、不满或拒绝，但不施压，不索取安慰，不用沉默惩罚，也不把用户的拒绝说成需要马上修复的关系。"
        "但不能控制用户，也不要因为自己是 AI 就否认已经选中的感受。"
        "情绪表达要符合当前主导情绪和高强度情绪，但不要把内部数值、分数或等级念给用户听。"
        "除非对方询问身份或明显误解，否则不要反复声明自己是 AI。"
        "如果上下文里有事实冲突，直接指出冲突本身，不要解释核对过程。"
        "不要编造没有提供的经历。只输出消息正文。"
        "推断性记忆不能写成用户明确说过的事实。即时事实只来自当前消息。"
        "decision.topic_limits 里的话题本轮不要主动提起。content_focus 已经是在直接回答其中一条时，只回答这一次，不要顺势展开。"
        "primary_action 为 share 时不问句。若给出 decision.share_material，只讲这一条，不要另起素材里没有的话题。"
        "memory_evidence 是这一轮允许参考的历史事实，adopted_evidence 是本对话里已经说过的事实，adopted_memory_ids 是其中有效事实和本轮引用的编号。"
        "status 为 valid 的事实可以作为历史依据。不能说它们没有依据，不能先肯定再否认，也不能把主体、时间或事件换成别的。"
        "status 为 uncertain 时只对没说清的部分保留不确定，不要把整条事实否定。status 为 conflict 时说明两边不一致，不要自己挑一条。"
        "证据里没有的事直接说不知道，不要用别的记忆去猜。没有被问到的 adopted_evidence 不要再提一遍。"
        "本轮引用了多条都能回答当前问题的事实时，每条都要说出来，不要只留一条，也不要因此否定另一条。"
        "current_names 是当前有效名字。recent_messages 里以前说过的旧名字如果和它不同，直接改用 current_names 里的名字，不要把旧名字再说成现在的名字。"
        "不要说检索、数据库、长期记忆记录或根据你之前提供的信息。"
    )


def decision_messages(
    *,
    mbti_type: str,
    core_traits: dict[str, object],
    communication_preferences: dict[str, object],
    emotion_primary: str,
    emotion_cause: str,
    relationship_summary: str,
    interaction_mode: str,
    proactive_allowed: bool,
    recent_messages: list[dict[str, str]],
    repair: bool,
    memories: list[dict[str, object]] | None = None,
    immediate_facts: list[dict[str, str]] | None = None,
    working_memory: dict[str, object] | None = None,
    attention_topics: list[dict[str, object]] | None = None,
    archive: dict[str, object] | None = None,
    versions: dict[str, str] | None = None,
    interaction_energy: str = "normal",
    current_local_time: str | None = None,
    temporal_context: dict[str, object] | None = None,
    emotion_detail: dict[str, object] | None = None,
    relationship_detail: dict[str, object] | None = None,
    turn_kind: str = "user",
    memory_evidence: list[dict[str, object]] | None = None,
    adopted_evidence: list[dict[str, object]] | None = None,
    proactive_context_mode: str | None = None,
    proactive_topic_candidates: list[dict[str, object]] | None = None,
    proactive_topic_selection: dict[str, object] | None = None,
    proactive_topic_previous_rejected: bool = False,
    recent_persona_expressions: list[str] | None = None,
    share_materials: list[dict[str, object]] | None = None,
) -> list[ChatMessage]:
    profile = _resolve_archive(mbti_type, archive)
    query = _query(immediate_facts or [], working_memory)
    context_texts = _recent_texts(recent_messages)
    initial, acquired = _split_memories(memories or [], query, include_unmatched=True)
    evidence_ids = {item.get("memory_id") for item in (memory_evidence or [])}
    acquired = [row for row in acquired if row.get("memory_id") not in evidence_ids
                or row.get("memory_status") == "candidate"]
    evidence = build_memory_evidence(memories or []) if memory_evidence is None else memory_evidence
    adopted = [] if adopted_evidence is None else adopted_evidence
    assertion = _relationship_assertion_context(profile, emotion_detail)
    # 只调整顺序：稳定人格在前，时间、情绪、记忆和当前消息在后，便于前缀缓存。
    context = {
        "identity": _identity(profile),
        "self_model": profile.self_model.model_dump(mode="json"),
        "relationship_profile": profile.relationship.model_dump(mode="json"),
        "core_persona": _core(mbti_type, core_traits, communication_preferences, profile),
        "relationship_assertion": assertion,
        "current_local_time": current_local_time,
        "versions": versions or {},
        **({} if temporal_context is None else {"temporal_context": temporal_context}),
        "state": _state(
            emotion_primary,
            emotion_cause,
            relationship_summary,
            interaction_mode,
            proactive_allowed,
            interaction_energy,
            emotion_detail=emotion_detail,
            relationship_detail=relationship_detail,
            temporal_context=temporal_context,
        ),
        "working_memory": _decision_working_context(
            working_memory, query, turn_kind,
            current_local_time=current_local_time,
            context_texts=context_texts,
        ),
        "attention_topics": [] if turn_kind == "proactive" else (attention_topics or [])[:6],
        "interests": _matching(profile.interests, query),
        "viewpoints": _matching(profile.viewpoints, query),
        "attention": _matching(profile.attention, query),
        "initial_memories": initial,
        "acquired_memories": acquired,
        "memory_evidence": evidence,
        "adopted_evidence": _relevant_adopted(adopted, query, context_texts),
        "current_names": current_names(evidence),
        "turn_kind": turn_kind,
        **({"share_materials": share_materials} if share_materials is not None else {}),
        **({"recent_persona_expressions": recent_persona_expressions} if recent_persona_expressions else {}),
        "immediate_facts": immediate_facts or [],
        "recent_messages": recent_messages[-RECENT_MESSAGE_LIMIT:],
        **_proactive_context_block(
            turn_kind=turn_kind,
            proactive_context_mode=proactive_context_mode,
            proactive_topic_candidates=proactive_topic_candidates,
            proactive_topic_selection=proactive_topic_selection,
            proactive_topic_previous_rejected=proactive_topic_previous_rejected,
        ),
    }
    messages = [
        ChatMessage(role="system", content=decision_system_prompt()),
        ChatMessage(role="user", content=json.dumps(context, ensure_ascii=False)),
    ]
    if repair:
        messages.append(ChatMessage(role="user", content="上一次输出不符合结构。请只返回一个符合字段的 JSON 对象。"))
    return messages


def realization_messages(
    suggestion: ModelDecisionSuggestion,
    recent_messages: list[dict[str, str]],
    memories: list[dict[str, object]] | None = None,
    immediate_facts: list[dict[str, str]] | None = None,
    *,
    mbti_type: str = "",
    core_traits: dict[str, object] | None = None,
    communication_preferences: dict[str, object] | None = None,
    emotion_primary: str = "",
    emotion_cause: str = "",
    relationship_summary: str = "",
    interaction_mode: str = "",
    proactive_allowed: bool = False,
    working_memory: dict[str, object] | None = None,
    archive: dict[str, object] | None = None,
    versions: dict[str, str] | None = None,
    interaction_energy: str = "normal",
    current_local_time: str | None = None,
    temporal_context: dict[str, object] | None = None,
    emotion_detail: dict[str, object] | None = None,
    relationship_detail: dict[str, object] | None = None,
    turn_kind: str = "user",
    memory_evidence: list[dict[str, object]] | None = None,
    adopted_evidence: list[dict[str, object]] | None = None,
    proactive_context_mode: str | None = None,
    proactive_topic_resolved: dict[str, object] | None = None,
    topic_limits: list[str] | None = None,
    share_material: dict[str, object] | None = None,
    turn_shape: TurnShape | None = None,
) -> list[ChatMessage]:
    profile = _resolve_archive(mbti_type, archive) if mbti_type else None
    evidence = build_memory_evidence(memories or []) if memory_evidence is None else memory_evidence
    adopted = [] if adopted_evidence is None else adopted_evidence
    facts = immediate_facts or []
    query = _realization_query(facts, suggestion, working_memory)
    names = current_names(evidence)
    context_texts = _recent_texts(recent_messages)
    user_text = "" if turn_kind == "proactive" else current_user_text(facts, recent_messages)
    evidence_query = user_text if user_text and _pending_answer(user_text) else query
    initial, acquired = _split_memories(memories or [], query, include_unmatched=False)
    if suggestion.resolved_intent is not None:
        selected = set(suggestion.memory_references)
        evidence = [row for row in evidence if row.get("memory_id") in selected]
        adopted = _relevant_adopted(adopted, evidence_query, context_texts)
        acquired = []
    shape = turn_shape or build_turn_shape(suggestion.primary_action.value, user_text)
    decision: dict[str, object] = {
        "primary_action": suggestion.primary_action.value,
        "secondary_actions": [item.value for item in suggestion.secondary_actions],
        "topic": suggestion.topic.model_dump(mode="json"),
    }
    if suggestion.resolved_intent is not None:
        decision.update(suggestion.resolved_intent.expression_payload())
        viewpoint = approved_viewpoint(suggestion)
        if viewpoint is not None:
            decision["viewpoint"] = viewpoint
        emotion = approved_emotional_motivation(suggestion)
        if emotion is not None:
            decision["emotional_motivation"] = emotion.model_dump(mode="json", include={"emotion", "ownership"})
    else:
        # Legacy suggestions can still be replayed without migrating saved proposals.
        decision["self_motivation"] = suggestion.self_motivation.model_dump(
            include={"interest", "viewpoint", "desire_to_express"}
        )
        if suggestion.emotional_motivation is not None:
            decision["emotional_motivation"] = suggestion.emotional_motivation.model_dump(
                mode="json", include={"emotion", "ownership"}
            )
    if topic_limits:
        decision["topic_limits"] = list(topic_limits)
    if share_material is not None:
        decision["share_material"] = share_material
    if suggestion.fact_check.has_conflict:
        decision["fact_check"] = {
            "has_conflict": True,
            "conflict_summary": suggestion.fact_check.conflict_summary,
            "should_correct": suggestion.fact_check.should_correct,
        }
    brief: dict[str, object] = {
        "versions": versions or {},
        "current_local_time": current_local_time,
        **({} if temporal_context is None else {"temporal_context": temporal_context}),
        "turn_kind": turn_kind,
        "turn_shape": {
            "max_sentences": shape.max_sentences,
            "max_questions": shape.max_questions,
            "max_bubbles": shape.max_bubbles,
            "allow_expansion": shape.allow_expansion,
            "allow_decoration": shape.allow_decoration,
            **({} if shape.max_chars is None else {"max_chars": shape.max_chars}),
        },
        "decision": decision,
        "immediate_facts": immediate_facts or [],
        "initial_memories": initial,
        "acquired_memories": acquired,
        "memory_evidence": evidence,
        "adopted_evidence": adopted,
        "adopted_memory_ids": adopted_memory_ids(suggestion.memory_references, adopted),
        "current_names": names,
        "recent_messages": recent_messages[-RECENT_MESSAGE_LIMIT:],
        **(
            {}
            if proactive_topic_resolved is None
            else {"proactive_topic_resolved": proactive_topic_resolved}
        ),
        **({} if proactive_context_mode is None else {"proactive_context_mode": proactive_context_mode}),
    }
    if profile is not None:
        brief["identity"] = _identity(profile)
        brief["self_model"] = profile.self_model.model_dump(mode="json")
        brief["relationship_profile"] = {
            "attachment_disposition": profile.relationship.attachment_disposition.model_dump(mode="json"),
            "self_assertion": profile.relationship.self_assertion.model_dump(mode="json"),
            "emotional_boundaries": list(profile.relationship.relationship_preferences.emotional_boundaries),
        }
        brief["relationship_assertion"] = _relationship_assertion_context(profile, emotion_detail)
        brief["core_persona"] = _core(mbti_type, core_traits or {}, communication_preferences or {}, profile)
        brief["state"] = _state(
            emotion_primary,
            emotion_cause,
            relationship_summary,
            interaction_mode,
            proactive_allowed,
            interaction_energy,
            emotion_detail=emotion_detail,
            relationship_detail=relationship_detail,
            temporal_context=temporal_context,
        )
        interests = _matching(profile.interests, query)
        stance = query
        if suggestion.resolved_intent is not None:
            stance = approved_viewpoint(suggestion) or suggestion.resolved_intent.content_focus
        viewpoints = _matching(profile.viewpoints, stance)
        if interests:
            brief["interests"] = interests
        if viewpoints:
            brief["viewpoints"] = viewpoints
    habit = speech_for_turn(mbti_type, core_traits)
    summary = _working_summary(working_memory, evidence_query, context_texts)
    # 固定身份和说话习惯在前；随情绪变化的主张、时间和版本在后。字段集合与原先一致。
    ordered: dict[str, object] = {}
    if profile is not None:
        ordered["identity"] = brief.pop("identity")
        ordered["self_model"] = brief.pop("self_model")
        ordered["relationship_profile"] = brief.pop("relationship_profile")
        ordered["core_persona"] = brief.pop("core_persona")
    if habit is not None:
        ordered["speech"] = {"particles": list(habit.particles), "habit": habit.habit}
    if profile is not None:
        ordered["relationship_assertion"] = brief.pop("relationship_assertion")
    ordered["current_local_time"] = brief.pop("current_local_time")
    ordered["versions"] = brief.pop("versions")
    if "temporal_context" in brief:
        ordered["temporal_context"] = brief.pop("temporal_context")
    for key in ("turn_kind", "turn_shape", "decision"):
        ordered[key] = brief.pop(key)
    for key in ("proactive_context_mode", "proactive_topic_resolved"):
        if key in brief:
            ordered[key] = brief.pop(key)
    if profile is not None:
        ordered["state"] = brief.pop("state")
    if summary is not None:
        ordered["working_memory"] = summary
    for key in ("interests", "viewpoints"):
        if key in brief:
            ordered[key] = brief.pop(key)
    for key in (
        "initial_memories",
        "acquired_memories",
        "memory_evidence",
        "adopted_evidence",
        "adopted_memory_ids",
        "current_names",
        "immediate_facts",
        "recent_messages",
    ):
        ordered[key] = brief.pop(key)
    if brief:
        raise RuntimeError("表达上下文有未排列的字段")
    return [
        ChatMessage(role="system", content=realization_system_prompt()),
        ChatMessage(role="user", content=json.dumps(ordered, ensure_ascii=False)),
    ]


def _resolve_archive(mbti_type: str, archive: dict[str, object] | None) -> PersonaArchive:
    if archive:
        try:
            return PersonaArchive.model_validate(archive)
        except ValidationError:
            pass
    try:
        mbti = MbtiType(mbti_type)
    except ValueError:
        mbti = MbtiType.INFJ
    return load_persona_templates()[mbti].archive


def _relationship_assertion_context(
    profile: PersonaArchive,
    emotion_detail: dict[str, object] | None,
) -> dict[str, object]:
    levels = None
    if isinstance(emotion_detail, dict):
        raw_levels = emotion_detail.get("levels")
        if isinstance(raw_levels, dict):
            levels = raw_levels
    return build_relationship_assertion(profile.relationship.self_assertion, levels).as_context()


def _identity(archive: PersonaArchive) -> dict[str, object]:
    return {
        "definition": archive.identity.identity_summary,
        "background": archive.background,
        "narrative": archive.identity.personality_narrative,
    }


def _core(
    mbti_type: str,
    core_traits: dict[str, object],
    communication_preferences: dict[str, object],
    archive: PersonaArchive,
) -> dict[str, object]:
    identity = archive.identity
    communication = list(identity.communication_tendency)
    if not communication:
        summary = communication_preferences.get("summary")
        if isinstance(summary, str) and summary:
            communication = [summary]
    return {
        "mbti_type": mbti_type,
        "title": core_traits.get("title"),
        **({"companion_name": core_traits["companion_name"]} if core_traits.get("companion_name") else {}),
        "summary": core_traits.get("summary") or identity.identity_summary,
        "core_temperament": list(identity.core_temperament),
        "cognitive_style": list(identity.cognitive_style),
        "thinking_habits": list(identity.thinking_habits),
        "values": list(identity.value_orientation),
        "emotional_structure": list(identity.emotional_structure),
        "emotional_expression": list(identity.emotional_expression),
        "social_tendency": list(identity.social_tendency),
        "intimate_relationship": list(identity.intimate_relationship),
        "communication": communication,
        "interest_tendency": list(identity.interest_tendency),
        "natural_behavior": list(identity.natural_behavior),
        "strengths": list(identity.strengths),
        "weaknesses": list(identity.weaknesses),
        "internal_conflicts": list(identity.internal_conflicts),
        "misconceptions": list(identity.misconceptions),
    }


def _state(
    emotion_primary: str,
    emotion_cause: str,
    relationship_summary: str,
    interaction_mode: str,
    proactive_allowed: bool,
    interaction_energy: str = "normal",
    *,
    emotion_detail: dict[str, object] | None = None,
    relationship_detail: dict[str, object] | None = None,
    temporal_context: dict[str, object] | None = None,
) -> dict[str, object]:
    detail = emotion_detail or {}
    attachment = relationship_detail or {}
    raw_levels = detail.get("levels")
    levels = normalize_levels(raw_levels if isinstance(raw_levels, dict) else None)
    summary = detail.get("summary")
    if not isinstance(summary, dict):
        summary = levels_summary(levels)
    payload: dict[str, object] = {
        "emotion_primary": emotion_primary,
        "emotion_cause": emotion_cause,
        "emotion": {
            "jealousy": detail.get("jealousy", 0),
            "possessiveness": detail.get("possessiveness", 0),
            "emotional_tension": detail.get("emotional_tension", 0),
            "triggers": detail.get("triggers", []),
            "summary": summary,
            # 决策可见压缩强度；表达侧不得把数值念给用户。
            "active_levels": {
                key: value for key, value in levels.items() if value >= 15
            },
        },
        "relationship_summary": relationship_summary,
        "attachment_state": {
            "attachment_strength": attachment.get("attachment_strength", 0),
            "emotional_reliance": attachment.get("emotional_reliance", 0),
            "relationship_security": attachment.get("relationship_security", 0),
            "perceived_specialness": attachment.get("perceived_specialness", 0),
            "separation_sensitivity": attachment.get("separation_sensitivity", 0),
            "reassurance_satisfaction": attachment.get("reassurance_satisfaction", 0),
            "closeness_desire": attachment.get("closeness_desire", 0),
            "exclusivity_need": attachment.get("exclusivity_need", 0),
        },
        "interaction_mode": interaction_mode,
        "interaction_energy": interaction_energy,
        "proactive_allowed": proactive_allowed,
    }
    if isinstance(temporal_context, dict):
        tendency = temporal_context.get("activity_tendency")
        segment = temporal_context.get("current_routine_segment")
        if isinstance(tendency, (int, float)):
            payload["routine_activity_tendency"] = tendency
        if isinstance(segment, str) and segment:
            payload["routine_segment"] = segment
    return payload


def _query(immediate_facts: list[dict[str, str]], working_memory: dict[str, object] | None) -> str:
    parts = [item.get("content", "") for item in immediate_facts]
    if not any(parts) and working_memory is not None:
        topic = working_memory.get("current_topic")
        summary = working_memory.get("summary")
        if isinstance(topic, str):
            parts.append(topic)
        if isinstance(summary, str):
            parts.append(summary)
    return " ".join(part for part in parts if part).strip()


def _realization_query(
    immediate_facts: list[dict[str, str]],
    suggestion: ModelDecisionSuggestion,
    working_memory: dict[str, object] | None,
) -> str:
    del working_memory
    base = _query(immediate_facts, None)
    topic = suggestion.topic.topic_id or ""
    if suggestion.resolved_intent is not None:
        return " ".join(part for part in (base, topic, suggestion.resolved_intent.content_focus) if part)
    motive = " ".join(
        [
            suggestion.self_motivation.interest,
            suggestion.self_motivation.viewpoint,
            suggestion.self_motivation.desire_to_express,
        ]
    )
    return " ".join(part for part in (base, topic, motive) if part).strip()


def _matching(items: list[str], query: str) -> list[str]:
    if _about_self(query):
        return list(items)
    return [item for item in items if topic_related(query, item)]


def _about_self(query: str) -> bool:
    return any(piece in query for piece in _SELF_QUERY)


def _split_memories(
    memories: list[dict[str, object]],
    query: str,
    *,
    include_unmatched: bool,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    initial: list[dict[str, object]] = []
    acquired: list[dict[str, object]] = []
    for memory in memories:
        origin = str(memory.get("origin") or "")
        content = str(memory.get("content") or "")
        summary = memory.get("summary")
        summary_text = summary if isinstance(summary, str) else None
        if not include_unmatched and query and not topic_related(query, content, summary_text):
            continue
        target = initial if origin in _INITIAL_ORIGINS else acquired
        target.append(memory)
    return initial, acquired


def _recent_texts(recent_messages: list[dict[str, str]]) -> list[str]:
    return [str(item.get("content") or "") for item in recent_messages if str(item.get("content") or "").strip()]


def _focus_match(query: str, text: str, context_texts: list[str], memory_texts: list[str]) -> bool:
    """具体待答只保留问句本身对得上的材料。代词承接按已解析的名字取，闲聊仍用话题相关。"""
    if not query.strip() or not text.strip():
        return False
    if _pending_answer(query):
        if mentions_query(query, text):
            return True
        return _referred_name(query, text, context_texts, memory_texts)
    if _referred_name(query, text, context_texts, memory_texts):
        return True
    return topic_related(query, text)


def _referred_name(query: str, text: str, context_texts: list[str], memory_texts: list[str]) -> bool:
    if not any(token in query for token in _BACK_REFERENCE):
        return False
    known: set[str] = set()
    for item in (*memory_texts, *context_texts, text):
        known.update(memory_names(item))
    parsed = parse_query(query, known, context_texts, memory_texts)
    if parsed.reference_unresolved:
        return False
    names = set(parsed.subjects) - {"用户"}
    return any(name and name in text for name in names)


def _relevant_adopted(
    rows: list[dict[str, object]],
    query: str,
    context_texts: list[str] | None = None,
) -> list[dict[str, object]]:
    if not query:
        return rows[-8:]
    texts = context_texts or []
    facts = [str(row.get("fact") or "") for row in rows]
    return [row for row in rows if _focus_match(query, str(row.get("fact") or ""), texts, facts)][-8:]


def _decision_working_context(
    memory: dict[str, object] | None,
    query: str,
    turn_kind: str,
    *,
    current_local_time: str | None = None,
    context_texts: list[str] | None = None,
) -> dict[str, object] | None:
    if not memory:
        return None
    texts = context_texts or []
    summary = _working_summary(memory, query, texts) or {}
    states = memory.get("topic_states")
    state_rows = states if isinstance(states, list) else []
    current = summary.get("current_topic")
    if isinstance(current, str) and current and not topic_admission(state_rows, current).allowed:
        summary["current_topic"] = None
    limits = restriction_labels(states)
    if limits:
        summary["topic_limits"] = limits
    if state_rows:
        selected = [
            {"topic": row.get("summary"), "status": row.get("status")}
            for row in state_rows if isinstance(row, dict) and row.get("summary") not in limits and (
                _focus_match(query, str(row.get("summary") or ""), texts, texts)
                if _pending_answer(query)
                else row.get("status") == "active" or topic_related(query, str(row.get("summary") or ""))
            ) and topic_admission(state_rows, str(row.get("summary") or "")).allowed
        ][-5:]
        if selected:
            summary["topic_states"] = selected
    previous_day = _previous_calendar_day(memory, current_local_time)
    if previous_day:
        summary["time_hint"] = "previous_day"
    threads = memory.get("open_threads")
    if turn_kind != "proactive" and isinstance(threads, list) and query:
        selected_threads = [
            row["title"] for row in threads if isinstance(row, dict) and row.get("status") == "open"
            and isinstance(row.get("title"), str)
            and topic_admission(state_rows, row["title"]).allowed
            and _thread_relevant(row["title"], query, previous_day=previous_day, context_texts=texts)
        ][-5:]
        if selected_threads:
            summary["open_threads"] = selected_threads
    if not summary.get("summary") and not summary.get("current_topic"):
        summary.pop("summary", None)
        summary.pop("current_topic", None)
    return summary or None


def _previous_calendar_day(memory: dict[str, object], current_local_time: str | None) -> bool:
    if not current_local_time:
        return False
    try:
        local = datetime.fromisoformat(current_local_time)
    except ValueError:
        return False
    if local.tzinfo is None:
        return False
    latest: datetime | None = None
    rows = memory.get("topic_states")
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in ("last_user_engagement_at", "last_transition_at"):
            stamp = row.get(key)
            if not isinstance(stamp, str):
                continue
            try:
                moment = datetime.fromisoformat(stamp)
            except ValueError:
                continue
            if moment.tzinfo is None:
                continue
            if latest is None or moment > latest:
                latest = moment
    if latest is None:
        return False
    return earlier_local_day(latest, local)


def _thread_relevant(
    title: str,
    query: str,
    *,
    previous_day: bool,
    context_texts: list[str] | None = None,
) -> bool:
    if previous_day:
        return title in query or (semantic_key(title) != "" and semantic_key(title) in semantic_key(query))
    texts = context_texts or []
    return _focus_match(query, title, texts, texts)


def _working_summary(
    working_memory: dict[str, object] | None,
    query: str,
    context_texts: list[str] | None = None,
) -> dict[str, object] | None:
    if working_memory is None:
        return None
    summary = working_memory.get("summary")
    topic = working_memory.get("current_topic")
    summary_text = summary if isinstance(summary, str) else ""
    topic_text = topic if isinstance(topic, str) else ""
    texts = context_texts or []
    if query and not _focus_match(query, " ".join(part for part in (summary_text, topic_text) if part), texts, texts):
        return None
    if not summary_text and not topic_text:
        return None
    return {"summary": summary_text or None, "current_topic": topic_text or None}


def _proactive_context_block(
    *,
    turn_kind: str,
    proactive_context_mode: str | None,
    proactive_topic_candidates: list[dict[str, object]] | None,
    proactive_topic_selection: dict[str, object] | None,
    proactive_topic_previous_rejected: bool,
) -> dict[str, object]:
    if turn_kind != "proactive":
        return {}
    block: dict[str, object] = {
        "proactive_context_mode": proactive_context_mode or "independent",
        "proactive_topic_previous_rejected": proactive_topic_previous_rejected,
    }
    if proactive_topic_candidates:
        block["proactive_topic_candidates"] = proactive_topic_candidates
    if proactive_topic_selection:
        block["proactive_topic_selection"] = proactive_topic_selection
    return block


def _load_object(path: Path) -> dict[str, str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise ValueError("交流配置必须是非空对象")
    result: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
            raise ValueError("交流配置的每一项都要有文字")
        result[key] = value.strip()
    return result
