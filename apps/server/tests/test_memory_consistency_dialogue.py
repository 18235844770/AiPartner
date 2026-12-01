"""用真实决策和表达模型核对记忆不会被事后否定。没有密钥或数据库时跳过。"""

import uuid
from collections.abc import Awaitable, Callable

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.config.settings import get_settings
from app.main import create_app
from app.modules.memory.domain.enums import EmbeddingStatus
from app.modules.memory.services.memory_service import MemoryService
from app.modules.model_adapter.domain.embedding import BGE_M3_MODEL
from app.modules.model_adapter.services.local_embedder import FastEmbedBackend, _bge_m3_snapshot
from app.shared.database.session import dispose_engine, get_engine, get_session_factory

Reply = Callable[[str], Awaitable[str]]


@pytest.fixture
async def database_ready():
    await dispose_engine()
    try:
        async with get_engine().connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        await dispose_engine()
        pytest.skip(f"PostgreSQL 不可用，跳过对话回归: {exc}")
    try:
        yield
    finally:
        await dispose_engine()


async def _prepare(client: AsyncClient, facts: list[str]) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    user = await client.post("/api/users", json={"display_name": "记忆一致性"})
    assert user.status_code == 201, user.text
    user_id = uuid.UUID(user.json()["id"])
    companion = await client.post(f"/api/users/{user_id}/companions", json={"name": "一致性陪伴"})
    assert companion.status_code == 201, companion.text
    companion_id = uuid.UUID(companion.json()["id"])
    persona = await client.post(
        f"/api/users/{user_id}/companions/{companion_id}/persona",
        json={"mbti_type": "INFJ"},
    )
    assert persona.status_code == 201, persona.text
    state = await client.post(f"/api/users/{user_id}/companions/{companion_id}/state", json={})
    assert state.status_code == 201, state.text
    conversation = await client.post(
        f"/api/users/{user_id}/companions/{companion_id}/conversations",
        json={"title": "记忆一致性"},
    )
    assert conversation.status_code == 201, conversation.text
    conversation_id = uuid.UUID(conversation.json()["id"])
    created: list[uuid.UUID] = []
    for content in facts:
        saved = await client.post(
            f"/api/users/{user_id}/companions/{companion_id}/memories",
            json={
                "memory_type": "semantic",
                "memory_category": "fact",
                "memory_origin": "user_explicit",
                "content": content,
                "change_reason": "一致性回归",
            },
        )
        assert saved.status_code == 201, saved.text
        created.append(uuid.UUID(saved.json()["id"]))
    return user_id, companion_id, conversation_id


async def _activate(user_id: uuid.UUID, companion_id: uuid.UUID, *, expire_content: str | None = None) -> None:
    backend = FastEmbedBackend()
    memories = MemoryService()
    async with get_session_factory()() as session:
        async with session.begin():
            rows = await memories.list_memories(session, user_id, companion_id)
            vectors = await backend.embed(BGE_M3_MODEL, [version.content for _memory, version, _sources in rows])
            ids = [memory.id for memory, _version, _sources in rows]
            await session.execute(text("UPDATE memories SET status = 'active' WHERE id = ANY(:ids)"), {"ids": ids})
            if expire_content is not None:
                expired = [memory.id for memory, version, _sources in rows if version.content == expire_content]
                await session.execute(
                    text("UPDATE memories SET valid_until = '2020-01-01T00:00:00+00' WHERE id = ANY(:ids)"),
                    {"ids": expired},
                )
            for (memory, version, _sources), vector in zip(rows, vectors, strict=True):
                await memories.store_embedding(
                    session,
                    user_id,
                    companion_id,
                    memory.id,
                    version.id,
                    embedding_model=BGE_M3_MODEL,
                    status=EmbeddingStatus.COMPLETED,
                    embedding=vector,
                )


def _speaker(client: AsyncClient, user_id: uuid.UUID, companion_id: uuid.UUID, conversation_id: uuid.UUID) -> Reply:
    async def say(content: str) -> str:
        response = None
        for _attempt in range(2):
            response = await client.post(
                f"/api/users/{user_id}/companions/{companion_id}/conversations/{conversation_id}/turns",
                json={"content": content},
                timeout=120,
            )
            assert response.status_code == 200, response.text[:400]
            if "turn.failed" not in response.text:
                break
        assert response is not None and "turn.failed" not in response.text, response.text[:400]
        listed = await client.get(
            f"/api/users/{user_id}/companions/{companion_id}/conversations/{conversation_id}/messages"
        )
        assert listed.status_code == 200, listed.text
        messages = listed.json()
        last_user = max(index for index, item in enumerate(messages) if item["content"] == content)
        reply = "".join(
            item["content"] for item in messages[last_user + 1 :] if item["sender_type"] == "companion"
        )
        assert reply, messages
        return reply

    return say


@pytest.mark.asyncio
async def test_expression_keeps_facts_it_already_used(database_ready: None) -> None:
    if not get_settings().deepseek_api_key:
        pytest.skip("没有 DeepSeek 密钥，跳过真实模型回归")
    if _bge_m3_snapshot() is None:
        pytest.skip("本地没有 BGE-M3 权重")
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        user_id, companion_id, conversation_id = await _prepare(
            client,
            [
                "用户家的猫叫核桃",
                "今天下午核桃一直趴在窗台上看云",
                "用户今天下午看了会儿云，没干别的事",
                "用户觉得恐怖片最有意思",
                "用户觉得科幻片也很有意思",
            ],
        )
        await _activate(user_id, companion_id)
        say = _speaker(client, user_id, companion_id, conversation_id)
        name = await say("我家猫叫什么名字")
        afternoon = await say("它今天下午在干什么")
        movies = await say("我以前说过喜欢什么电影")
        car = await say("我家的车是什么颜色")
        subject = await say("核桃下午在干什么")

        corrected_user, corrected_companion, corrected_conversation = await _prepare(
            client,
            ["用户家的猫叫核桃", "用户家的猫叫胡桃"],
        )
        await _activate(corrected_user, corrected_companion, expire_content="用户家的猫叫核桃")
        corrected = await _speaker(client, corrected_user, corrected_companion, corrected_conversation)("我家猫叫什么")

    assert "核桃" in name, name
    assert "窗台" in afternoon or "看云" in afternoon, afternoon
    assert "你趴在窗台" not in afternoon, afternoon
    assert "恐怖" in movies, movies
    assert "没有依据" not in movies, movies
    assert "没有依据" not in car, car
    assert "核桃" not in car and "恐怖" not in car, car
    assert not any(color in car for color in ("红色", "蓝色", "白色", "黑色", "银色", "灰色")), car
    assert any(word in car for word in ("不知道", "不清楚", "不记得", "没有", "对不上", "没听", "没提")), car
    assert "窗台" in subject, subject
    assert "你趴在窗台" not in subject and "你在窗台" not in subject, subject
    assert "胡桃" in corrected, corrected
    assert "叫核桃" not in corrected, corrected
