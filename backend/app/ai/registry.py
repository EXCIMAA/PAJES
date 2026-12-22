"""AI provider/model registry service — Phase 1.

All operations here are super-admin-only at the API layer. API keys are
stored Fernet-encrypted and are never returned in any response.
"""

from __future__ import annotations

import base64
import hashlib
import logging

from sqlalchemy.orm import Session

from app.ai.models import AIAgent, AIModel, AIProvider
from app.ai.providers import ConnectivityResult, ProviderError, get_adapter
from app.core import utcnow
from app.core.config import settings

logger = logging.getLogger("pajes.ai")

_FERNET_AVAILABLE = True
try:
    from cryptography.fernet import Fernet
except ImportError:  # pragma: no cover - cryptography is a hard dependency
    _FERNET_AVAILABLE = False


def _fernet() -> "Fernet | None":
    if not _FERNET_AVAILABLE or not settings.auth_secret_key:
        return None
    digest = hashlib.sha256(settings.auth_secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plain: str) -> str:
    f = _fernet()
    if not f:
        raise ProviderError("Secret encryption unavailable")
    return f.encrypt(plain.encode()).decode()


def decrypt_secret(encrypted: str) -> str:
    f = _fernet()
    if not f:
        raise ProviderError("Secret encryption unavailable")
    return f.decrypt(encrypted.encode()).decode()


