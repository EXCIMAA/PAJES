from __future__ import annotations

import ast
from pathlib import Path

from app.ai.prompts import (
    DATA_CONTEXT_INSTRUCTIONS,
    DEFAULT_AGENT_SYSTEM_PROMPT,
    LANGUAGE_AND_QUALITY_INSTRUCTIONS,
    build_system_prompt,
)
from app.ai.registry import AgentCatalogService

API_SOURCE = (Path(__file__).resolve().parents[1] / "app" / "ai" / "api.py").read_text(encoding="utf-8")


def test_build_system_prompt_includes_language_rules_for_every_agent() -> None:
    for spec in AgentCatalogService.AGENTS:
        prompt = build_system_prompt(spec["system_prompt"])
        assert spec["system_prompt"] in prompt
        assert "same language as the user's message" in prompt
        assert "Never produce literal word-for-word translations" in prompt
        assert "correct grammar, conjugation, spelling, accents, punctuation" in prompt
        assert "professional French" in prompt
        assert "natural, idiomatic French" in prompt
        assert "clear professional English" in prompt
        assert "Keep FCFA currency notation and conventions unchanged" in prompt
        assert DATA_CONTEXT_INSTRUCTIONS not in prompt


def test_build_system_prompt_adds_data_context_rules_only_when_needed() -> None:
    without_context = build_system_prompt(None)
    with_context = build_system_prompt(None, has_data_context=True)

    assert without_context.startswith(DEFAULT_AGENT_SYSTEM_PROMPT)
    assert LANGUAGE_AND_QUALITY_INSTRUCTIONS in without_context
    assert DATA_CONTEXT_INSTRUCTIONS not in without_context

    assert DEFAULT_AGENT_SYSTEM_PROMPT in with_context
    assert LANGUAGE_AND_QUALITY_INSTRUCTIONS in with_context
    assert DATA_CONTEXT_INSTRUCTIONS in with_context
    assert with_context.index(LANGUAGE_AND_QUALITY_INSTRUCTIONS) < with_context.index(
        DATA_CONTEXT_INSTRUCTIONS
    )


def test_default_agent_prompts_do_not_hardcode_greeting_corrections() -> None:
    banned_fragments = (
        "Comment se passe ta journée",
        "Comment vas-tu",
        "How is your day going",
    )
    for spec in AgentCatalogService.AGENTS:
        prompt = spec["system_prompt"] or ""
        for fragment in banned_fragments:
            assert fragment.lower() not in prompt.lower()
    assert "Comment se passe ta journée" not in LANGUAGE_AND_QUALITY_INSTRUCTIONS


def test_chat_route_builds_provider_agnostic_prompt() -> None:
    module = ast.parse(API_SOURCE)
    chat = next(
        node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "chat"
    )
    calls = [
        node
        for node in ast.walk(chat)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "build_system_prompt"
    ]

    assert len(calls) == 1
    call = calls[0]
    assert len(call.args) == 1
    assert isinstance(call.args[0], ast.Name)
    assert call.args[0].id == "agent_prompt"

    keyword_names = [keyword.arg for keyword in call.keywords]
    assert "has_data_context" in keyword_names

    generate_calls = [
        node
        for node in ast.walk(chat)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "generate"
    ]
    assert len(generate_calls) == 1
    generate_keywords = {
        keyword.arg: keyword.value for keyword in generate_calls[0].keywords if keyword.arg
    }
    assert isinstance(generate_keywords["system_prompt"], ast.Name)
    assert generate_keywords["system_prompt"].id == "system_prompt"
