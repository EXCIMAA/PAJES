"""Permission helpers for collaborator dossier documents."""

CONFIDENTIAL_DOSSIER_ITEM_KEYS = frozenset(
    {
        "avertissements",
        "decisions_disciplinaires",
        "visites_medicales",
        "accidents_travail",
        "examens_complementaires",
        "suivi_sante",
    }
)


def dossier_document_module(item_key: str | None) -> str:
    if item_key in CONFIDENTIAL_DOSSIER_ITEM_KEYS:
        return "collaborateur_hr"
    return "collaborateur_documents"