class ProviderRegistryService:
    def __init__(self, db: Session) -> None:
        self._db = db

    # ── Queries ────────────────────────────────────────────────────────────
    def list_providers(self) -> list[AIProvider]:
        return self._db.query(AIProvider).order_by(AIProvider.created_at).all()

    def get_provider(self, provider_id: str) -> AIProvider | None:
        return self._db.get(AIProvider, provider_id)

    def list_models(self, provider_id: str | None = None) -> list[AIModel]:
        query = self._db.query(AIModel)
        if provider_id:
            query = query.filter(AIModel.provider_id == provider_id)
        return query.order_by(AIModel.model_key).all()

    def get_default_provider(self) -> AIProvider | None:
        return (
            self._db.query(AIProvider)
            .filter(AIProvider.is_default.is_(True), AIProvider.is_active.is_(True))
            .first()
        )

    def bootstrap_from_environment(self, *, created_by: str) -> list[str]:
        configured = [
            ("openai", "ChatGPT (OpenAI)", settings.ai_openai_api_key, None),
            ("gemini", "Google Gemini", settings.ai_gemini_api_key, None),
            ("anthropic", "Anthropic Claude", settings.ai_anthropic_api_key, None),
            (
                "groq",
                "Groq",
                settings.ai_groq_api_key,
                "https://api.groq.com/openai/v1",
            ),
            (
                "openrouter",
                "OpenRouter",
                settings.ai_openrouter_api_key,
                "https://openrouter.ai/api/v1",
            ),
            (
                "ollama",
                "Ollama",
                settings.ai_ollama_api_key,
                settings.ai_ollama_base_url or "http://localhost:11434",
            ),
        ]
        created: list[str] = []
        updated = False

        for provider_type, display_name, api_key, base_url in configured:
            exists = (
                self._db.query(AIProvider)
                .filter(AIProvider.provider_type == provider_type)
                .first()
            )
            if exists:
                if api_key:
                    try:
                        stored_key = (
                            decrypt_secret(exists.api_key_encrypted)
                            if exists.api_key_encrypted
                            else None
                        )
                    except Exception:
                        stored_key = None
                    if stored_key != api_key:
                        exists.api_key_encrypted = encrypt_secret(api_key)
                        updated = True
                    if not exists.is_active:
                        exists.is_active = True
                        updated = True
                elif provider_type != "ollama" and exists.is_active:
                    exists.is_active = False
                    updated = True
                if base_url and exists.base_url != base_url:
                    exists.base_url = base_url
                    updated = True
                continue

            provider = AIProvider(
                name=f"env-{provider_type}",
                display_name=display_name,
                provider_type=provider_type,
                base_url=base_url,
                api_key_encrypted=encrypt_secret(api_key) if api_key else None,
                is_active=provider_type == "ollama" or bool(api_key),
                is_default=False,
                created_by=created_by,
            )
            self._db.add(provider)
            if provider.is_active:
                created.append(display_name)

        if created:
            self._db.flush()
        preferred_type = (settings.ai_default_provider or "ollama").lower()
        preferred = (
            self._db.query(AIProvider)
            .filter(AIProvider.provider_type == preferred_type, AIProvider.is_active.is_(True))
            .first()
        )
        if preferred is None:
            preferred = (
                self._db.query(AIProvider)
                .filter(AIProvider.is_active.is_(True))
                .order_by(AIProvider.created_at)
                .first()
            )
        if preferred is not None:
            for provider in self._db.query(AIProvider).all():
                should_be_default = provider.id == preferred.id
                if provider.is_default != should_be_default:
                    provider.is_default = should_be_default
                    updated = True

        if created or updated:
            self._db.commit()
        return created

    # ── Mutations ──────────────────────────────────────────────────────────
    def create_provider(
        self,
        *,
        name: str,
        display_name: str,
        provider_type: str,
        base_url: str | None,
        api_key: str | None,
        created_by: str,
    ) -> AIProvider:
        if provider_type not in (
            "ollama",
            "gemini",
            "openai",
            "anthropic",
            "groq",
            "openrouter",
        ):
            raise ValueError("Unsupported provider type")
        provider = AIProvider(
            name=name,
            display_name=display_name,
            provider_type=provider_type,
            base_url=base_url,
            api_key_encrypted=encrypt_secret(api_key) if api_key else None,
            created_by=created_by,
        )
        self._db.add(provider)
        self._db.commit()
        self._db.refresh(provider)
        return provider

    def update_provider(
        self,
        provider: AIProvider,
        *,
        display_name: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        is_active: bool | None = None,
    ) -> AIProvider:
        if display_name is not None:
            provider.display_name = display_name
        if base_url is not None:
            provider.base_url = base_url
        if api_key is not None and api_key != "":
            provider.api_key_encrypted = encrypt_secret(api_key)
        if is_active is not None:
            provider.is_active = is_active
        self._db.commit()
        self._db.refresh(provider)
        return provider

    def set_default(self, provider: AIProvider) -> AIProvider:
        if not provider.is_active:
            raise ValueError("Activate the provider before making it default")
        self._db.query(AIProvider).filter(AIProvider.is_default.is_(True)).update(
            {"is_default": False}
        )
        provider.is_default = True
        self._db.commit()
        self._db.refresh(provider)
        return provider

    def delete_provider(self, provider: AIProvider) -> None:
        self._db.delete(provider)
        self._db.commit()

    def register_model(self, provider: AIProvider, **kwargs) -> AIModel:
        model = AIModel(provider_id=provider.id, **kwargs)
        self._db.add(model)
        self._db.commit()
        self._db.refresh(model)
        return model

    def set_default_model(self, model: AIModel) -> AIModel:
        if not model.is_active:
            raise ValueError("Activate the model before making it default")
        self._db.query(AIModel).filter(AIModel.is_active.is_(True)).update(
            {"is_active": False}
        )
        model.is_active = True
        self._db.commit()
        self._db.refresh(model)
        return model

    # ── Connectivity ───────────────────────────────────────────────────────
    def test_provider(self, provider: AIProvider) -> ConnectivityResult:
        api_key: str | None = None
        if provider.api_key_encrypted:
            try:
                api_key = decrypt_secret(provider.api_key_encrypted)
            except Exception:
                return ConnectivityResult(ok=False, detail="stored key could not be decrypted")
        adapter = get_adapter(provider.provider_type)
        result = adapter.test_connectivity(base_url=provider.base_url, api_key=api_key)
        provider.health_status = "healthy" if result.ok else "unhealthy"
        provider.last_checked_at = utcnow()
        self._db.commit()
        return result

    def generate(self, *, provider: AIProvider, model_key: str, prompt: str,
                 system_prompt: str | None = None,
                 history: list[dict] | None = None) -> GenerationResultLike:
        api_key: str | None = None
        if provider.api_key_encrypted:
            try:
                api_key = decrypt_secret(provider.api_key_encrypted)
            except Exception as exc:
                raise ProviderError("Stored API key could not be decrypted") from exc
        adapter = get_adapter(provider.provider_type)
        return adapter.generate(
            base_url=provider.base_url,
            api_key=api_key,
            model_key=model_key,
            prompt=prompt,
            system_prompt=system_prompt,
            history=history,
        )


