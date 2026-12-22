"""AI permission guard — enforces PAJES role-based access for AI requests.

Every AI request is validated against the existing PAJES permission system.
The guard never trusts frontend-supplied roles or permissions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.models.auth import Profile
from app.permissions.enforcer import PermissionService, require_permission
from app.permissions.matrix import SUPER_ADMIN_ROLE


@dataclass
class AIAccessDecision:
    """Result of an AI authorization check."""

    allowed: bool
    module: str
    action: str
    reason: str | None = None
    user_role: str | None = None


@dataclass
class AuthorizedModules:
    """Modules the current user can access, grouped by access level."""

    full_access: list[str] = field(default_factory=list)
    view_only: list[str] = field(default_factory=list)
    no_access: list[str] = field(default_factory=list)


class AIPermissionGuard:
    """Validates AI requests against PAJES permissions.

    Responsibilities:
    1. Authenticate the user via the existing session system.
    2. Retrieve the user's actual profile and role from the database.
    3. Check module-level and action-level permissions.
    4. Revalidate permissions on every request (no caching).
    5. Provide denial messages in French and English.
    """

    FINANCIAL_MODULES = {"factures", "notes_frais", "caisse", "immobilisations"}

    HR_MODULES = {"collaborateurs", "conges"}

    def __init__(self, db: Session, profile: Profile) -> None:
        self.db = db
        self.profile = profile
        self.role = profile.role
        self._permissions: PermissionService | None = None

    @classmethod
    def from_request(
        cls,
        db: Session,
        profile: Profile,
    ) -> "AIPermissionGuard":
        """Create a guard from an authenticated profile."""
        return cls(db=db, profile=profile)

    def _permissions_service(self) -> PermissionService:
        if self._permissions is None:
            self._permissions = PermissionService(self.db)
        return self._permissions

    def has_module_access(self, module: str, action: str = "view") -> bool:
        """Check if the user has access to a module/action.

        Super_admin always has access. All other roles are checked against
        the role_permissions table merged with hardcoded defaults.
        """
        if self.role == SUPER_ADMIN_ROLE:
            return True
        perms = self._permissions_service()
        return perms.has(self.role, module, action)

    def require_module_access(self, module: str, action: str = "view") -> AIAccessDecision:
        """Return an access decision for a module/action.

        Raises nothing — returns a decision object the caller can use.
        """
        if self.role == SUPER_ADMIN_ROLE:
            return AIAccessDecision(
                allowed=True,
                module=module,
                action=action,
                user_role=self.role,
            )

        perms = self._permissions_service()
        if perms.has(self.role, module, action):
            return AIAccessDecision(
                allowed=True,
                module=module,
                action=action,
                user_role=self.role,
            )

        return AIAccessDecision(
            allowed=False,
            module=module,
            action=action,
            reason=(
                "Je suis désolé, mais votre rôle actuel dans PAJES ne vous "
                "autorise pas à accéder à ces informations."
            ),
            user_role=self.role,
        )

    def check_financial_access(self) -> AIAccessDecision:
        """Check if the user can access any financial module."""
        for module in self.FINANCIAL_MODULES:
            if self.has_module_access(module, "view"):
                return AIAccessDecision(
                    allowed=True,
                    module=module,
                    action="view",
                    user_role=self.role,
                )
        return AIAccessDecision(
            allowed=False,
            module="financial",
            action="view",
            reason=(
                "Je suis désolé, mais votre rôle actuel dans PAJES ne vous "
                "autorise pas à accéder aux informations financières."
            ),
            user_role=self.role,
        )

    def check_hr_access(self) -> AIAccessDecision:
        """Check if the user can access any HR module."""
        for module in self.HR_MODULES:
            if self.has_module_access(module, "view"):
                return AIAccessDecision(
                    allowed=True,
                    module=module,
                    action="view",
                    user_role=self.role,
                )
        return AIAccessDecision(
            allowed=False,
            module="hr",
            action="view",
            reason=(
                "Je suis désolé, mais votre rôle actuel dans PAJES ne vous "
                "autorise pas à accéder aux informations RH."
            ),
            user_role=self.role,
        )

    def get_authorized_modules(self) -> AuthorizedModules:
        """Return all modules grouped by access level for the current user."""
        from app.permissions.matrix import ALL_MODULES

        full_access: list[str] = []
        view_only: list[str] = []
        no_access: list[str] = []

        perms = self._permissions_service()
        for module in ALL_MODULES:
            if module == "ai_center":
                continue
            if self.role == SUPER_ADMIN_ROLE:
                full_access.append(module)
                continue
            can_view = perms.has(self.role, module, "view")
            can_edit = perms.has(self.role, module, "edit")
            can_create = perms.has(self.role, module, "create")
            can_delete = perms.has(self.role, module, "delete")

            if can_view and (can_edit or can_create or can_delete):
                full_access.append(module)
            elif can_view:
                view_only.append(module)
            else:
                no_access.append(module)

        return AuthorizedModules(
            full_access=full_access,
            view_only=view_only,
            no_access=no_access,
        )

    def validate_cross_module_access(self, modules: list[str]) -> dict[str, AIAccessDecision]:
        """Validate access to multiple modules for cross-module analysis.

        Returns a dict of module -> access decision. If any module is denied,
        the caller should refuse the entire request to avoid leaking
        restricted information through an authorized module.
        """
        decisions: dict[str, AIAccessDecision] = {}
        for module in modules:
            decisions[module] = self.require_module_access(module, "view")
        return decisions

    def denial_message(self, decision: AIAccessDecision, english: bool = False) -> str:
        """Return a localized denial message for an access decision."""
        if decision.allowed:
            return ""
        if english:
            return (
                f"I'm sorry, but your current role in PAJES does not grant you "
                f"permission to access this information."
            )
        return decision.reason or (
            "Je suis désolé, mais votre rôle actuel dans PAJES ne vous "
            "autorise pas à accéder à ces informations."
        )