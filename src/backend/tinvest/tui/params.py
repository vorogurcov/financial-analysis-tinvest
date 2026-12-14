"""Parameter parsing and defaults shared by the TUI form and slash commands."""

from __future__ import annotations

from dataclasses import asdict
import difflib
import math
from typing import Any

from tinvest.catalog import (
    SAMPLE_FIELDS,
    experiment_defaults,
    get_experiment,
    sample_defaults,
)
from tinvest.execution.period import parse_date


def parse_field(spec: dict[str, Any], raw: str) -> tuple[Any, str | None]:
    """Parse one text input and validate it against its ``FieldSpec``.

    Validation order: type → bounds → ``step`` grid → closed options. ``step``
    is measured from ``min`` when present, otherwise from zero; float
    comparison uses ``math.isclose`` so ``0.05`` with ``step=0.001`` does not
    fail on binary rounding.
    """
    label = spec.get("label") or spec.get("name") or "параметр"
    field_type = spec.get("type", "string")
    text = (raw or "").strip()
    required = bool(spec.get("required", True))

    if not text:
        if field_type == "date":
            if not required:
                return None, None
            return None, f"{label}: значение обязательно"
        if not required:
            if field_type == "string":
                return "", None
            if "default" in spec:
                return spec["default"], None
            return None, None
        if "default" in spec:
            return spec["default"], None
        return None, f"{label}: значение обязательно"

    if field_type == "date":
        try:
            value = parse_date(text).isoformat()
        except ValueError as exc:
            return None, str(exc)
        return value, None
    if field_type == "integer":
        try:
            value: Any = int(text)
        except ValueError:
            return None, f"{label}: нужно целое число"
    elif field_type == "number":
        try:
            value = float(text.replace(",", "."))
        except ValueError:
            return None, f"{label}: нужно число"
    else:
        value = text

    minimum = spec.get("min")
    maximum = spec.get("max")
    step = spec.get("step")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if minimum is not None and value < minimum:
            return None, f"{label}: минимум {minimum}"
        if maximum is not None and value > maximum:
            return None, f"{label}: максимум {maximum}"
        if step:
            base = minimum if minimum is not None else 0
            steps = (value - base) / step
            if not math.isclose(steps, round(steps), rel_tol=1e-9, abs_tol=1e-9):
                return None, f"{label}: значение должно быть кратно шагу {step}"

    if field_type == "string":
        if spec.get("uppercase"):
            value = value.upper()
        options = spec.get("options")
        if options and value not in options:
            return None, f"{label}: допустимо {', '.join(str(item) for item in options)}"

    return value, None


def visible_fields(fields: list[dict[str, Any]], values: dict[str, Any]) -> list[dict[str, Any]]:
    """Drop fields whose ``visible_if`` condition is currently false."""
    visible: list[dict[str, Any]] = []
    for field in fields:
        condition = field.get("visible_if") or {}
        if all(values.get(name) == expected for name, expected in condition.items()):
            visible.append(field)
    return visible


def field_by_name(experiment_id: str, name: str) -> dict[str, Any] | None:
    experiment = get_experiment(experiment_id)
    if experiment is None:
        return None
    for field in experiment.get("fields") or []:
        if field.get("name") == name:
            return field
    return None


def sample_field_by_name(name: str) -> dict[str, Any] | None:
    for field in SAMPLE_FIELDS:
        if field.name == name:
            return asdict(field)
    return None


def defaults(experiment_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Sample and experiment defaults for a fresh chat."""
    return sample_defaults(), experiment_defaults(experiment_id)


def split_key(key: str, experiment_id: str) -> tuple[str, str] | None:
    """Resolve a user key to ``(section, name)``.

    Accepted forms: ``sample.min_bars``, ``<experiment>.horizon`` and a
    bare ``horizon`` (experiment first, then sample). Returns ``None`` when the
    key is unknown in both sections.
    """
    cleaned = key.strip()
    if not cleaned:
        return None
    if "." in cleaned:
        prefix, name = cleaned.split(".", 1)
        if prefix == "sample" and sample_field_by_name(name) is not None:
            return ("sample", name)
        if prefix == experiment_id and field_by_name(experiment_id, name) is not None:
            return ("param", name)
        return None
    if field_by_name(experiment_id, cleaned) is not None:
        return ("param", cleaned)
    if sample_field_by_name(cleaned) is not None:
        return ("sample", cleaned)
    return None


def parameter_keys(experiment_id: str) -> list[str]:
    """Completion keys for ``/set`` and ``/params set``."""
    keys = [f"sample.{field.name}" for field in SAMPLE_FIELDS]
    experiment = get_experiment(experiment_id)
    if experiment is not None:
        keys.extend(
            f"{experiment_id}.{field['name']}" for field in experiment.get("fields") or []
        )
    return keys


def suggest_key(key: str, experiment_id: str) -> str | None:
    matches = difflib.get_close_matches(key, parameter_keys(experiment_id), n=1, cutoff=0.5)
    if not matches:
        return None
    return matches[0]


def format_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "да" if value else "нет"
    return str(value)


def params_table_rows(
    experiment_id: str,
    sample: dict[str, Any],
    params: dict[str, Any],
    *,
    portfolio: str = "",
) -> list[list[str]]:
    """Rows of the `/params show` table; the active portfolio comes first.

    The portfolio is context, not a sample field: it is set by `/portfolio`,
    so it is shown but never parsed back into ``sample``.
    """
    experiment = get_experiment(experiment_id)
    rows: list[list[str]] = []
    if portfolio:
        rows.append(["portfolio", portfolio])
    for field in SAMPLE_FIELDS:
        rows.append([f"sample.{field.name}", format_value(sample.get(field.name, field.default))])
    for field in (experiment or {}).get("fields") or []:
        name = str(field.get("name"))
        rows.append([name, format_value(params.get(name, field.get("default")))])
    return rows
