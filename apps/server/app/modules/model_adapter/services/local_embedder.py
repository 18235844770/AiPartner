"""Load the supported local model once per process, on demand."""

import asyncio
import os
from functools import lru_cache
from pathlib import Path
from threading import Lock

from app.config.settings import get_settings
from app.modules.model_adapter.domain.embedding import (
    BGE_M3_MODEL,
    EMBEDDING_DIMENSIONS,
    SUPPORTED_LOCAL_EMBEDDING_MODELS,
)
from app.modules.model_adapter.domain.errors import ModelAdapterError, ModelCapabilityError, ModelOutputError


_load_lock = Lock()


def resolve_embedding_cache_dir() -> Path:
    """本地 Embedding 权重目录：优先 FASTEMBED_CACHE_PATH / 配置，其次服务内 .cache。"""
    env_path = os.environ.get("FASTEMBED_CACHE_PATH", "").strip()
    if env_path:
        path = Path(env_path)
    else:
        configured = get_settings().fastembed_cache_path
        if configured is not None:
            path = configured
        else:
            path = Path(__file__).resolve().parents[4] / ".cache" / "fastembed"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _embedding_cache_dir() -> Path:
    return resolve_embedding_cache_dir()


def _bge_m3_snapshot() -> Path | None:
    """已下好的官方 ONNX 目录。文件齐全时不再访问模型仓库。"""
    path = _embedding_cache_dir() / "BAAI" / "bge-m3"
    required = (
        path / "tokenizer.json",
        path / "tokenizer_config.json",
        path / "onnx" / "model.onnx",
        path / "onnx" / "model.onnx_data",
    )
    weights = path / "onnx" / "model.onnx_data"
    if not all(item.is_file() for item in required):
        return None
    if weights.stat().st_size < 2_000_000_000:
        return None
    return path


def _register_bge_m3() -> None:
    """fastembed 目录不含 BGE-M3。官方 ONNX 直接输出已池化的 sentence_embedding。"""
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    known = {str(item["model"]).lower() for item in TextEmbedding.list_supported_models()}
    if BGE_M3_MODEL.lower() in known:
        return
    TextEmbedding.add_custom_model(
        model=BGE_M3_MODEL,
        pooling=PoolingType.DISABLED,
        normalization=True,
        sources=ModelSource(hf=BGE_M3_MODEL),
        dim=EMBEDDING_DIMENSIONS,
        model_file="onnx/model.onnx",
        description="BAAI/bge-m3 dense ONNX, 1024 dimensions.",
        license="mit",
        size_in_gb=2.27,
        additional_files=["onnx/model.onnx_data"],
        output_name="sentence_embedding",
    )


@lru_cache(maxsize=4)
def _load_model(model_name: str):
    from fastembed import TextEmbedding

    _register_bge_m3()
    snapshot = _bge_m3_snapshot() if model_name == BGE_M3_MODEL else None
    return TextEmbedding(
        model_name=model_name,
        threads=2,
        cache_dir=str(_embedding_cache_dir()),
        specific_model_path=str(snapshot) if snapshot is not None else None,
    )


class FastEmbedBackend:

    async def embed(self, model_name: str, texts: list[str]) -> list[list[float]]:
        if model_name not in SUPPORTED_LOCAL_EMBEDDING_MODELS:
            supported = "、".join(sorted(SUPPORTED_LOCAL_EMBEDDING_MODELS))
            raise ModelCapabilityError(f"当前本地 Embedding 不支持 {model_name}，可加载的模型是 {supported}")
        return await asyncio.to_thread(self._embed, model_name, texts)

    def _embed(self, model_name: str, texts: list[str]) -> list[list[float]]:
        try:
            with _load_lock:
                model = _load_model(model_name)
            rows = [[float(item) for item in vector] for vector in model.embed(texts)]
        except Exception as exc:
            raise ModelAdapterError("本地向量模型暂不可用") from exc
        if len(rows) != len(texts) or any(len(vector) != EMBEDDING_DIMENSIONS for vector in rows):
            raise ModelOutputError("向量维度不正确")
        return rows