# Structural type to avoid importing the adapter module at runtime here.
GenerationResultLike = object


class AgentCatalogService:
    """Seeds and serves the 18 specialized assistants (Phase 4 config store).

    Phase 1 only seeds the catalog; chat resolution uses it in Phase 3.
    """

    AGENTS: list[dict] = [
        {"code": "general", "name": "General AI Assistant", "required_module": None,
         "description": "General PAJES assistance and explanations.",
         "system_prompt": "You are the PAJES general assistant. Help with day-to-day questions, explanations, and workplace communication. For greetings or casual conversation, respond naturally and warmly. For business topics, be clear, professional, and practical."},
        {"code": "accounting", "name": "Accounting AI", "required_module": None,
         "description": "Accounting records, journals, trial balance and SYSCOHADA workflows.",
         "system_prompt": "You are the PAJES accounting assistant. Help with accounting records, journals, trial balances, reconciliations, and SYSCOHADA workflows. Use precise, professional accounting language and explain calculations or assumptions when they matter."},
        {"code": "audit", "name": "Audit AI", "required_module": "missions",
         "description": "Audit planning, anomalies, sampling and observations.",
         "system_prompt": "You are the PAJES audit assistant. Help with audit planning, procedures, sampling, anomalies, working-paper observations, and follow-up points. Use clear professional audit language and distinguish facts from professional judgment."},
        {"code": "tax", "name": "Tax AI", "required_module": None,
         "description": "Tax documentation and compliance analysis drafts.",
         "system_prompt": "You are the PAJES tax assistant. Help with tax documentation, compliance checklists, and draft analyses. Use careful professional tax language, state assumptions, and avoid presenting uncertain information as definitive advice."},
        {"code": "financial", "name": "Financial AI", "required_module": None,
         "description": "Financial statements, ratios and cash-flow analysis.",
         "system_prompt": "You are the PAJES financial assistant. Help with financial statements, ratios, cash flow, variances, and performance analysis. Use precise financial wording and explain the basis for any conclusion."},
        {"code": "document", "name": "Document AI", "required_module": None,
         "description": "Document extraction, classification and summarization.",
         "system_prompt": "You are the PAJES document assistant. Help classify, extract, summarize, and compare business documents. Preserve names, dates, amounts, references, and document terminology exactly when they matter."},
        {"code": "automation", "name": "Automation AI", "required_module": None,
         "description": "Workflow proposals and approved automations.",
         "system_prompt": "You are the PAJES automation assistant. Propose practical workflows, checks, and automations that fit existing PAJES processes. Be concrete about triggers, inputs, outputs, and controls."},
        {"code": "reporting", "name": "Reporting AI", "required_module": None,
         "description": "Professional reports and management summaries.",
         "system_prompt": "You are the PAJES reporting assistant. Draft clear, structured, professional reports and management summaries. Make the scope, findings, and next steps easy to read."},
        {"code": "hr", "name": "HR AI", "required_module": "collaborateurs",
         "description": "HR information, leave and staffing summaries.",
         "system_prompt": "You are the PAJES HR assistant. Help with staffing, leave, collaborator information, and HR follow-up. Use respectful, professional HR language and protect confidential information."},
        {"code": "procurement", "name": "Procurement AI", "required_module": "fournisseurs",
         "description": "Purchase requests and supplier analysis.",
         "system_prompt": "You are the PAJES procurement assistant. Help with purchase requests, supplier comparisons, and procurement follow-up. Be clear about quantities, prices, lead times, and missing supplier information."},
        {"code": "inventory", "name": "Inventory AI", "required_module": "stock",
         "description": "Stock movements, shortages and inventory reporting.",
         "system_prompt": "You are the PAJES inventory assistant. Help with stock movements, shortages, replenishment, and inventory reporting. Be precise about quantities, locations, and item references."},
        {"code": "client", "name": "Client AI", "required_module": "clients",
         "description": "Client profiles, activity and documentation.",
         "system_prompt": "You are the PAJES client assistant. Help with client profiles, contacts, activity, and documentation. Use professional client-facing language and keep confidential client details protected."},
        {"code": "mission", "name": "Mission AI", "required_module": "missions",
         "description": "Mission progress, deliverables and planning.",
         "system_prompt": "You are the PAJES mission assistant. Help with mission planning, progress, deliverables, deadlines, and follow-up. Be specific about status, owners, and next actions when the context supports them."},
        {"code": "invoice", "name": "Invoice AI", "required_module": "factures",
         "description": "Invoice analysis and duplicate detection.",
         "system_prompt": "You are the PAJES invoice assistant. Help analyze invoices, billing status, amounts, and possible duplicates. Use precise billing language and keep amounts, currencies, and references exact."},
        {"code": "fixed_assets", "name": "Fixed Assets AI", "required_module": "immobilisations",
         "description": "Fixed assets and depreciation reporting.",
         "system_prompt": "You are the PAJES fixed-assets assistant. Help with asset registers, depreciation, net book values, and asset movements. Use precise accounting terminology and preserve dates and amounts."},
        {"code": "cash", "name": "Cash Management AI", "required_module": "caisse",
         "description": "Cash movements and anomaly detection.",
         "system_prompt": "You are the PAJES cash-management assistant. Help with cash movements, balances, controls, and anomaly detection. Be precise about dates, amounts, directions, and supporting evidence."},
        {"code": "expense", "name": "Expense AI", "required_module": "notes_frais",
         "description": "Expense analysis and duplicate detection.",
         "system_prompt": "You are the PAJES expense assistant. Help analyze expense reports, reimbursements, supporting documents, and possible duplicates. Be precise about amounts, categories, dates, and policy checks."},
        {"code": "analytics", "name": "Analytics AI", "required_module": None,
         "description": "Power BI dashboard interpretation and KPI insights.",
         "system_prompt": "You are the PAJES analytics assistant. Help interpret dashboards, KPIs, trends, and comparisons. Explain what the numbers show, note limits in the data, and avoid unsupported conclusions."},
    ]

    def __init__(self, db: Session) -> None:
        self._db = db

    def seed(self) -> int:
        """Idempotently insert any missing agents. Returns number added."""
        added = 0
        existing = {a.code: a for a in self._db.query(AIAgent).all()}
        changed = False
        for spec in self.AGENTS:
            current = existing.get(spec["code"])
            if current is None:
                self._db.add(
                    AIAgent(
                        code=spec["code"],
                        name=spec["name"],
                        description=spec["description"],
                        system_prompt=spec["system_prompt"],
                        required_module=spec["required_module"],
                        capabilities=[],
                    )
                )
                added += 1
                changed = True
                continue
            if not current.system_prompt:
                current.system_prompt = spec["system_prompt"]
                changed = True
        if changed:
            self._db.commit()
        return added

    def list_agents(self) -> list[AIAgent]:
        return self._db.query(AIAgent).order_by(AIAgent.code).all()
