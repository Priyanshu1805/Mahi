"""Agent contract and sample IO tests for all 20 roles."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents.registry import AgentRegistry
from app.agents.schemas import validate
from app.core.errors import AgentContractError, UsageError

AGENT_IDS = [f"A{index:02d}" for index in range(1, 21)]


def test_twenty_roles_registered(registry: AgentRegistry) -> None:
    assert len(registry) == 20
    assert [agent.id for agent in registry.list()] == AGENT_IDS


def test_all_contracts_valid(registry: AgentRegistry) -> None:
    assert registry.validate_all() == []


def test_groups_cover_research_to_learning(registry: AgentRegistry) -> None:
    groups = registry.groups()
    assert set(groups) == {
        "research",
        "strategy",
        "production",
        "quality",
        "publishing",
        "learning",
    }


def test_unknown_agent_is_actionable(registry: AgentRegistry) -> None:
    with pytest.raises(UsageError) as excinfo:
        registry.get("A99")
    assert "mahi agents list" in (excinfo.value.hint or "")


@pytest.mark.parametrize("agent_id", AGENT_IDS)
def test_sample_io_valid(agent_id: str, registry: AgentRegistry) -> None:
    agent = registry.get(agent_id)
    assert agent.examples.get("input") is not None, f"{agent_id} needs a sample input"
    assert agent.examples.get("output") is not None, f"{agent_id} needs a sample output"
    assert validate(agent.examples["input"], agent.input_schema) == []
    assert validate(agent.examples["output"], agent.output_schema) == []


@pytest.mark.parametrize("agent_id", AGENT_IDS)
def test_role_contract_details(agent_id: str, registry: AgentRegistry) -> None:
    agent = registry.get(agent_id)
    assert agent.purpose.strip()
    assert agent.instructions.strip()
    assert agent.timeout_seconds > 0
    assert agent.retry.max_attempts >= 1
    assert agent.forbidden_actions
    assert agent.tests
    assert agent.execution in {"llm", "tool", "llm_optional"}
    if agent.execution == "tool":
        assert agent.allowed_tools


def test_invalid_definition_rejected(tmp_path: Path) -> None:
    directory = tmp_path / "agents"
    directory.mkdir()
    (directory / "A01.json").write_text(json.dumps({"id": "A01", "name": "Broken"}), encoding="utf-8")
    with pytest.raises(AgentContractError) as excinfo:
        AgentRegistry.load(directory)
    assert "invalid agent definitions" in excinfo.value.message.lower()


def test_duplicate_ids_rejected(tmp_path: Path, registry: AgentRegistry) -> None:
    directory = tmp_path / "agents"
    directory.mkdir()
    definition = registry.get("A01").as_dict()
    (directory / "one.json").write_text(json.dumps(definition), encoding="utf-8")
    (directory / "two.json").write_text(json.dumps(definition), encoding="utf-8")
    with pytest.raises(AgentContractError):
        AgentRegistry.load(directory)
