"""Tests for terminal renderers (no Textual, no network)."""

from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console

from tinvest.tui.render import render_chart, render_summary, summary_lines


def _render(renderable, width: int = 80) -> str:
    output = StringIO()
    console = Console(file=output, width=width, force_terminal=False)
    console.print(renderable)
    return output.getvalue()


CHARTS = {
    "bar": {
        "id": "regimes",
        "title": "Regimes",
        "kind": "bar",
        "categories": ["low", "mid", "high"],
        "values": [0.2, 0.5, 0.8],
    },
    "bar_series": {
        "id": "importance",
        "title": "Importance",
        "kind": "bar",
        "categories": ["a", "b"],
        "series": [{"name": "s", "values": [0.3, 0.1]}],
    },
    "grouped_bar": {
        "id": "reject",
        "title": "Reject",
        "kind": "grouped_bar",
        "categories": ["x", "y"],
        "groups": [{"name": "raw", "values": [0.5, 0.2]}, {"name": "holm", "values": [0.3, 0.1]}],
    },
    "errorbar": {
        "id": "volume",
        "title": "Volume",
        "kind": "errorbar",
        "x": [1, 2, 3],
        "series": [
            {
                "name": "mean",
                "values": [0.01, 0.02, 0.03],
                "yerr_low": [0.001, 0.002, 0.003],
                "yerr_high": [0.001, 0.002, 0.003],
            }
        ],
    },
    "boxplot": {
        "id": "vol",
        "title": "Vol",
        "kind": "boxplot",
        "boxes": [
            {"label": "A", "min": 0.1, "q1": 0.2, "median": 0.3, "q3": 0.4, "max": 0.5},
            {"label": "B", "min": 0.2, "q1": 0.3, "median": 0.4, "q3": 0.5, "max": 0.6},
        ],
    },
    "histogram": {
        "id": "hist",
        "title": "Hist",
        "kind": "histogram",
        "bins": [
            {"x0": -1.0, "x1": -0.5, "density": 0.2},
            {"x0": -0.5, "x1": 0.0, "density": 0.5},
            {"x0": 0.0, "x1": 0.5, "density": 0.3},
        ],
        "reference_line": [{"x": 0, "y": 0.4}],
    },
    "heatmap": {
        "id": "heat",
        "title": "Heat",
        "kind": "heatmap",
        "matrix": [[1.0, 0.4], [0.4, 1.0]],
        "x_labels": ["A", "B"],
        "y_labels": ["A", "B"],
    },
    "heatmap_large": {
        "id": "heat_large",
        "title": "Heat large",
        "kind": "heatmap",
        "matrix": [[1.0 if i == j else (i - j) / 25 for j in range(25)] for i in range(25)],
        "x_labels": [f"T{i}" for i in range(25)],
        "y_labels": [f"T{i}" for i in range(25)],
    },
    "line": {
        "id": "acf",
        "title": "ACF",
        "kind": "line",
        "x": [1, 2, 3, 4],
        "series": [{"name": "returns", "values": [0.1, 0.05, 0.02, 0.0]}],
    },
    "line_series_x": {
        "id": "roc",
        "title": "ROC",
        "kind": "line",
        "series": [
            {"name": "ideal", "x": [0.0, 1.0], "values": [0.0, 1.0]},
            {"name": "hgb", "x": [0.0, 0.5, 1.0], "values": [0.0, 0.7, 1.0]},
        ],
    },
    "dual_line": {
        "id": "rolling",
        "title": "Rolling",
        "kind": "dual_line",
        "x": ["2025-01", "2025-02", "2025-03"],
        "series": [
            {"name": "corr", "values": [0.3, 0.4, 0.5]},
            {"name": "rv", "values": [0.2, 0.25, 0.3]},
        ],
    },
    "scatter": {
        "id": "scatter",
        "title": "Scatter",
        "kind": "scatter",
        "series": [{"name": "s", "x": [1, 2, 3, 4], "values": [1, 3, 2, 4]}],
    },
    "qq_grid": {
        "id": "qq",
        "title": "QQ",
        "kind": "qq_grid",
        "panels": [
            {
                "title": "A",
                "kind": "scatter",
                "series": [{"name": "A", "x": [-2, -1, 0, 1, 2], "values": [-2.1, -1.0, 0.1, 1.0, 2.2]}],
            },
            {
                "title": "B",
                "kind": "scatter",
                "series": [{"name": "B", "x": [-2, -1, 0, 1, 2], "values": [-2.3, -0.9, 0.0, 1.1, 2.0]}],
            },
        ],
    },
}


