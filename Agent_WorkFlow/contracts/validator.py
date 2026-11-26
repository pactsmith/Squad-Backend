"""JSON Schema validator for SquadChat Agent Service decision contracts."""

from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, ValidationError

CONTRACTS_DIR = Path(__file__).resolve().parent

_FORMAT_CHECKER = FormatChecker()


@_FORMAT_CHECKER.checks("date-time", ValueError)
def _check_datetime(value: object) -> bool:
    if not isinstance(value, str) or ("T" not in value and "t" not in value):
        raise ValueError("date-time must contain a time separator 'T'")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("date-time must include timezone offset or 'Z'")
    return True


class ContractValidationError(ValueError):
    """Raised when a payload violates a SquadChat decision JSON Schema."""

    def __init__(self, schema_name: str, errors: list[str]) -> None:
        self.schema_name = schema_name
        self.errors = errors
        joined = "; ".join(errors)
        super().__init__(f"{schema_name} validation failed: {joined}")


@lru_cache(maxsize=4)
def load_schema(schema_filename: str) -> dict[str, Any]:
    path = CONTRACTS_DIR / schema_filename
    if not path.is_file():
        raise FileNotFoundError(f"Schema not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


@lru_cache(maxsize=4)
def _get_validator(schema_filename: str) -> Draft202012Validator:
    schema = load_schema(schema_filename)
    return Draft202012Validator(schema, format_checker=_FORMAT_CHECKER)


def _format_error(err: ValidationError) -> str:
    loc = ".".join(str(p) for p in err.absolute_path) or "<root>"
    return f"{loc}: {err.message}"


def validate_decision_input(payload: dict[str, Any]) -> None:
    """Validate an orchestrator input payload against contracts/decision_input.json."""
    validator = _get_validator("decision_input.json")
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        raise ContractValidationError(
            "decision_input.json",
            [_format_error(e) for e in errors],
        )


def validate_decision_output(payload: dict[str, Any]) -> None:
    """Validate an orchestrator output payload against contracts/decision_output.json."""
    validator = _get_validator("decision_output.json")
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    error_msgs = [_format_error(e) for e in errors]

    if payload.get("silenced") is True and payload.get("replies"):
        error_msgs.append("replies: must be empty when silenced is true")

    if error_msgs:
        raise ContractValidationError("decision_output.json", error_msgs)
