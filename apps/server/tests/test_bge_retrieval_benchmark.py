"""用本地 BGE-M3 跑固定的 100 组检索。没有权重时跳过。"""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import create_app
from app.modules.memory.domain.enums import EmbeddingStatus
from app.modules.memory.services.memory_service import MemoryService
from app.modules.memory.services.retrieval import MemoryRetrievalService
from app.modules.model_adapter.domain.embedding import BGE_M3_MODEL, EmbeddingResult
from app.modules.model_adapter.services.local_embedder import FastEmbedBackend, _bge_m3_snapshot
from app.shared.database.session import dispose_engine, get_engine, get_session_factory
from tests.retrieval_benchmark_cases import CASES, CORPUS


class _Bge:
    def __init__(self) -> None:
        self.backend = FastEmbedBackend()

    async def embed(self, task: object, texts: list[str], scope: object) -> EmbeddingResult:
        del task, scope
        vectors = await self.backend.embed(BGE_M3_MODEL, texts)
        return EmbeddingResult(model_name=BGE_M3_MODEL, vectors=vectors)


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


def _metrics(rows: list[dict[str, object]]) -> dict[str, float]:
    def rate(hits: int, total: int) -> float:
        return 1.0 if total == 0 else hits / total

    top1_hits = recall_hits = subject_hits = empty_hits = 0
    top1_total = recall_total = subject_total = empty_total = 0
    compound_hits = compound_total = 0
    irrelevant = returned = extra = 0
    for row in rows:
        kind = str(row["kind"])
        found = list(row["found"])
        recall = list(row["recall"])
        forbid = list(row["forbid"])
        top1 = row["top1"]
        if kind == "none" or not recall:
            empty_total += 1
            empty_hits += int(found == [])
        else:
            top1_total += 1
            if top1 is None:
                top1_hits += int(bool(found) and found[0] in recall)
            else:
                top1_hits += int(bool(found) and found[0] == top1)
            recall_total += 1
            recall_hits += int(all(item in found[:3] for item in recall))
        if forbid:
            subject_total += 1
            subject_hits += int(all(item not in found for item in forbid))
        if kind == "compound":
            compound_total += 1
            compound_hits += int(all(item in found[:3] for item in recall))
        irrelevant += sum(1 for item in found if item in forbid)
        returned += len(found)
        extra += sum(1 for item in found if item not in set(recall) and item not in forbid)
    return {
        "top1": rate(top1_hits, top1_total),
        "recall3": rate(recall_hits, recall_total),
        "subject_ok": rate(subject_hits, subject_total),
        "empty_ok": rate(empty_hits, empty_total),
        "compound": rate(compound_hits, compound_total),
        "irrelevant": 0.0 if returned == 0 else irrelevant / returned,
        "extra": 0.0 if returned == 0 else extra / returned,
        "cases": float(len(rows)),
    }


@pytest.mark.asyncio
async def test_bge_benchmark_ranks_the_fixed_cases(database_ready: None) -> None:
    assert len(CASES) == 100
    assert len({item["kind"] for item in CASES}) == 9
    if _bge_m3_snapshot() is None:
        pytest.skip("本地没有 BGE-M3 权重")
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        user = await client.post("/api/users", json={"display_name": "检索基准"})
        user_id = uuid.UUID(user.json()["id"])
        companion = await client.post(f"/api/users/{user_id}/companions", json={"name": "检索基准陪伴"})
        companion_id = uuid.UUID(companion.json()["id"])
        created: dict[str, str] = {}
        for key, content in CORPUS.items():
            response = await client.post(
                f"/api/users/{user_id}/companions/{companion_id}/memories",
                json={
                    "memory_type": "semantic",
                    "memory_category": "fact",
                    "memory_origin": "user_explicit",
                    "content": content,
                    "change_reason": "检索基准",
                },
            )
            assert response.status_code == 201, response.text
            created[key] = response.json()["id"]
    async with get_engine().begin() as connection:
        await connection.execute(
            text("UPDATE memories SET status = 'active' WHERE id = ANY(:ids)"),
            {"ids": list(created.values())},
        )
    embedder = _Bge()
    memories = MemoryService()
    rows: list[dict[str, object]] = []
    async with get_session_factory()() as session:
        async with session.begin():
            stored = await memories.list_memories(session, user_id, companion_id)
            vectors = await embedder.embed(None, [version.content for _memory, version, _sources in stored], None)
            for (memory, version, _sources), vector in zip(stored, vectors.vectors, strict=True):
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
        service = MemoryRetrievalService(embedder=embedder)
        by_content = {content: key for key, content in CORPUS.items()}
        for case in CASES:
            async with session.begin():
                found = await service.retrieve(
                    session,
                    user_id,
                    companion_id,
                    str(case["query"]),
                    context_texts=list(case["context"]),
                )
            keys = [by_content[str(item["content"])] for item in found]
            rows.append({**case, "found": keys})
    metrics = _metrics(rows)
    failed = [
        f"{row['kind']} | {row['query']} | top1={row['top1']} | got={row['found'][:4]}"
        for row in rows
        if (row["recall"] and not all(item in list(row["found"])[:3] for item in row["recall"]))
        or (row["top1"] is not None and (not row["found"] or row["found"][0] != row["top1"]))
        or any(item in row["found"] for item in row["forbid"])
        or ((not row["recall"]) and row["found"])
    ]
    assert metrics["cases"] == 100
    assert not failed, "\n".join(failed[:30]) + "\n" + str(metrics)
    assert metrics["top1"] >= 0.90
    assert metrics["recall3"] >= 0.95
    assert metrics["subject_ok"] >= 0.99
    assert metrics["empty_ok"] >= 0.95
    assert metrics["compound"] >= 0.90
    assert metrics["irrelevant"] <= 0.03
