from pydantic import BaseModel, Field, field_validator


class AIProviderStatus(BaseModel):
    id: str
    available: bool
    default_model: str
    reason: str | None = None


class AIProviderListResponse(BaseModel):
    enabled: bool
    default_provider: str
    providers: list[AIProviderStatus]


class AIGenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=20000)
    provider: str | None = Field(default=None, max_length=50)
    model: str | None = Field(default=None, max_length=150)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, ge=1, le=100000)
    system_prompt: str | None = Field(default=None, max_length=5000)

    @field_validator("prompt", "system_prompt")
    @classmethod
    def reject_blank_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            return None
        return value


class AIGenerateResponse(BaseModel):
    provider: str
    model: str
    content: str
    usage: dict[str, int]
