"""Pydantic schemas for the AI Center API — Phase 1."""

from __future__ import annotations

from datetime import datetime

from typing import Literal

from pydantic import BaseModel, Field


class ProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    display_name: str = Field(min_length=1, max_length=100)
    provider_type: str = Field(
        pattern="^(ollama|gemini|openai|anthropic|groq|openrouter)$"
    )
    base_url: str | None = None
    api_key: str | None = None


class ProviderUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = None
    api_key: str | None = None
    is_active: bool | None = None


class ProviderResponse(BaseModel):
    id: str
    name: str
    display_name: str
    provider_type: str
    base_url: str | None
    is_active: bool
    is_default: bool
    health_status: str
    last_checked_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class ConnectivityResponse(BaseModel):
    ok: bool
    detail: str
    models: list[str] = []


class ModelCreate(BaseModel):
    model_key: str = Field(min_length=1, max_length=120)
    display_name: str = Field(min_length=1, max_length=150)
    supports_streaming: bool = False
    supports_vision: bool = False
    supports_tools: bool = False
    supports_files: bool = False
    context_window: int | None = Field(default=None, gt=0)
    default_max_tokens: int | None = Field(default=None, gt=0)


class ModelResponse(BaseModel):
    id: str
    provider_id: str
    model_key: str
    display_name: str
    supports_streaming: bool
    supports_vision: bool
    supports_tools: bool
    supports_files: bool
    context_window: int | None
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class AgentResponse(BaseModel):
    id: str
    code: str
    name: str
    description: str | None
    required_module: str | None
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=32_000)


class ChatRequest(BaseModel):
    agent_code: str = "general"
    prompt: str = Field(min_length=1, max_length=32_000)
    provider_id: str | None = None
    model_key: str | None = None
    conversation_id: str | None = None
    history: list[ChatTurn] = Field(default_factory=list, max_length=40)


class ChatResponse(BaseModel):
    text: str
    provider: str
    model_key: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    conversation_id: str


class ConversationMessageResponse(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    provider: str | None = None
    model_key: str | None = None
    created_at: datetime


class ConversationResponse(BaseModel):
    id: str
    title: str
    agent_code: str
    created_at: datetime
    updated_at: datetime


class ConversationDetailResponse(ConversationResponse):
    messages: list[ConversationMessageResponse]
