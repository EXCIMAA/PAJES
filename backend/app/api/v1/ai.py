import json
import logging
from typing import Annotated

import requests
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database import get_db
from app.models.auth import Profile
from app.permissions.enforcer import require_admin
from app.schemas.ai import (
    AIGenerateRequest,
    AIGenerateResponse,
    AIProviderListResponse,
)
from app.services.ai_provider import PROVIDER_REGISTRY, AIRequest

router = APIRouter(prefix="/ai", tags=["ai"])
logger = logging.getLogger(__name__)


def _provider_http_error(provider_id: str, error: Exception) -> HTTPException:
    if isinstance(error, requests.Timeout):
        logger.warning("AI provider %s request timed out", provider_id)
        return HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="AI provider timed out. Retry or increase AI_REQUEST_TIMEOUT_SECONDS.",
        )
    if isinstance(error, requests.ConnectionError):
        logger.warning("AI provider %s connection failed", provider_id)
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Cannot reach the AI provider. Check its URL and confirm the "
                "provider service is running."
            ),
        )
    if isinstance(error, requests.HTTPError):
        provider_status = error.response.status_code if error.response else None
        logger.warning(
            "AI provider %s returned HTTP %s",
            provider_id,
            provider_status or "unknown",
        )
        if provider_status in (401, 403):
            detail = "AI provider authentication failed. Check its server-side credentials."
        elif provider_status == 404:
            detail = "AI model was not found by the provider. Verify the model name and download."
        elif provider_status == 429:
            detail = "AI provider rate limit reached. Retry later."
        else:
            detail = f"AI provider rejected the request (HTTP {provider_status or 'unknown'})."
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=detail,
        )
    if isinstance(error, requests.RequestException):
        logger.warning(
            "AI provider %s request failed (%s)",
            provider_id,
            type(error).__name__,
        )
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider request failed due to a transport error. Retry shortly.",
        )
    if isinstance(error, RuntimeError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        )
    logger.exception("AI provider %s stream failed", provider_id, exc_info=error)
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="AI provider response could not be processed. Retry.",
    )


@router.get("/providers", response_model=AIProviderListResponse)
def list_ai_providers(
    admin: Annotated[Profile, Depends(require_admin)],
):
    provider_reasons = {
        "ollama": (
            None
            if PROVIDER_REGISTRY["ollama"].available()
            else "Ollama is not reachable at "
            f"{settings.ollama_base_url.rstrip('/')}"
        ),
        "gemini": (
            None
            if settings.gemini_api_key
            else "GEMINI_API_KEY is not configured"
        ),
        "openai": (
            None
            if settings.openai_api_key
            else "OPENAI_API_KEY is not configured"
        ),
        "anthropic": (
            None
            if settings.anthropic_api_key
            else "ANTHROPIC_API_KEY is not configured"
        ),
    }
    return {
        "enabled": settings.ai_enabled,
        "default_provider": settings.ai_default_provider,
        "providers": [
            {
                "id": provider_id,
                "available": provider.available(),
                "reason": (
                    provider_reasons.get(provider_id)
                    if not provider.available()
                    else None
                ),
                "default_model": (
                    settings.ai_default_model
                    if provider_id == "ollama"
                    else {
                        "gemini": "gemini-2.0-flash",
                        "openai": "gpt-4o-mini",
                        "anthropic": "claude-3-5-haiku-latest",
                    }.get(provider_id, "")
                ),
            }
            for provider_id, provider in PROVIDER_REGISTRY.items()
        ],
    }


@router.post("/generate", response_model=AIGenerateResponse)
def generate_ai_response(
    body: AIGenerateRequest,
    admin: Annotated[Profile, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    if not settings.ai_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI functionality is not enabled",
        )

    provider_id = body.provider or settings.ai_default_provider
    provider = PROVIDER_REGISTRY.get(provider_id)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unknown AI provider",
        )
    if not provider.available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI provider is unavailable",
        )

    try:
        response = provider.generate(
            AIRequest(
                prompt=body.prompt,
                model=body.model,
                temperature=body.temperature,
                max_output_tokens=body.max_output_tokens,
                system_prompt=body.system_prompt,
            )
        )
    except (requests.RequestException, RuntimeError) as error:
        raise _provider_http_error(provider_id, error) from error

    return response.__dict__


@router.post("/generate/stream")
def stream_ai_response(
    body: AIGenerateRequest,
    admin: Annotated[Profile, Depends(require_admin)],
):
    if not settings.ai_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI functionality is not enabled",
        )

    provider_id = body.provider or settings.ai_default_provider
    provider = PROVIDER_REGISTRY.get(provider_id)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unknown AI provider",
        )
    if not provider.available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI provider is unavailable",
        )

    ai_request = AIRequest(
        prompt=body.prompt,
        model=body.model,
        temperature=body.temperature,
        max_output_tokens=body.max_output_tokens,
        system_prompt=body.system_prompt,
    )
    model = body.model or {
        "ollama": settings.ai_default_model,
        "gemini": "gemini-2.0-flash",
        "openai": "gpt-4o-mini",
        "anthropic": "claude-3-5-haiku-latest",
    }.get(provider_id, "")

    def events():
        usage: dict[str, int] = {}
        chunks = iter(provider.stream(ai_request))
        try:
            for chunk in chunks:
                if chunk.text:
                    yield f"event: delta\ndata: {json.dumps({'text': chunk.text})}\n\n"
                if chunk.usage:
                    usage.update(chunk.usage)
        except GeneratorExit:
            raise
        except Exception as error:
            failure = _provider_http_error(provider_id, error)
            yield (
                "event: error\ndata: "
                f"{json.dumps({'message': failure.detail})}\n\n"
            )
        else:
            yield (
                "event: done\ndata: "
                f"{json.dumps({'provider': provider_id, 'model': model, 'usage': usage})}\n\n"
            )
        finally:
            close = getattr(chunks, "close", None)
            if close:
                close()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
