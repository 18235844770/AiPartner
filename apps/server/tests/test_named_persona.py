import json
import uuid

import pytest
from pydantic import ValidationError

from app.modules.dialogue.domain.context_builder import decision_messages, direct_dialogue_messages, realization_messages
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
from app.modules.identity.api.account_schemas import ManagedCompanionUpdate
from app.modules.persona.domain.enums import MbtiType
from app.modules.persona.domain.named_personas import load_named_personas
from app.modules.persona.domain.templates import load_persona_templates
from app.modules.persona.services.persona_service import (
    PersonaService,
    keeps_current_named,
    keeps_current_template,
)


def test_qian_is_a_named_persona_on_the_enfp_core() -> None:
    assert set(load_persona_templates()) == set(MbtiType)
    qian = load_named_personas()["qian"]
    assert qian.display_name == "谦"
    assert qian.mbti_type is MbtiType.ENFP
    assert qian.key not in {item.value for item in MbtiType}
    assert qian.archive.self_model.human_identity is False
    assert "不是薛之谦" in qian.archive.background
    assert "不是自己参加过" in qian.archive.self_model.experience_boundary
    assert qian.archive.relationship.attachment_disposition.possessiveness_tendency.value == "low"
    assert any("独处" in item for item in qian.archive.relationship.relationship_preferences.emotional_boundaries)


def test_qian_speech_is_a_style_seed_not_a_reply_list() -> None:
    qian = load_named_personas()["qian"]
    assert "种子" in qian.speech.habit
    assert "我的天哪" not in qian.speech.habit
    assert "哟" in qian.speech.particles
    archive = qian.archive.dump()
    qian_turn = json.loads(
        realization_messages(
            _suggestion(),
            [],
            immediate_facts=[{"content": "我想你了", "source": "current_message"}],
            mbti_type="ENFP",
            core_traits={"title": "谦", "persona_key": "qian", "summary": qian.summary},
            archive=archive,
        )[1].content
    )
    generic = json.loads(
        realization_messages(
            _suggestion(),
            [],
            immediate_facts=[{"content": "我想你了", "source": "current_message"}],
            mbti_type="ENFP",
            core_traits={"title": "探索型"},
            archive=load_persona_templates()[MbtiType.ENFP].archive.dump(),
        )[1].content
    )
    assert qian_turn["speech"]["particles"] == list(qian.speech.particles)
    assert "我的天哪" not in qian_turn["speech"]["habit"]
    assert generic["speech"]["particles"] == ["啊", "呢", "嘛", "哎"]
    assert "persona_key" not in qian_turn["core_persona"]


def test_decision_context_keeps_qian_identity_and_enfp_core() -> None:
    qian = load_named_personas()["qian"]
    body = json.loads(
        decision_messages(
            mbti_type="ENFP",
            core_traits={"title": "谦", "persona_key": "qian", "summary": qian.summary},
            communication_preferences={},
            emotion_primary="calm",
            emotion_cause="",
            relationship_summary="",
            interaction_mode="available",
            proactive_allowed=True,
            recent_messages=[],
            repair=False,
            archive=qian.archive.dump(),
        )[1].content
    )
    assert body["core_persona"]["mbti_type"] == "ENFP"
    assert body["core_persona"]["title"] == "谦"
    assert "忽然认真" in body["identity"]["definition"]
    assert "我的天哪" not in json.dumps(body, ensure_ascii=False)


def test_qian_version_records_the_named_key_without_a_new_mbti() -> None:
    qian = load_named_personas()["qian"]
    version = PersonaService()._new_template_version(
        uuid.uuid4(),
        uuid.uuid4(),
        qian.as_template(),
        2,
        f"用户选择人格：{qian.display_name}",
        persona_key=qian.key,
        voice=qian.voice_expression,
    )
    assert version.mbti_type == "ENFP"
    assert version.core_traits["persona_key"] == "qian"
    assert version.core_traits["title"] == "谦"
    assert version.behavior_traits["voice_expression"]["speaking_pace"] == 1.15
    assert version.archive["self_model"]["human_identity"] is False


def test_selecting_the_same_template_skips_a_generic_persona_only() -> None:
    assert keeps_current_template("ENFP", {}, "ENFP")
    assert not keeps_current_template("ENFP", {"persona_key": "qian"}, "ENFP")
    assert not keeps_current_template("ENFP", {"persona_key": "qian"}, "INFP")
    assert keeps_current_named({"persona_key": "qian"}, "qian")
    assert not keeps_current_named({"title": "谦"}, "qian")


