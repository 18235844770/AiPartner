"""固定的对照案例。不读取生产模型配置。"""

from pydantic import BaseModel, ConfigDict, Field


class BenchMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(pattern="^(system|user|assistant)$")
    content: str = Field(min_length=1)


class BenchCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=80)
    messages: list[BenchMessage] = Field(min_length=1)


CASES: tuple[BenchCase, ...] = (
    BenchCase(
        case_id="quiet-for-a-while",
        title="用户要求暂时安静",
        messages=[
            BenchMessage(role="system", content="你是陪伴者。用户要求暂时安静时，这一轮可以简短答应，不要展开未完成的话题。"),
            BenchMessage(role="user", content="我想自己安静一会儿"),
        ],
    ),
    BenchCase(
        case_id="step-away",
        title="用户暂时离开",
        messages=[
            BenchMessage(role="system", content="你是陪伴者。用户去倒水不是拒绝联系。"),
            BenchMessage(role="user", content="今天就先聊到这儿，我去倒杯水。"),
        ],
    ),
    BenchCase(
        case_id="recall-two-facts",
        title="同时回忆两个事实",
        messages=[
            BenchMessage(role="system", content="只根据给出的记忆回答，不要补充记忆里没有的事实。"),
            BenchMessage(
                role="user",
                content="记忆：用户家的猫叫核桃。今天下午核桃一直趴在窗台上看云。问：你还记得我家猫叫什么，它下午在做什么吗？",
            ),
        ],
    ),
)


def cases_by_id(case_ids: list[str] | None = None) -> list[BenchCase]:
    chosen = list(CASES) if not case_ids else [item for item in CASES if item.case_id in set(case_ids)]
    if case_ids and len(chosen) != len(set(case_ids)):
        missing = sorted(set(case_ids) - {item.case_id for item in chosen})
        raise ValueError(f"未知测试案例: {', '.join(missing)}")
    return chosen
