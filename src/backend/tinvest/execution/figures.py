"""Real-chart saving and deterministic results-folder layout.

Only Matplotlib PNG files belong in a run results folder: no CSV, txt or
meta.json. Metadata already lives in the persisted ``Run`` record and in the
``real_charts`` artifact, so duplicating it on disk would only drift.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

#: Windows device names that cannot be used as a path component.
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
_SAFE_RE = re.compile(r"[^A-Za-z0-9А-Яа-яЁё_-]+")
_UNDERSCORES_RE = re.compile(r"_+")
_MOSCOW = ZoneInfo("Europe/Moscow")

#: Prefix/key shared by all chart-saving callbacks.
REAL_CHARTS_KIND = "real_charts"


def slugify_name(name: str | None) -> str:
    """Make a safe, readable path component for a chat/session name.

    Keeps Latin/Cyrillic letters, digits, ``_`` and ``-``; collapses repeated
    underscores; trims to 40 chars; guards Windows-reserved names and
    ``..``/trailing dots/spaces. An empty result means "no usable name".
    """
    raw = str(name or "").strip()
    if not raw:
        return ""
    cleaned = _SAFE_RE.sub("_", raw)
    cleaned = _UNDERSCORES_RE.sub("_", cleaned).strip("._- ")
    cleaned = cleaned[:40].strip("._- ")
    if not cleaned or cleaned in {".", ".."}:
        return ""
    if cleaned.upper() in _WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"[:40]
    return cleaned


def session_folder_name(chat_id: str | None, session_name: str | None) -> str:
    """Folder for one chat session; API runs (no chat) go to ``api``."""
    if not chat_id:
        return "api"
    short_id = str(chat_id)[:8]
    slug = slugify_name(session_name)
    if not slug:
        return short_id
    return f"{slug}_{short_id}"


def run_folder_name(
    created_at: datetime,
    experiment: str,
    run_id: str,
) -> str:
    """``YYYYMMDD_HHMMSS_<experiment>_<run_id[:8]>`` in Moscow time."""
    stamp = created_at
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    local = stamp.astimezone(_MOSCOW)
    experiment_part = slugify_name(experiment) or "run"
    return f"{local.strftime('%Y%m%d_%H%M%S')}_{experiment_part}_{str(run_id)[:8]}"


def results_dir_for(run: Any, results_root: Path) -> Path:
    """Deterministic run results path derived only from persisted Run fields."""
    session = session_folder_name(getattr(run, "chat_id", None), getattr(run, "session_name", None))
    folder = run_folder_name(run.created_at, run.experiment, run.id)
    return Path(results_root) / session / folder


def has_save_charts(run: Any) -> bool | None:
    """Compatibility predicate for a run flag."""
    return bool(getattr(run, "save_charts", True))


def figure_files(out_dir: Path) -> list[str]:
    """Actual PNG file names currently present in ``out_dir``."""
    directory = Path(out_dir)
    if not directory.is_dir():
        return []
    return sorted(path.name for path in directory.glob("*.png") if path.is_file())


def remove_empty_dir(path: Path) -> None:
    """Best-effort removal of an empty directory."""
    try:
        Path(path).rmdir()
    except OSError:
        return


def append_message(result: dict[str, Any], note: str | None) -> None:
    """Append a warning to ``result['message']`` preserving an existing text."""
    text = (note or "").strip()
    if not text:
        return
    existing = result.get("message")
    result["message"] = f"{existing} {text}" if existing else text


def save_analysis_figures(analysis: Any, out_dir: Path) -> list[str]:
    """Run ``analysis.plot()`` and return the actual PNG files it created.

    Figures are always closed in ``finally`` (including any leftover pyplot
    figures, so a worker never leaks axes between runs). If nothing was written
    an empty directory is removed. Exceptions from ``plot()`` propagate to the
    caller, which classifies them as partial/error and keeps any PNGs that were
    already written.
    """
    import matplotlib.pyplot as plt  # lazy: matplotlib must not load for demo without saving

    out_dir = Path(out_dir)
    fig = None
    try:
        fig = analysis.plot()
    finally:
        if fig is not None:
            try:
                plt.close(fig)
            except Exception:  # noqa: BLE001 — cleanup must never hide the real error
                pass
        for number in list(plt.get_fignums()):
            try:
                plt.close(number)
            except Exception:  # noqa: BLE001
                pass
    files = figure_files(out_dir)
    if not files:
        remove_empty_dir(out_dir)
    return files


def chart_artifact(
    out_dir: Path,
    *,
    status: str,
    files: list[str],
    error: str | None = None,
) -> dict[str, Any]:
    """Build the ``real_charts`` artifact payload."""
    artifact: dict[str, Any] = {
        "kind": REAL_CHARTS_KIND,
        "status": status,
        "path": str(out_dir),
        "files": list(files),
        "n_files": len(files),
    }
    if error is not None:
        artifact["error"] = error
    return artifact


def chart_warning(status: str, *, n_files: int = 0, error: str | None = None) -> str | None:
    """User-facing yellow warning when charts were not fully written."""
    detail = (error or "").strip()
    if status == "written":
        return None
    if status == "empty":
        return "Графики не построены: нет ни одного PNG (возможно, данных недостаточно)."
    if status == "partial":
        suffix = f": {detail}" if detail else ""
        return f"⚠ Не удалось создать все графики ({n_files} PNG){suffix}"
    suffix = f": {detail}" if detail else ""
    return f"⚠ Не удалось создать графики{suffix}"


__all__ = [
    "REAL_CHARTS_KIND",
    "append_message",
    "chart_artifact",
    "chart_warning",
    "figure_files",
    "has_save_charts",
    "remove_empty_dir",
    "results_dir_for",
    "run_folder_name",
    "save_analysis_figures",
    "session_folder_name",
    "slugify_name",
]