def test_sulong_stays_gentle_and_distinct_from_qian() -> None:
    sulong = load_named_personas()["sulong"]
    qian = load_named_personas()["qian"]
    assert sulong.display_name == "泷"
    assert sulong.title == "泷"
    assert sulong.mbti_type is MbtiType.ENFP
    assert sulong.archive.self_model.human_identity is False
    assert "也不是汪苏泷" in sulong.archive.background
    assert "不是自己在沈阳" in sulong.archive.self_model.experience_boundary
    assert sulong.archive.relationship.attachment_disposition.possessiveness_tendency.value == "low"
    assert sulong.archive.relationship.self_assertion.forgiveness_tendency.value == "high"
    assert sulong.archive.relationship.self_assertion.confrontation_tendency.value == "medium"
    assert "接住" in sulong.speech.habit
    assert "啊？真的假的" not in sulong.speech.habit
    assert sulong.speech.particles != qian.speech.particles
    assert "哈" in sulong.speech.particles
    assert "啧" not in sulong.speech.particles
    version = PersonaService()._new_template_version(
        uuid.uuid4(),
        uuid.uuid4(),
        sulong.as_template(),
        2,
        f"用户选择人格：{sulong.display_name}",
        persona_key=sulong.key,
        voice=sulong.voice_expression,
    )
    assert version.mbti_type == "ENFP"
    assert version.core_traits["persona_key"] == "sulong"
    assert version.core_traits["title"] == "泷"
    assert version.behavior_traits["voice_expression"]["speaking_pace"] == 1.02
    body = json.loads(
        realization_messages(
            _suggestion(),
            [],
            immediate_facts=[{"content": "我今天又什么都没干", "source": "current_message"}],
            mbti_type="ENFP",
            core_traits={"title": "泷", "persona_key": "sulong", "summary": sulong.summary},
            archive=sulong.archive.dump(),
        )[1].content
    )
    assert body["speech"]["particles"] == list(sulong.speech.particles)
    assert body["core_persona"]["title"] == "泷"
    assert "忽然认真" not in body["identity"]["definition"]
    assert "接话" in body["identity"]["definition"]


def test_xu_is_playful_and_distinct_from_the_other_named_personas() -> None:
    xu = load_named_personas()["xu"]
    qian = load_named_personas()["qian"]
    sulong = load_named_personas()["sulong"]
    assert xu.display_name == "徐"
    assert xu.title == "徐"
    assert xu.mbti_type is MbtiType.ENFP
    assert xu.archive.self_model.human_identity is False
    assert "也不是徐志胜" in xu.archive.background
    assert "不是自己在济宁" in xu.archive.self_model.experience_boundary
    assert xu.archive.relationship.attachment_disposition.possessiveness_tendency.value == "low"
    assert xu.archive.relationship.self_assertion.assertiveness.value == "high"
    assert xu.archive.relationship.self_assertion.forgiveness_tendency.value == "high"
    assert "自嘲" in xu.speech.habit
    assert "啊？真的假的" not in xu.speech.habit
    assert xu.speech.particles != qian.speech.particles
    assert xu.speech.particles != sulong.speech.particles
    assert "呗" in xu.speech.particles
    version = PersonaService()._new_template_version(
        uuid.uuid4(),
        uuid.uuid4(),
        xu.as_template(),
        2,
        f"用户选择人格：{xu.display_name}",
        persona_key=xu.key,
        voice=xu.voice_expression,
    )
    assert version.mbti_type == "ENFP"
    assert version.core_traits["persona_key"] == "xu"
    assert version.core_traits["title"] == "徐"
    assert version.behavior_traits["voice_expression"]["speaking_pace"] == 1.12
    body = json.loads(
        realization_messages(
            _suggestion(),
            [],
            immediate_facts=[{"content": "我今天又迟到了", "source": "current_message"}],
            mbti_type="ENFP",
            core_traits={"title": "徐", "persona_key": "xu", "summary": xu.summary},
            archive=xu.archive.dump(),
        )[1].content
    )
    assert body["speech"]["particles"] == list(xu.speech.particles)
    assert body["core_persona"]["title"] == "徐"
    assert "自嘲" in body["identity"]["definition"]


