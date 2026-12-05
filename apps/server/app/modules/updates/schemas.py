from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReleaseMetadata(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    version_code: int = Field(gt=0, le=2100000000)
    version_name: str = Field(min_length=1, max_length=32)
    minimum_version_code: int = Field(gt=0)
    release_notes: str
    apk_size: int = Field(gt=0, le=1073741824)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    published_at: datetime

    @model_validator(mode="after")
    def valid_minimum(self):
        if self.minimum_version_code > self.version_code:
            raise ValueError("minimum version exceeds release version")
        return self

    @property
    def download_url(self) -> str:
        return f"/api/updates/android/{self.version_code}/apk"


class UpdateCheckResponse(BaseModel):
    status: Literal["none", "optional", "required"]
    latest: ReleaseMetadata | None
    download_url: str | None = None
