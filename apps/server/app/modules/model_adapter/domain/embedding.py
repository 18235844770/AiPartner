"""本地 Embedding。维度 1024。默认新配置使用 Qwen，已有 BGE-M3 配置继续用 BGE-M3。"""

from dataclasses import dataclass
from typing import Protocol

EMBEDDING_DIMENSIONS = 1024
BGE_M3_MODEL = "BAAI/bge-m3"
LOCAL_EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-0.6B-Q"
SUPPORTED_LOCAL_EMBEDDING_MODELS = frozenset({BGE_M3_MODEL, LOCAL_EMBEDDING_MODEL})


class TextEmbedder(Protocol):
    async def embed(self, model_name: str, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class EmbeddingResult:
    model_name: str
    vectors: list[list[float]]