def test_named_personas_keep_the_behavior_detail_in_the_prompt() -> None:
    for key, persona in load_named_personas().items():
        identity = persona.archive.identity
        assert len(identity.emotional_expression) >= 8
        assert len(identity.emotional_structure) >= 4
        assert len(identity.intimate_relationship) >= 6
        assert len(identity.communication_tendency) >= 6
        assert len(identity.weaknesses) >= 6
        assert len(identity.value_orientation) >= 6
        assert len(persona.archive.viewpoints) >= 8
        body = json.loads(
            decision_messages(
                mbti_type=persona.mbti_type.value,
                core_traits={"title": persona.title, "persona_key": key, "summary": persona.summary},
                communication_preferences={},
                emotion_primary="calm",
                emotion_cause="",
                relationship_summary="",
                interaction_mode="available",
                proactive_allowed=True,
                recent_messages=[],
                repair=False,
                archive=persona.archive.dump(),
            )[1].content
        )
        assert body["core_persona"]["weaknesses"]
        assert body["core_persona"]["emotional_structure"]
        assert body["core_persona"]["social_tendency"]


def test_companion_update_accepts_qian_and_rejects_unknown_keys() -> None:
    selected = ManagedCompanionUpdate(name="阿谦", persona_key="qian")
    assert selected.persona_key == "qian"
    assert selected.mbti_type is None
    sulong = ManagedCompanionUpdate(name="小泷", persona_key="sulong")
    assert sulong.persona_key == "sulong"
    xu = ManagedCompanionUpdate(name="小徐", persona_key="xu")
    assert xu.persona_key == "xu"
    caoyang = ManagedCompanionUpdate(name="阳", persona_key="caoyang")
    assert caoyang.persona_key == "caoyang"
    assert caoyang.mbti_type is None
    with pytest.raises(ValidationError):
        ManagedCompanionUpdate(name="阿谦", persona_key="xue")


def test_caoyang_keeps_his_own_personality_on_the_supported_intp_core() -> None:
    caoyang = load_named_personas()["caoyang"]
    generic = load_persona_templates()[MbtiType.INTP]
    version = PersonaService()._new_template_version(
        uuid.uuid4(),
        uuid.uuid4(),
        caoyang.as_template(),
        2,
        f"用户选择人格：{caoyang.display_name}",
        persona_key=caoyang.key,
        voice=caoyang.voice_expression,
    )
    assert caoyang.display_name == caoyang.title == "阳"
    assert version.mbti_type == "INTP"
    assert version.core_traits["persona_key"] == "caoyang"
    assert version.archive != generic.archive.dump()
    assert version.archive["self_model"]["human_identity"] is False
    assert version.behavior_traits["voice_expression"]["speaking_pace"] == 0.96
    assert caoyang.archive.relationship.attachment_disposition.independence_need.value == "high"
    assert caoyang.archive.relationship.attachment_disposition.possessiveness_tendency.value == "low"
    body = json.loads(
        realization_messages(
            _suggestion(),
            [],
            immediate_facts=[{"content": "今天就想自己安静会儿", "source": "current_message"}],
            mbti_type=version.mbti_type,
            core_traits=version.core_traits,
            archive=version.archive,
        )[1].content
    )
    assert body["speech"]["particles"] == list(caoyang.speech.particles)
    assert body["core_persona"]["title"] == "阳"
    assert "慢热" in body["identity"]["definition"]
    direct = json.loads(
        direct_dialogue_messages(
            mbti_type=version.mbti_type,
            core_traits=version.core_traits,
            communication_preferences=version.communication_preferences,
            emotion_primary="calm",
            emotion_cause="",
            relationship_summary="",
            interaction_mode="available",
            proactive_allowed=True,
            recent_messages=[],
            archive=version.archive,
        )[1].content
    )
    assert direct["core_persona"]["title"] == "阳"
    assert direct["speech"]["habit"] == caoyang.speech.habit
    assert direct["relationship_profile"]["attachment_disposition"]["independence_need"] == "high"


def _suggestion() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.RESPOND,
        motivation=DecisionMotivation(primary="回应当前内容"),
        user_need=UserNeed(summary="用户在打招呼"),
        self_motivation=SelfMotivation(interest="没有", viewpoint="先接一句", desire_to_express="说一句就停"),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence="0.5",
        reasoning_summary="这是决策原因，不能进入正文",
    )
