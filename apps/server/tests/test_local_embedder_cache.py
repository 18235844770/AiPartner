"""FASTEMBED_CACHE_PATH 必须被本地 Embedding 加载逻辑使用。"""

import os
from pathlib import Path

import pytest

from app.modules.model_adapter.services import local_embedder


def test_resolve_embedding_cache_dir_honors_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "embed"))
    local_embedder._load_model.cache_clear()
    try:
        resolved = local_embedder.resolve_embedding_cache_dir()
        assert resolved == (tmp_path / "embed").resolve()
        assert resolved.is_dir()
    finally:
        monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
        local_embedder._load_model.cache_clear()