from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.modules.model_adapter.domain.embedding import LOCAL_EMBEDDING_MODEL

SERVER_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(SERVER_ROOT / ".env", SERVER_ROOT / ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    server_host: str = "127.0.0.1"
    server_port: int = 8000
    database_url: str = "postgresql+asyncpg://companion:companion@127.0.0.1:5432/companion"
    redis_url: str = "redis://127.0.0.1:6379/0"
    account_mode: bool = False
    proactive_daily_budget: int = Field(default=24, ge=0)
    web_push_public_key: str = ""
    web_push_private_key: SecretStr = SecretStr("")
    web_push_subject: str = ""
    fcm_project_id: str = ""
    fcm_service_account_json: SecretStr = SecretStr("")
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_timeout_seconds: float = Field(default=60, gt=0)
    deepseek_max_retries: int = Field(default=1, ge=0)
    deepseek_vision_model: str = Field(default="deepseek-flash", min_length=1, max_length=128)
    chatanywhere_api_key: SecretStr = SecretStr("")
    chatanywhere_only: bool = False
    chatanywhere_model: str = Field(default="", max_length=128)
    chatanywhere_decision_model: str = Field(default="", max_length=128)
    multimodal_model: str = Field(default="", max_length=128)
    multimodal_provider: str = Field(default="", max_length=32)
    image_context_turns: int = Field(default=5, ge=1, le=30)
    image_history_limit: int = Field(default=2, ge=0, le=6)
    image_context_max_bytes: int = Field(default=3 * 1024 * 1024, ge=1, le=20 * 1024 * 1024)
    embedding_model_name: str = Field(default=LOCAL_EMBEDDING_MODEL, min_length=1, max_length=64)
    audio_worker_url: str = Field(default="http://127.0.0.1:8100", min_length=1)
    audio_worker_timeout_seconds: float = Field(default=120, gt=0)
    asr_model_name: str = Field(default="FunAudioLLM/SenseVoiceSmall", min_length=1, max_length=128)
    tts_model_name: str = Field(default="Fun-CosyVoice3-0.5B-2512", min_length=1, max_length=128)
    audio_storage_dir: Path = Field(default=SERVER_ROOT / "data" / "audio")
    apk_storage_dir: Path = Field(default=SERVER_ROOT / "data" / "apk")
    model_log_detail: str = ""
    model_log_sample_rate: float | None = Field(default=None, ge=0, le=1)
    model_log_retention_days: int = Field(default=14, ge=1)
    model_log_expose_snapshots: bool = False
    memory_maintenance_batch_enabled: bool = False
    dialogue_direct_mode_enabled: bool = False
    fastembed_cache_path: Path | None = None

    @property
    def multi_user_enabled(self) -> bool:
        return self.account_mode or self.app_env.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
