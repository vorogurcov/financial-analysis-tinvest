"""Modal parameter form generated from the shared ``FieldSpec`` catalog."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Select, Static

from tinvest.catalog import SAMPLE_FIELDS, get_experiment
from tinvest.execution.period import resolve_period
from tinvest.tui.params import parse_field, visible_fields


class ParamFormScreen(ModalScreen[tuple[dict[str, Any], dict[str, Any]] | None]):
    BINDINGS = [Binding("escape", "cancel", "Отмена")]

    DEFAULT_CSS = """
    ParamFormScreen {
        align: center middle;
        background: $background 60%;
    }
    ParamFormScreen > #param-box {
        width: 90;
        max-width: 95%;
        height: 85%;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    ParamFormScreen #param-title {
        height: auto;
        margin-bottom: 1;
    }
    ParamFormScreen #param-fields {
        height: 1fr;
    }
    ParamFormScreen .param-group {
        margin-top: 1;
        text-style: bold;
        color: $accent;
    }
    ParamFormScreen .param-label {
        margin-top: 1;
        color: $text-muted;
    }
    ParamFormScreen .param-help {
        height: auto;
        color: $text-muted;
    }
    ParamFormScreen Input, ParamFormScreen Select, ParamFormScreen Checkbox {
        margin-bottom: 0;
    }
    ParamFormScreen #param-error {
        height: auto;
        color: $error;
        margin-top: 1;
    }
    ParamFormScreen #param-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }
    ParamFormScreen Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        experiment_id: str,
        sample: dict[str, Any],
        params: dict[str, Any],
        *,
        ticker_options: tuple[tuple[str, str], ...] = (),
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.experiment_id = experiment_id
        self.experiment = get_experiment(experiment_id) or {"id": experiment_id, "title": experiment_id, "fields": []}
        self.sample = dict(sample)
        self.params = dict(params)
        self.ticker_options = ticker_options
        self.sample_fields = [asdict(field) for field in SAMPLE_FIELDS]
        self.param_fields = list(self.experiment.get("fields") or [])
        self._widgets: dict[tuple[str, str], Any] = {}
        self._labels: dict[tuple[str, str], list[Any]] = {}

    def compose(self) -> ComposeResult:
        title = str(self.experiment.get("title") or self.experiment_id)
        with Vertical(id="param-box"):
            yield Static(
                f"{title} · {self.experiment_id} · параметры (Enter не сохраняет, используйте кнопку)",
                id="param-title",
            )
            with VerticalScroll(id="param-fields"):
                pass
            yield Static("", id="param-error")
            with Horizontal(id="param-buttons"):
                yield Button("Сохранить", id="param-save", variant="primary")
                yield Button("Отмена", id="param-cancel")

    async def on_mount(self) -> None:
        widgets: list[Any] = []
        widgets.extend(self._section("Выборка", self.sample_fields, "sample", "sample"))
        groups: dict[str, list[dict[str, Any]]] = {}
        for field in self.param_fields:
            groups.setdefault(str(field.get("group") or "Параметры эксперимента"), []).append(field)
        for group, fields in groups.items():
            widgets.extend(self._section(group, fields, "param", "param"))
        container = self.query_one("#param-fields", VerticalScroll)
        await container.mount_all(widgets)
        self._apply_visibility()
        inputs = [widget for widget in self._widgets.values() if isinstance(widget, Input)]
        if inputs:
            inputs[0].focus()

    def _section(
        self,
        title: str,
        fields: list[dict[str, Any]],
        prefix: str,
        section: str,
    ) -> list[Any]:
        widgets: list[Any] = [Static(title, classes="param-group")]
        for spec in fields:
            name = str(spec["name"])
            key = (section, name)
            extras: list[Any] = []
            # A checkbox already renders its own label; other widgets need one.
            if spec.get("type") != "boolean":
                label = Static(str(spec.get("label") or name), classes="param-label")
                widgets.append(label)
                extras.append(label)
            widget = self._build_widget(spec, prefix, section)
            widgets.append(widget)
            if spec.get("help"):
                help_widget = Static(str(spec["help"]), classes="param-help")
                widgets.append(help_widget)
                extras.append(help_widget)
            self._widgets[key] = widget
            self._labels[key] = extras
        return widgets

    def _build_widget(self, spec: dict[str, Any], prefix: str, section: str) -> Any:
        name = str(spec["name"])
        widget_id = f"pf-{prefix}-{name}"
        value = (self.sample if section == "sample" else self.params).get(name, spec.get("default"))
        if spec.get("type") == "boolean":
            return Checkbox(str(spec.get("label") or name), value=bool(value), id=widget_id)
        if name == "ticker" and self.ticker_options:
            choices = [f"{ticker} — {company}" for ticker, company in self.ticker_options]
            values = [ticker for ticker, _ in self.ticker_options]
            current = str(value or "")
            if current and current not in values:
                values.insert(0, current)
                choices.insert(0, current)
            index = values.index(current) if current in values else 0
            return Select(
                list(zip(choices, values)),
                value=values[index] if values else None,
                allow_blank=not values,
                id=widget_id,
            )
        input_type = (
            "integer"
            if spec.get("type") == "integer"
            else "number"
            if spec.get("type") == "number"
            else "text"
        )
        placeholder = "ГГГГ-ММ-ДД" if spec.get("type") == "date" else None
        kwargs: dict[str, Any] = {
            "value": "" if value is None else str(value),
            "id": widget_id,
            "type": input_type,
        }
        if placeholder:
            kwargs["placeholder"] = placeholder
        return Input(**kwargs)

    def _value_of(self, section: str, name: str) -> Any:
        widget = self._widgets.get((section, name))
        if widget is None:
            return None
        if isinstance(widget, Checkbox):
            return widget.value
        if isinstance(widget, Select):
            return widget.value
        if isinstance(widget, Input):
            return widget.value
        return None

    def _current_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for (_section, name), widget in self._widgets.items():
            values[name] = self._value_of(_section, name)
        return values

    def _apply_visibility(self) -> None:
        values = self._current_values()
        for (section, name), widget in self._widgets.items():
            spec = self._spec(section, name)
            if spec is None:
                continue
            condition = spec.get("visible_if") or {}
            visible = all(values.get(key) == expected for key, expected in condition.items())
            widget.display = visible
            for extra in self._labels.get((section, name), []):
                extra.display = visible

    def _spec(self, section: str, name: str) -> dict[str, Any] | None:
        fields = self.sample_fields if section == "sample" else self.param_fields
        for field in fields:
            if field.get("name") == name:
                return field
        return None

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        event.stop()
        self._apply_visibility()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "param-cancel":
            self.dismiss(None)
            return
        self._save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _save(self) -> None:
        error_label = self.query_one("#param-error", Static)
        errors: list[str] = []
        first_error: Any = None
        sample = dict(self.sample)
        params = dict(self.params)
        values = self._current_values()
        sample_parse_error = False

        for section, target, fields in (
            ("sample", sample, self.sample_fields),
            ("param", params, self.param_fields),
        ):
            for spec in visible_fields(fields, values):
                name = str(spec["name"])
                widget = self._widgets.get((section, name))
                if widget is None or not widget.display:
                    continue
                if spec.get("type") == "boolean":
                    target[name] = bool(widget.value)
                    continue
                if isinstance(widget, Select):
                    value = widget.value
                    if value is None or value == Select.BLANK:
                        errors.append(f"{spec.get('label') or name}: выберите значение")
                        first_error = first_error or widget
                        if section == "sample":
                            sample_parse_error = True
                        continue
                    target[name] = str(value)
                    continue
                value, error = parse_field(spec, widget.value)
                if error:
                    errors.append(error)
                    first_error = first_error or widget
                    if section == "sample":
                        sample_parse_error = True
                    continue
                target[name] = value

        if not sample_parse_error:
            try:
                resolve_period(sample)
            except ValueError as exc:
                errors.append(str(exc))
                period_widget = None
                message = str(exc)
                if "Конец" in message or "будущем" in message:
                    period_widget = self._widgets.get(("sample", "end_date"))
                if period_widget is None:
                    period_widget = self._widgets.get(("sample", "start_date"))
                first_error = first_error or period_widget

        if (
            self.experiment_id == "correlation"
            and params.get("compare")
            and not str(params.get("ticker") or "").strip()
        ):
            errors.append("Сравнение с рынком: укажите тикер")
            ticker_widget = self._widgets.get(("param", "ticker"))
            if ticker_widget is not None:
                ticker_widget.display = True
                first_error = first_error or ticker_widget

        if errors:
            error_label.update("\n".join(f"✗ {message}" for message in errors))
            if first_error is not None:
                first_error.focus()
            return

        self.dismiss((sample, params))
