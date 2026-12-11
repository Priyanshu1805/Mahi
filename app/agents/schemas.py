"""A small JSON-Schema subset validator (no third-party dependency).

Supported keywords: type, required, properties, additionalProperties, items,
enum, minLength, maxLength, minItems, maxItems, minimum, maximum.
"""

from __future__ import annotations

from typing import Any

from app.core.errors import SchemaValidationError

_TYPE_MAP: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
}


def _check_type(value: Any, expected: str) -> bool:
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    types = _TYPE_MAP.get(expected)
    return types is not None and isinstance(value, types)


def validate(instance: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    errors: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path}: schema must be an object"]

    expected = schema.get("type")
    if expected is not None:
        options = expected if isinstance(expected, list) else [expected]
        if not any(_check_type(instance, str(option)) for option in options):
            errors.append(
                f"{path}: expected {'/'.join(str(o) for o in options)}, "
                f"got {type(instance).__name__}"
            )
            return errors

    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: value {instance!r} not in {schema['enum']}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < int(schema["minLength"]):
            errors.append(f"{path}: shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(instance) > int(schema["maxLength"]):
            errors.append(f"{path}: longer than maxLength {schema['maxLength']}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above maximum {schema['maximum']}")

    if isinstance(instance, dict):
        required = schema.get("required", [])
        for key in required:
            if key not in instance:
                errors.append(f"{path}: missing required property '{key}'")
        properties = schema.get("properties", {})
        for key, value in instance.items():
            if key in properties:
                errors.extend(validate(value, properties[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected property '{key}'")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < int(schema["minItems"]):
            errors.append(f"{path}: fewer than minItems {schema['minItems']}")
        if "maxItems" in schema and len(instance) > int(schema["maxItems"]):
            errors.append(f"{path}: more than maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(instance):
                errors.extend(validate(item, item_schema, f"{path}[{index}]"))

    return errors


def validate_or_raise(
    instance: Any, schema: dict[str, Any], *, context: str = "value"
) -> None:
    errors = validate(instance, schema)
    if errors:
        raise SchemaValidationError(
            f"{context} does not match its schema: " + "; ".join(errors[:8]),
            hint="This is a bug or an invalid model response; the step was not accepted.",
        )


def validate_agent_contract_definition(definition: dict[str, Any]) -> list[str]:
    """Check the structure every agent definition must satisfy."""
    problems: list[str] = []
    for key in ("id", "name", "group", "purpose", "instructions"):
        if not isinstance(definition.get(key), str) or not definition[key].strip():
            problems.append(f"missing or empty '{key}'")
    agent_id = definition.get("id", "")
    if not (isinstance(agent_id, str) and len(agent_id) == 3 and agent_id[0] == "A" and agent_id[1:].isdigit()):
        problems.append("id must look like A01..A20")

    for schema_key in ("input_schema", "output_schema"):
        schema = definition.get(schema_key)
        if not isinstance(schema, dict) or schema.get("type") != "object":
            problems.append(f"{schema_key} must be an object schema")
            continue
        if not isinstance(schema.get("properties"), dict) or not schema["properties"]:
            problems.append(f"{schema_key} needs non-empty properties")
        required = schema.get("required")
        if not isinstance(required, list) or not required:
            problems.append(f"{schema_key} needs a required list")

    tools = definition.get("allowed_tools")
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        problems.append("allowed_tools must be a list of strings")

    forbidden = definition.get("forbidden_actions")
    if not isinstance(forbidden, list) or not forbidden:
        problems.append("forbidden_actions must be a non-empty list")

    timeout = definition.get("timeout_seconds")
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        problems.append("timeout_seconds must be positive")

    retry = definition.get("retry")
    if not isinstance(retry, dict) or not isinstance(retry.get("max_attempts"), int):
        problems.append("retry must define an integer max_attempts")
    elif retry["max_attempts"] < 1:
        problems.append("retry.max_attempts must be at least 1")

    tests = definition.get("tests")
    if not isinstance(tests, list) or not tests:
        problems.append("tests must be a non-empty list")

    execution = definition.get("execution", "llm")
    if execution not in {"llm", "tool", "llm_optional"}:
        problems.append("execution must be one of llm, tool, llm_optional")

    return problems
