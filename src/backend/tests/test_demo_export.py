"""ChartSpec → PNG exporter for all ten kinds, plus demo saving."""

from __future__ import annotations

from pathlib import Path

import pytest

from tinvest.charts.export import export_charts
from tinvest.tui.demo import demo_run_experiment

ALL_CHARTS = [
    {
        "id": "line_chart",
        "title": "Line",
        "kind": "line",
        "x": [1, 2, 3],
        "series": [{"name": "s", "values": [1.0, 2.0, 1.5], "band_low": [0.5, 1.5, 1.0], "band_high": [1.5, 2.5, 2.0]}],
    },
    {
        "id": "hist",
        "title": "Hist",
        "kind": "histogram",
        "bins": [{"x0": -1.0, "x1": 0.0, "density": 0.3}, {"x0": 0.0, "x1": 1.0, "density": 0.5}],
        "reference_line": [{"x": -1.0, "y": 0.1}, {"x": 1.0, "y": 0.1}],
    },
    {
        "id": "scatter",
        "title": "Scatter",
        "kind": "scatter",
        "series": [{"name": "s", "x": [1, 2, 3], "values": [2, 3, 2.5]}],
        "reference_line": [{"x": 1, "y": 2}, {"x": 3, "y": 3}],
    },
    {
        "id": "box",
        "title": "Box",
        "kind": "boxplot",
        "boxes": [
            {"label": "A", "min": 0.1, "q1": 0.2, "median": 0.3, "q3": 0.4, "max": 0.9, "outliers": [1.2]},
            {"label": "B", "min": 0.2, "q1": 0.3, "median": 0.4, "q3": 0.5, "max": 0.8},
        ],
    },
    {
        "id": "err",
        "title": "Error",
        "kind": "errorbar",
        "x": [1, 2, 3],
        "series": [
            {
                "name": "mean",
                "values": [0.1, 0.2, 0.3],
                "yerr_low": [0.01, 0.02, 0.03],
                "yerr_high": [0.01, 0.02, 0.03],
            }
        ],
    },
    {
        "id": "heat",
        "title": "Heat",
        "kind": "heatmap",
        "matrix": [[1.0, 0.5], [0.5, 1.0]],
        "x_labels": ["A", "B"],
        "y_labels": ["A", "B"],
    },
    {
        "id": "dual",
        "title": "Dual",
        "kind": "dual_line",
        "x": ["2024-01", "2024-02", "2024-03"],
        "series": [
            {"name": "left", "axis": "left", "values": [0.1, 0.2, 0.3]},
            {"name": "right", "axis": "right", "values": [1.0, 1.1, 1.2]},
        ],
        "y_label_right": "right",
    },
    {
        "id": "bar",
        "title": "Bar",
        "kind": "bar",
        "categories": ["A", "B", "C"],
        "values": [0.1, 0.2, 0.3],
    },
    {
        "id": "grouped",
        "title": "Grouped",
        "kind": "grouped_bar",
        "categories": ["A", "B"],
        "groups": [
            {"name": "raw", "values": [0.1, 0.2]},
            {"name": "holm", "values": [0.05, 0.1]},
        ],
    },
    {
        "id": "qq",
        "title": "QQ",
        "kind": "qq_grid",
        "panels": [
            {"id": "p1", "title": "A", "kind": "scatter", "series": [{"name": "A", "x": [-1, 0, 1], "values": [-1, 0, 1]}]},
            {"id": "p2", "title": "B", "kind": "line", "x": [1, 2], "series": [{"name": "B", "values": [0, 1]}]},
        ],
    },
]


def test_all_ten_kinds_render_to_png(tmp_path: Path) -> None:
    out_dir = tmp_path / "charts"
    files = export_charts(ALL_CHARTS, out_dir)
    assert len(files) == 10
    assert all(name.endswith(".png") for name in files)
    assert sorted(path.name for path in out_dir.iterdir()) == files
    assert all(path.stat().st_size > 0 for path in out_dir.iterdir())


def test_unknown_kind_is_skipped_without_failing(tmp_path: Path) -> None:
    out_dir = tmp_path / "unknown"
    files = export_charts([{"id": "u", "title": "U", "kind": "new_kind", "value": 1}], out_dir)
    assert files == []
    assert not out_dir.exists()


def test_demo_saving_writes_only_png_and_emits_artifact(tmp_path: Path) -> None:
    out_dir = tmp_path / "demo"
    seen: list[dict] = []
    payload = demo_run_experiment(
        experiment="volume",
        token="",
        params={},
        sample={},
        results_dir=out_dir,
        on_artifact=seen.append,
    )
    assert out_dir.is_dir()
    files = sorted(path.name for path in out_dir.iterdir())
    assert files and all(name.endswith(".png") for name in files)
    assert not any(path.suffix in {".csv", ".txt", ".json"} for path in out_dir.iterdir())
    artifact = payload["artifacts"][-1]
    assert artifact["kind"] == "real_charts"
    assert artifact["status"] == "written"
    assert artifact["files"] == files
    assert seen and seen[-1]["kind"] == "real_charts"
    assert "Не удалось" not in (payload.get("message") or "")


@pytest.mark.parametrize(
    "experiment",
    ["distribution", "volume", "correlation", "hypotheses", "vol_forecast"],
)
def test_demo_payload_exports_every_experiment(tmp_path: Path, experiment: str) -> None:
    payload = demo_run_experiment(experiment=experiment, token="", params={}, sample={})
    out = tmp_path / experiment
    files = export_charts(payload["charts"], out)
    assert len(files) == len(payload["charts"])
