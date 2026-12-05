from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WORKER_ROOT = Path(__file__).resolve().parents[1]


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(WORKER_ROOT / ".env", WORKER_ROOT / ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    host: str = "127.0.0.1"
    port: int = 8100
    # stub | sensevoice | auto
    asr_backend: str = "stub"
    # 仅 stub。本地 CosyVoice 已移除，云端合成由请求里的 provider 决定。
    tts_backend: str = "stub"
    asr_model_name: str = "iic/SenseVoiceSmall"
    model_dir: Path = Field(default=WORKER_ROOT / "models")
    output_dir: Path = Field(default=WORKER_ROOT / "outputs")
    max_queue_size: int = Field(default=8, ge=1)
    fish_api_key: str = Field(default="", repr=False)
    fish_proxy_url: SecretStr = SecretStr("")
    volcengine_api_key: str = Field(default="", repr=False)
    dashscope_api_key: str = Field(default="", repr=False)
    dashscope_workspace_id: str = ""

    @field_validator("fish_proxy_url")
    @classmethod
    def validate_fish_proxy(cls, value: SecretStr) -> SecretStr:
        address = value.get_secret_value().strip()
        if address:
            try:
                url = urlsplit(address)
                port = url.port
                if url.scheme not in {"http", "https"} or not url.hostname or port == 0:
                    raise ValueError
                if url.path not in {"", "/"} or url.query or url.fragment:
                    raise ValueError
            except ValueError:
                raise ValueError("FISH_PROXY_URL requires an HTTP or HTTPS proxy URL") from None
        return SecretStr(address)


@lru_cache
def get_settings() -> WorkerSettings:
    return WorkerSettings()
