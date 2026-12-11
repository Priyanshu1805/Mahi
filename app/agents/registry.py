"""Agent registry: load and validate the 20 version-controlled role definitions."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agents.schemas import validate_agent_contract_definition
from app.core.errors import AgentContractError, UsageError


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 2
    backoff_seconds: float = 1.0


@dataclass(frozen=True)
class AgentDefinition:
    id: str
    name: str
    group: str
    version: int
    purpose: str
    instructions: str
    execution: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    allowed_tools: tuple[str, ...]
    forbidden_actions: tuple[str, ...]
    timeout_seconds: float
    retry: RetryPolicy
    tests: tuple[str, ...]
    examples: dict[str, Any] = field(default_factory=dict)
    source: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, source: str = "") -> AgentDefinition:
        retry_raw = data.get("retry") or {}
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            group=str(data.get("group", "")),
            version=int(data.get("version", 1)),
            purpose=str(data.get("purpose", "")),
            instructions=str(data.get("instructions", "")),
            execution=str(data.get("execution", "llm")),
            input_schema=data.get("input_schema") or {},
            output_schema=data.get("output_schema") or {},
            allowed_tools=tuple(data.get("allowed_tools") or ()),
            forbidden_actions=tuple(data.get("forbidden_actions") or ()),
            timeout_seconds=float(data.get("timeout_seconds", 120)),
            retry=RetryPolicy(
                max_attempts=int(retry_raw.get("max_attempts", 1)),
                backoff_seconds=float(retry_raw.get("backoff_seconds", 1.0)),
            ),
            tests=tuple(data.get("tests") or ()),
            examples=data.get("examples") or {},
            source=source,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "group": self.group,
            "version": self.version,
            "purpose": self.purpose,
            "instructions": self.instructions,
            "execution": self.execution,
            "allowed_tools": list(self.allowed_tools),
            "forbidden_actions": list(self.forbidden_actions),
            "timeout_seconds": self.timeout_seconds,
            "retry": {
                "max_attempts": self.retry.max_attempts,
                "backoff_seconds": self.retry.backoff_seconds,
            },
            "tests": list(self.tests),
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
        }


class AgentRegistry:
    def __init__(self, agents: dict[str, AgentDefinition]) -> None:
        self._agents = dict(agents)

    @classmethod
    def load(cls, agent_dir: str | Path) -> AgentRegistry:
        directory = Path(agent_dir)
        if not directory.is_dir():
            raise AgentContractError(
                f"Agent definition directory not found: {directory}",
                hint="Restore config/agents/ from the repository.",
            )
        agents: dict[str, AgentDefinition] = {}
        problems: list[str] = []
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                problems.append(f"{path.name}: invalid JSON ({exc})")
                continue
            issues = validate_agent_contract_definition(data)
            if issues:
                problems.append(f"{path.name}: " + "; ".join(issues))
                continue
            definition = AgentDefinition.from_dict(data, source=path.name)
            if definition.id in agents:
                problems.append(f"{path.name}: duplicate id {definition.id}")
                continue
            agents[definition.id] = definition

        if problems:
            raise AgentContractError(
                "Invalid agent definitions:\n  " + "\n  ".join(problems),
                hint="Every role needs id, name, purpose, instructions, schemas, tools, "
                "forbidden actions, timeout, retry policy, and tests.",
            )
        if not agents:
            raise AgentContractError(f"No agent definitions found in {directory}.")
        return cls(agents)

    def get(self, agent_id: str) -> AgentDefinition:
        key = agent_id.strip().upper()
        if key not in self._agents:
            raise UsageError(
                f"Unknown agent '{agent_id}'.",
                hint="Run 'mahi agents list' to see valid role IDs.",
            )
        return self._agents[key]

    def list(self, group: str | None = None) -> list[AgentDefinition]:
        agents = sorted(self._agents.values(), key=lambda a: a.id)
        if group:
            agents = [a for a in agents if a.group.lower() == group.lower()]
        return agents

    def groups(self) -> dict[str, list[AgentDefinition]]:
        grouped: dict[str, list[AgentDefinition]] = {}
        for agent in self.list():
            grouped.setdefault(agent.group, []).append(agent)
        return grouped

    def validate_all(self) -> list[str]:
        """Re-validate loaded definitions and their sample inputs/outputs."""
        from app.agents.schemas import validate

        problems: list[str] = []
        for agent in self.list():
            sample = agent.examples or {}
            if sample.get("input") is not None:
                problems.extend(
                    f"{agent.id} sample input: {e}"
                    for e in validate(sample["input"], agent.input_schema)
                )
            if sample.get("output") is not None:
                problems.extend(
                    f"{agent.id} sample output: {e}"
                    for e in validate(sample["output"], agent.output_schema)
                )
        return problems

    def __len__(self) -> int:
        return len(self._agents)

    def __contains__(self, agent_id: object) -> bool:
        return isinstance(agent_id, str) and agent_id.upper() in self._agents
