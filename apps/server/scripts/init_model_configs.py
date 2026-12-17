"""List model tasks or initialize the defaults for a beta installation."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

_SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVER_ROOT))

from app.modules.infrastructure.domain.enums import CONFIG_TASK_TYPES, ModelConfigKey
from app.config.settings import get_settings
from app.modules.infrastructure.api.schemas import AddModelConfigVersionRequest, CreateModelConfigRequest
from app.modules.infrastructure.services.model_config_service import ModelConfigService
from app.modules.model_adapter.domain.embedding import LOCAL_EMBEDDING_MODEL
from app.modules.model_adapter.domain.errors import ModelAdapterError, ModelHttpError
from app.modules.model_adapter.services.deepseek_client import DeepSeekHttpClient
from app.modules.model_adapter.services.model_adapter import CHATANYWHERE_BASE_URL
from app.shared.database.session import dispose_engine, get_session_factory
from app.shared.exceptions.errors import ConflictError


async def init_beta() -> None:
    settings = get_settings()
    chatanywhere_model = settings.chatanywhere_model.strip()
    if not chatanywhere_model and not settings.deepseek_api_key.strip():
        raise SystemExit("DEEPSEEK_API_KEY or CHATANYWHERE_MODEL is required for beta deployment")
    models = {
        ModelConfigKey.DECISION: os.getenv("DEEPSEEK_DECISION_MODEL", "deepseek-v4-pro"),
        ModelConfigKey.CONVERSATION: os.getenv("DEEPSEEK_CONVERSATION_MODEL", "deepseek-flash"),
        ModelConfigKey.MEMORY: os.getenv("DEEPSEEK_MEMORY_MODEL", "deepseek-flash"),
    }
    service = ModelConfigService()
    try:
        if chatanywhere_model:
            await activate_chatanywhere_text()
            models.clear()
        elif settings.chatanywhere_decision_model.strip():
            await activate_chatanywhere_decision()
            del models[ModelConfigKey.DECISION]
        async with get_session_factory()() as session:
            for key, name in models.items():
                try:
                    await service.create(session, CreateModelConfigRequest(
                        config_key=key, model_name=name, parameters={"thinking": "disabled"},
                    ))
                    print(f"Initialized {key.value}: {name}")
                except ConflictError:
                    configs = await service.list_configs(session)
                    config = next((item for item in configs if item.config_key == key.value and item.is_enabled and item.is_default), None)
                    if config is None:
                        raise SystemExit(f"Enable a default configuration for {key.value} before starting beta")
                    print(f"Preserved {key.value}: {config.model_name}")
            embedding = await service.ensure_local_embedding(settings.embedding_model_name)
            if embedding.model_name == "BAAI/bge-m3" and settings.embedding_model_name == LOCAL_EMBEDDING_MODEL:
                await service.add_version(session, ModelConfigKey.EMBEDDING, AddModelConfigVersionRequest(
                    model_name=LOCAL_EMBEDDING_MODEL,
                ))
                print(f"Upgraded beta embedding default to {LOCAL_EMBEDDING_MODEL}")
    finally:
        await dispose_engine()


async def activate_chatanywhere_decision() -> None:
    settings = get_settings()
    name = settings.chatanywhere_decision_model.strip()
    if not name or not settings.chatanywhere_api_key.get_secret_value().strip():
        raise SystemExit("CHATANYWHERE_DECISION_MODEL and CHATANYWHERE_API_KEY are required")
    service = ModelConfigService()
    async with get_session_factory()() as session:
        config = await service.activate_chatanywhere_decision(session, name)
    print(f"Active decision model: {config.provider}/{config.model_name} (version {config.version})")


async def activate_chatanywhere_text(*, probe: bool = False) -> None:
    settings = get_settings()
    model = settings.chatanywhere_model.strip()
    key = settings.chatanywhere_api_key.get_secret_value().strip()
    if not model or not key:
        raise SystemExit("CHATANYWHERE_MODEL and CHATANYWHERE_API_KEY are required")
    decision_model = settings.chatanywhere_decision_model.strip()
    if probe:
        client = DeepSeekHttpClient(base_url=CHATANYWHERE_BASE_URL, api_key=key)
        for name in dict.fromkeys([model, decision_model or model]):
            try:
                result = await client.complete({
                    "model": name,
                    "messages": [{"role": "user", "content": 'Return exactly this JSON object: {"ok":true}'}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                    "max_tokens": 128,
                }, settings.deepseek_timeout_seconds)
                if json.loads(result["choices"][0]["message"]["content"]) != {"ok": True}:
                    raise ValueError("unexpected probe response")
            except ModelHttpError as exc:
                raise SystemExit(f"ChatAnywhere probe failed for {name}: HTTP {exc.http_status}") from None
            except (ModelAdapterError, httpx.RequestError, KeyError, IndexError, TypeError, ValueError):
                raise SystemExit(f"ChatAnywhere probe failed for {name}: no valid JSON response") from None
            print(f"ChatAnywhere JSON probe passed: {name}")
    async with get_session_factory()() as session:
        configs = await ModelConfigService().activate_chatanywhere_text(
            session, model, decision_model=decision_model,
        )
    for config in configs:
        print(f"Active {config.config_key}: {config.provider}/{config.model_name} (version {config.version})")


async def activate_local(*, all_text: bool = False) -> None:
    try:
        if all_text:
            await activate_chatanywhere_text(probe=True)
        else:
            await activate_chatanywhere_decision()
    finally:
        await dispose_engine()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--beta", action="store_true")
    modes.add_argument("--activate-decision", action="store_true")
    modes.add_argument("--activate-chatanywhere", action="store_true")
    args = parser.parse_args()
    if args.beta:
        asyncio.run(init_beta())
        return
    if args.activate_decision or args.activate_chatanywhere:
        asyncio.run(activate_local(all_text=args.activate_chatanywhere))
        return
    pairs = ", ".join(f"{key.value}->{task.value}" for key, task in CONFIG_TASK_TYPES.items())
    print(f"model config keys ok: {len(ModelConfigKey)} ({pairs})")
    print("no model name inserted")


if __name__ == "__main__":
    main()
