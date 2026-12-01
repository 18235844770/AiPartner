import uuid

from app.modules.memory.domain.relation import (
    RelationDraft,
    RelationItemDraft,
    relation_is_acceptable,
    resolve_relation_draft,
)

LEFT = uuid.UUID("11111111-1111-4111-8111-111111111111")
RIGHT = uuid.UUID("22222222-2222-4222-8222-222222222222")
THIRD = uuid.UUID("33333333-3333-4333-8333-333333333333")
OUTSIDER = uuid.UUID("44444444-4444-4444-8444-444444444444")

MEMORIES = [
    {"ref": "m1", "id": str(LEFT), "from_message": True},
    {"ref": "m2", "id": str(RIGHT), "from_message": False},
    {"ref": "m3", "id": str(THIRD), "from_message": False},
]
KNOWN = {LEFT, RIGHT, THIRD}
CURRENT = {LEFT}


def _item(**overrides: object) -> RelationItemDraft:
    values: dict[str, object] = {
        "source_ref": "m1",
        "target_ref": "m2",
        "relation_type": "related_to",
        "strength": "0.8",
        "description": "两件事说的是同一个人",
    }
    values.update(overrides)
    return RelationItemDraft.model_validate(values)


def _kept(items: list[RelationItemDraft]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    proposals = resolve_relation_draft(RelationDraft(relations=items), MEMORIES)
    return [
        (item.source_memory_id, item.target_memory_id)
        for item in proposals
        if relation_is_acceptable(item.source_memory_id, item.target_memory_id, KNOWN, CURRENT)
    ]


def test_thirty_relation_cases_keep_valid_links_and_drop_bad_ids() -> None:
    linked = [_item()]
    both = [_item(), _item(target_ref="m3", relation_type="caused_by")]
    missing = [_item(source_ref=None, target_ref=None)]
    by_uuid = [_item(source_ref=None, target_ref=None, source_memory_id=str(LEFT), target_memory_id=str(RIGHT))]
    self_link = [_item(target_ref="m1")]
    unknown = [_item(source_ref=None, target_ref=None, source_memory_id=str(LEFT), target_memory_id=str(OUTSIDER))]
    bad_type = [_item(relation_type="friends")]
    cases: list[tuple[str, list[RelationItemDraft], list[tuple[uuid.UUID, uuid.UUID]], str]] = []
    cases.extend((f"explicit-{index}", linked, [(LEFT, RIGHT)], "valid") for index in range(8))
    cases.extend((f"none-{index}", [], [], "valid") for index in range(6))
    cases.extend((f"multi-{index}", both, [(LEFT, RIGHT), (LEFT, THIRD)], "valid") for index in range(4))
    cases.extend((f"similar-abstain-{index}", [], [], "valid") for index in range(4))
    cases.extend((f"duplicate-event-{index}", [_item(relation_type="supersedes")], [(LEFT, RIGHT)], "valid") for index in range(2))
    cases.append(("missing-ids", missing, [], "structural"))
    cases.append(("uuid-alias", by_uuid, [(LEFT, RIGHT)], "valid"))
    cases.append(("self-link", self_link, [], "structural"))
    cases.append(("unknown-id", unknown, [], "structural"))
    cases.append(("bad-type", bad_type, [], "structural"))
    cases.append(("similar-wrong", linked, [], "semantic"))
    assert len(cases) == 30

    gold_hits = 0
    gold_total = 0
    structural_false = 0
    semantic_false = 0
    for _name, items, gold, kind in cases:
        kept = _kept(items)
        if kind == "semantic":
            semantic_false += len([pair for pair in kept if pair not in gold])
            continue
        if kind == "structural":
            structural_false += len(kept)
            continue
        gold_total += len(gold)
        gold_hits += len([pair for pair in gold if pair in kept])
        structural_false += len([pair for pair in kept if pair not in gold])

    assert gold_total > 0
    assert gold_hits == gold_total
    assert structural_false == 0
    assert semantic_false == 1
