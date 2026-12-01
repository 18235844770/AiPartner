from pydantic import BaseModel, ConfigDict, Field


class BenchRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=32)
    model_name: str = Field(min_length=1, max_length=128)
    case_ids: list[str] | None = None
    repeats: int = Field(default=1, ge=1, le=5)
    temperature: float = Field(default=0.0, ge=0, le=2)


class BenchRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite_id: str
    calls: int
    blind_label: str