@pytest.mark.parametrize("name", list(CHARTS))
@pytest.mark.parametrize("width", [80, 40])
def test_every_chart_kind_renders(name: str, width: int) -> None:
    output = _render(render_chart(CHARTS[name], width=width, height=20), width=width)
    assert output.strip()
    assert CHARTS[name]["title"] in output


def test_empty_and_nonfinite_payloads_do_not_crash() -> None:
    specs = [
        {"id": "x", "title": "Empty bar", "kind": "bar"},
        {"id": "x", "title": "Empty hist", "kind": "histogram"},
        {"id": "x", "title": "Empty heat", "kind": "heatmap"},
        {"id": "x", "title": "Empty boxes", "kind": "boxplot"},
        {"id": "x", "title": "Empty qq", "kind": "qq_grid"},
        {"id": "x", "title": "Nans", "kind": "line", "series": [{"name": "s", "values": [None, float("nan"), 1.0]}]},
        {
            "id": "x",
            "title": "All nan",
            "kind": "scatter",
            "series": [{"name": "s", "x": [1, 2], "values": [None, float("inf")]}],
        },
        {"id": "x", "title": "Unknown", "kind": "new_kind", "value": 1},
    ]
    for spec in specs:
        assert _render(render_chart(spec, width=60, height=16), width=60).strip()


def test_summary_dict_and_list() -> None:
    mapping = render_summary(
        {
            "n_tickers": 48,
            "median_ann_vol": 0.312,
            "compare": {"alpha": 0.0001, "beta": 0.9},
        },
        message="Данные ограничены",
    )
    text = _render(mapping, width=80)
    assert "Тикеров" in text
    assert "Сравнение с рынком" in text
    assert "Данные ограничены" in text

    records = render_summary([{"test": "ARCH", "p": 0.01}, {"test": "LB", "p": 0.2}])
    text = _render(records, width=80)
    assert "ARCH" in text
    assert "LB" in text


def test_summary_lines_are_plain_metric_value_pairs() -> None:
    lines = summary_lines(
        {
            "n_tickers": 48,
            "mean_pair_corr": 0.4,
            "gate_passed": True,
            "compare": {"alpha": 0.05, "beta": 0.9},
        }
    )
    assert lines == [
        "Тикеров — 48",
        "Средняя попарная корреляция — 0.4",
        "Порог качества пройден — да",
        "Сравнение с рынком. Alpha — 0.05",
        "Сравнение с рынком. Beta — 0.9",
    ]
    assert summary_lines(None) == []
    assert summary_lines([]) == []


@pytest.mark.parametrize(
    "experiment",
    ["distribution", "volume", "correlation", "hypotheses", "vol_forecast"],
)
def test_demo_payloads_render_end_to_end(experiment: str) -> None:
    """The synthetic payload of every experiment must render in the feed."""
    from tinvest.tui.demo import demo_run_experiment

    payload = demo_run_experiment(
        experiment=experiment,
        token="",
        params={},
        sample={},
    )
    summary = render_summary(payload["summary"], message=payload.get("message"))
    assert _render(summary, width=80).strip()
    assert payload["charts"]
    for chart in payload["charts"]:
        assert _render(render_chart(chart, width=80, height=18), width=80).strip()


def test_demo_sample_meta_reflects_the_portfolio() -> None:
    from tinvest.portfolios.models import DEFAULT_PORTFOLIO_TICKERS
    from tinvest.tui.demo import demo_run_experiment

    default = demo_run_experiment(experiment="volume", token="", params={}, sample={})
    assert default["sample_meta"]["portfolio"]["id"] == "default"
    assert default["sample_meta"]["n_tickers"] == len(DEFAULT_PORTFOLIO_TICKERS) == 15
    assert default["sample_meta"]["n_rows"] == 15 * 720
    assert default["summary"]["n_tickers"] == 15

    custom = demo_run_experiment(
        experiment="distribution",
        token="",
        params={},
        sample={"portfolio": {"id": "x", "name": "мой", "tickers": ["sber", "gazp"]}},
    )
    assert custom["sample_meta"]["portfolio"] == {
        "id": "x",
        "name": "мой",
        "tickers": ["SBER", "GAZP"],
    }
    assert custom["sample_meta"]["n_tickers"] == 2
    assert custom["summary"]["n_tickers"] == 2

    # A hypotheses summary is a list and must be left untouched.
    hypotheses = demo_run_experiment(experiment="hypotheses", token="", params={}, sample={})
    assert isinstance(hypotheses["summary"], list)
    assert hypotheses["sample_meta"]["n_tickers"] == 15
