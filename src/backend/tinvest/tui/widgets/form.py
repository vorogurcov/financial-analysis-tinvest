"""Form generated from the backend ``FieldSpec`` catalog."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Checkbox, Input, Label, Static

from tinvest.catalog import SAMPLE_FIELDS


def parse_field(spec: dict[str, Any], raw: str) -> tuple[Any, str | None]:
    """Parse one text input and validate it against ``FieldSpec`` bounds."""
    label = spec.get("label") or spec.get("name") or "параметр"
    field_type = spec.get("type", "string")
    text = (raw or "").strip()
    if not text:
        if field_type == "string" and not spec.get("required", True):
            return "", None
        if "default" in spec:
            return spec["default"], None
        return None, f"{label}: значение обязательно"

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
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if minimum is not None and value < minimum:
            return None, f"{label}: минимум {minimum}"
        if maximum is not None and value > maximum:
            return None, f"{label}: максимум {maximum}"
    return value, None


class ParameterForm(VerticalScroll):
    """Sample + experiment parameters with validation on read."""

    def __init__(self, experiment: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.experiment = experiment
        self.sample_fields = [asdict(field) for field in SAMPLE_FIELDS]

    def compose(self) -> ComposeResult:
        yield from self._widgets()

    def _widgets(self) -> list[Any]:
        widgets: list[Any] = [Static("ВЫБОРКА", classes="section")]
        for spec in self.sample_fields:
            widgets.extend(self._field(spec, "sample"))
        widgets.append(Static("ПАРАМЕТРЫ ЭКСПЕРИМЕНТА", classes="section"))
        fields = self.experiment.get("fields") or []
        if not fields:
            widgets.append(Static("У этого эксперимента нет дополнительных параметров.", classes="hint"))
        for spec in fields:
            widgets.extend(self._field(spec, "param"))
        if self.experiment.get("id") == "correlation":
            widgets.append(Static("СРАВНЕНИЕ С РЫНКОМ", classes="section"))
            widgets.append(
                Checkbox(
                    "Сравнить с равновзвешенным рынком",
                    value=False,
                    id="param-compare",
                )
            )
            widgets.append(Input(placeholder="Тикер, например SBER", id="param-ticker"))
        return widgets

    def _field(self, spec: dict[str, Any], prefix: str) -> list[Any]:
        field_id = f"{prefix}-{spec['name']}"
        field_type = spec.get("type", "string")
        default = spec.get("default")
        if field_type == "boolean":
            return [Checkbox(str(spec["label"]), value=bool(default), id=field_id)]
        input_type = "integer" if field_type == "integer" else "number" if field_type == "number" else "text"
        return [
            Label(str(spec["label"]), classes="field-label"),
            Input(
                value="" if default is None else str(default),
                id=field_id,
                type=input_type,
                classes="field",
            ),
        ]

    async def set_experiment(self, experiment: dict[str, Any]) -> None:
        self.experiment = experiment
        await self.remove_children()
        await self.mount_all(self._widgets())

    def values(self) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        errors: list[str] = []
        sample = self._read_fields(self.sample_fields, "sample", errors)
        params = self._read_fields(self.experiment.get("fields") or [], "param", errors)
        if self.experiment.get("id") == "correlation":
            compare = self.query_one("#param-compare", Checkbox).value
            ticker = self.query_one("#param-ticker", Input).value.strip().upper()
            params["compare"] = bool(compare)
            if compare:
                if ticker:
                    params["ticker"] = ticker
                else:
                    errors.append("Сравнение с рынком: укажите тикер")
        return sample, params, errors

    def _read_fields(
        self,
        fields: list[dict[str, Any]],
        prefix: str,
        errors: list[str],
    ) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for spec in fields:
            field_id = f"{prefix}-{spec['name']}"
            if spec.get("type") == "boolean":
                try:
                    values[spec["name"]] = self.query_one(f"#{field_id}", Checkbox).value
                except Exception:
                    values[spec["name"]] = bool(spec.get("default"))
                continue
            try:
                widget = self.query_one(f"#{field_id}", Input)
            except Exception:
                values[spec["name"]] = spec.get("default")
                continue
            value, error = parse_field(spec, widget.value)
            if error:
                errors.append(error)
            values[spec["name"]] = value
        return values

    async def apply_values(
        self,
        *,
        sample: dict[str, Any] | None,
        params: dict[str, Any] | None,
    ) -> None:
        sample = sample or {}
        params = params or {}
        for spec in self.sample_fields:
            if spec.get("type") == "boolean":
                if spec["name"] in sample:
                    self.query_one(f"#sample-{spec['name']}", Checkbox).value = bool(sample[spec["name"]])
                continue
            widget = self.query_one(f"#sample-{spec['name']}", Input)
            if spec["name"] in sample:
                widget.value = str(sample[spec["name"]])
        for spec in self.experiment.get("fields") or []:
            field_id = f"#param-{spec['name']}"
            if spec.get("type") == "boolean":
                self.query_one(field_id, Checkbox).value = bool(params.get(spec["name"], spec.get("default")))
            else:
                self.query_one(field_id, Input).value = str(params.get(spec["name"], spec.get("default", "")))
        if self.experiment.get("id") == "correlation":
            self.query_one("#param-compare", Checkbox).value = bool(params.get("compare"))
            self.query_one("#param-ticker", Input).value = str(params.get("ticker") or "")

    def focus_first(self) -> None:
        inputs = list(self.query(Input))
        if inputs:
            inputs[0].focus()
