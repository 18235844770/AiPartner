"""用本地 BGE-M3 走完整检索。没有权重时跳过，不改生产配置。"""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import create_app
from app.modules.memory.domain.enums import EmbeddingStatus
from app.modules.memory.services.memory_service import MemoryService
from app.modules.memory.services.retrieval import MemoryRetrievalService
from app.modules.model_adapter.domain.embedding import BGE_M3_MODEL, EmbeddingResult
from app.modules.model_adapter.domain.errors import ModelAdapterError
from app.modules.model_adapter.services.local_embedder import FastEmbedBackend, _bge_m3_snapshot
from app.shared.database.session import dispose_engine, get_engine, get_session_factory

FACTS = [
    "用户家的猫叫核桃",
    "今天下午核桃一直趴在窗台上看云",
    "核桃比以前更黏人，用户一坐下它就过来",
    "用户今天在家躺了一天，感到有点累",
    "用户今天下午看了会儿云，没干别的事",
    "用户觉得恐怖片最有意思",
]
NAME = FACTS[0]
WINDOW = FACTS[1]
HORROR = FACTS[5]
COMPOUND = "你还记得我家猫叫什么，它下午在做什么吗？"


class _Bge:
    def __init__(self) -> None:
        self.backend = FastEmbedBackend()

    async def embed(self, task: object, texts: list[str], scope: object) -> EmbeddingResult:
        del task, scope
        vectors = await self.backend.embed(BGE_M3_MODEL, texts)
        return EmbeddingResult(model_name=BGE_M3_MODEL, vectors=vectors)


class _Broken:
    async def embed(self, task: object, texts: list[str], scope: object) -> EmbeddingResult:
        del task, texts, scope
        raise ModelAdapterError("向量不可用")


@pytest.fixture
async def database_ready():
    await dispose_engine()
    try:
        async with get_engine().connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        await dispose_engine()
        pytest.skip(f"PostgreSQL 不可用，跳过集成测试: {exc}")
    try:
        yield
    finally:
        await dispose_engine()


def _contents(rows: list[dict[str, object]]) -> list[str]:
    return [str(item["content"]) for item in rows]


@pytest.mark.asyncio
async def test_bge_retrieval_recalls_both_cat_facts(database_ready: None) -> None:
    if _bge_m3_snapshot() is None:
        pytest.skip("本地没有 BGE-M3 权重")
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        user = await client.post("/api/users", json={"display_name": "检索质量"})
        user_id = uuid.UUID(user.json()["id"])
        companion = await client.post(f"/api/users/{user_id}/companions", json={"name": "检索陪伴"})
        companion_id = uuid.UUID(companion.json()["id"])
        created_conversation = await client.post(
            f"/api/users/{user_id}/companions/{companion_id}/conversations",
            json={"title": "检索会话"},
        )
        assert created_conversation.status_code == 201
        for content in FACTS:
            created = await client.post(
                f"/api/users/{user_id}/companions/{companion_id}/memories",
                json={
                    "memory_type": "semantic",
                    "memory_category": "fact",
                    "memory_origin": "user_explicit",
                    "content": content,
                    "change_reason": "检索测试",
                },
            )
            assert created.status_code == 201, created.text
    embedder = _Bge()
    memories = MemoryService()
    async with get_session_factory()() as session:
        async with session.begin():
            rows = await memories.list_memories(session, user_id, companion_id)
            vectors = await embedder.embed(None, [version.content for _memory, version, _sources in rows], None)
            for (memory, version, _sources), vector in zip(rows, vectors.vectors, strict=True):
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
        async with session.begin():
            service = MemoryRetrievalService(embedder=embedder)
            single = _contents(await service.retrieve(session, user_id, companion_id, "我家猫叫什么名字"))
            compound = _contents(await service.retrieve(session, user_id, companion_id, COMPOUND))
            afternoon = _contents(await service.retrieve(session, user_id, companion_id, "核桃下午在干什么"))
            similar = _contents(await service.retrieve(session, user_id, companion_id, "它趴着看外面"))
            keyword_only = MemoryRetrievalService(embedder=_Broken())
            keywords = _contents(await keyword_only.retrieve(session, user_id, companion_id, "它趴着看外面"))
    assert single[0] == NAME
    assert NAME in compound[:3]
    assert WINDOW in compound[:3]
    assert HORROR not in compound
    assert afternoon[0] == WINDOW
    assert all("看了会儿云" not in item for item in afternoon)
    assert WINDOW in similar
    assert WINDOW not in keywords
