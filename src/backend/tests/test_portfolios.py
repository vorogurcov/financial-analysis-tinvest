"""Domain tests: ticker rules, the file store, self-heal and CRUD invariants."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tinvest.portfolios.controller import PortfolioController
from tinvest.portfolios.models import (
    DEFAULT_PORTFOLIO_ID,
    DEFAULT_PORTFOLIO_NAME,
    DEFAULT_PORTFOLIO_TICKERS,
    MAX_PORTFOLIO_TICKERS,
    Portfolio,
    default_portfolio,
    materialize,
    normalize_tickers,
    portfolio_from_sample,
    validate_name,
    validate_tickers,
)
from tinvest.portfolios.store import PortfolioStore


# ----------------------------------------------------------------------
# normalization and validation


def test_normalize_uppercases_dedups_and_keeps_order() -> None:
    assert normalize_tickers([" sber ", "GAZP", "Sber", "", None, "gazp"]) == ("SBER", "GAZP")


def test_normalize_splits_free_text() -> None:
    assert normalize_tickers("sber, gazp\nlkoh") == ("SBER", "GAZP", "LKOH")


def test_normalize_keeps_dotted_and_dashed_tickers() -> None:
    assert normalize_tickers(["tatn.p", "sber-p"]) == ("TATN.P", "SBER-P")


def test_validate_rejects_empty_portfolio() -> None:
    with pytest.raises(ValueError):
        validate_tickers(())


def test_validate_rejects_too_many_tickers() -> None:
    tickers = tuple(f"T{index:04d}" for index in range(MAX_PORTFOLIO_TICKERS + 1))
    with pytest.raises(ValueError):
        validate_tickers(tickers)
    validate_tickers(tickers[:MAX_PORTFOLIO_TICKERS])


def test_validate_rejects_bad_format() -> None:
    for bad in ("SBER SBER", "sber", "", "TOOLONGTICKERNAME1234", "SBER!"):
        with pytest.raises(ValueError):
            validate_tickers((bad,))


def test_validate_name_trims_and_bounds() -> None:
    assert validate_name("  мой портфель  ") == "мой портфель"
    with pytest.raises(ValueError):
        validate_name("   ")
    with pytest.raises(ValueError):
        validate_name("x" * 65)
    assert validate_name("x" * 64) == "x" * 64


def test_default_portfolio_is_canonical() -> None:
    portfolio = default_portfolio()
    assert portfolio.id == DEFAULT_PORTFOLIO_ID
    assert portfolio.name == DEFAULT_PORTFOLIO_NAME
    assert portfolio.is_default
    assert len(portfolio.tickers) == 15
    assert portfolio.tickers == DEFAULT_PORTFOLIO_TICKERS
    assert materialize(portfolio) == {
        "id": "default",
        "name": "default",
        "tickers": list(DEFAULT_PORTFOLIO_TICKERS),
    }


def test_portfolio_round_trips_through_dict() -> None:
    portfolio = default_portfolio()
    restored = Portfolio.from_dict(portfolio.to_dict())
    assert restored.tickers == portfolio.tickers
    assert restored.name == portfolio.name
    assert restored.created_at == portfolio.created_at


def test_portfolio_from_dict_normalizes_and_rejects() -> None:
    payload = default_portfolio().to_dict()
    payload["tickers"] = [" sber ", "SBER", "gazp"]
    assert Portfolio.from_dict(payload).tickers == ("SBER", "GAZP")
    with pytest.raises(ValueError):
        Portfolio.from_dict({**payload, "tickers": []})
    with pytest.raises(ValueError):
        Portfolio.from_dict({**payload, "id": ""})
    with pytest.raises(ValueError):
        Portfolio.from_dict({**payload, "name": ""})


# ----------------------------------------------------------------------
# sample contract


def test_portfolio_from_sample_defaults_when_missing() -> None:
    assert portfolio_from_sample({})["tickers"] == list(DEFAULT_PORTFOLIO_TICKERS)
    assert portfolio_from_sample({"portfolio": None})["id"] == "default"
    assert portfolio_from_sample(None)["id"] == "default"


def test_portfolio_from_sample_normalizes_and_names_custom() -> None:
    resolved = portfolio_from_sample({"portfolio": {"tickers": [" sber ", "sber", "gazp"]}})
    assert resolved == {"id": "custom", "name": "custom", "tickers": ["SBER", "GAZP"]}


def test_portfolio_from_sample_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        portfolio_from_sample({"portfolio": ["SBER"]})
    with pytest.raises(ValueError):
        portfolio_from_sample({"portfolio": {"tickers": []}})
    with pytest.raises(ValueError):
        portfolio_from_sample({"portfolio": {"tickers": ["sber sber"]}})


# ----------------------------------------------------------------------
# store


def _store(tmp_path: Path) -> PortfolioStore:
    return PortfolioStore(tmp_path / "portfolios")


def test_store_creates_directory(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.root.is_dir()


def test_ensure_default_writes_canonical_file(tmp_path: Path) -> None:
    store = _store(tmp_path)
    portfolio = store.ensure_default()
    assert portfolio.tickers == DEFAULT_PORTFOLIO_TICKERS
    payload = json.loads((tmp_path / "portfolios" / "default.json").read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["tickers"] == list(DEFAULT_PORTFOLIO_TICKERS)
    assert payload["created_at"].endswith("+00:00")


def test_ensure_default_is_idempotent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    first = store.ensure_default()
    path = tmp_path / "portfolios" / "default.json"
    before = path.read_text(encoding="utf-8")
    second = store.ensure_default()
    assert second.created_at == first.created_at
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"id": "default"},
        {"schema_version": 1, "id": "other", "name": "default", "tickers": list(DEFAULT_PORTFOLIO_TICKERS)},
        {"schema_version": 1, "id": "default", "name": "renamed", "tickers": list(DEFAULT_PORTFOLIO_TICKERS)},
        {"schema_version": 1, "id": "default", "name": "default", "tickers": ["SBER"]},
        {"schema_version": 1, "id": "default", "name": "default", "tickers": []},
    ],
)
def test_ensure_default_heals_missing_or_altered_file(tmp_path: Path, payload) -> None:
    store = _store(tmp_path)
    path = tmp_path / "portfolios" / "default.json"
    store.root.mkdir(parents=True, exist_ok=True)
    if payload is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    healed = store.ensure_default()
    assert healed.id == DEFAULT_PORTFOLIO_ID
    assert healed.name == DEFAULT_PORTFOLIO_NAME
    assert healed.tickers == DEFAULT_PORTFOLIO_TICKERS
    assert json.loads(path.read_text(encoding="utf-8"))["tickers"] == list(DEFAULT_PORTFOLIO_TICKERS)


def test_ensure_default_survives_read_only_directory(tmp_path: Path, monkeypatch) -> None:
    store = _store(tmp_path)

    def explode(*args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr("tinvest.portfolios.store.atomic_write_json", explode)
    portfolio = store.ensure_default()
    assert portfolio.tickers == DEFAULT_PORTFOLIO_TICKERS
    assert not (tmp_path / "portfolios" / "default.json").exists()


def test_store_lists_default_first_then_recent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.ensure_default()
    first = Portfolio.from_dict(
        {
            "id": "a",
            "name": "a",
            "tickers": ["SBER"],
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        }
    )
    second = Portfolio.from_dict(
        {
            "id": "b",
            "name": "b",
            "tickers": ["GAZP"],
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-06-01T00:00:00+00:00",
        }
    )
    store.save(first)
    store.save(second)
    names = [portfolio.name for portfolio in store.list()]
    assert names == ["default", "b", "a"]


def test_store_skips_corrupt_file_with_warning(tmp_path: Path, caplog) -> None:
    store = _store(tmp_path)
    store.ensure_default()
    (store.root / "broken.json").write_text("{not json", encoding="utf-8")
    (store.root / "bad-tickers.json").write_text(
        json.dumps({"id": "bad", "name": "bad", "tickers": []}), encoding="utf-8"
    )
    with caplog.at_level("WARNING", logger="tinvest.portfolios.store"):
        names = [portfolio.name for portfolio in store.list()]
    assert names == ["default"]
    assert any("portfolio" in record.message.lower() for record in caplog.records)


def test_store_load_save_delete_and_find_by_name(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.ensure_default()
    portfolio = Portfolio.from_dict(
        {"id": "my-id", "name": "Мой", "tickers": ["SBER", "GAZP"], "created_at": "2024-01-01T00:00:00+00:00"}
    )
    store.save(portfolio)
    assert store.load("my-id").tickers == ("SBER", "GAZP")  # type: ignore[union-attr]
    assert store.load("missing") is None
    assert store.find_by_name("мой").id == "my-id"  # type: ignore[union-attr]
    assert store.find_by_name("nope") is None
    assert store.delete("my-id") is True
    assert store.delete("my-id") is False
    assert store.load("my-id") is None


def test_store_path_is_sanitized(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save(
        Portfolio.from_dict(
            {
                "id": "../escape",
                "name": "x",
                "tickers": ["SBER"],
                "created_at": "2024-01-01T00:00:00+00:00",
            }
        )
    )
    assert (store.root / "escape.json").is_file()


# ----------------------------------------------------------------------
# controller


def _controller(tmp_path: Path) -> PortfolioController:
    controller = PortfolioController(_store(tmp_path))
    controller.ensure_default()
    return controller


def test_controller_active_falls_back_to_default(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    assert controller.active(None).id == DEFAULT_PORTFOLIO_ID
    assert controller.active("deleted").id == DEFAULT_PORTFOLIO_ID
    custom = controller.create("мой", ["SBER", "GAZP"])
    assert controller.active(custom.id).id == custom.id


def test_controller_materialize(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    snapshot = controller.materialize(controller.active(None))
    assert snapshot == {
        "id": "default",
        "name": "default",
        "tickers": list(DEFAULT_PORTFOLIO_TICKERS),
    }


def test_controller_create_auto_name_and_validation(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    first = controller.create(None, ["SBER"])
    second = controller.create("", ["GAZP"])
    assert first.name == "portfolio-1"
    assert second.name == "portfolio-2"
    with pytest.raises(ValueError):
        controller.create("мой", [])
    with pytest.raises(ValueError):
        controller.create("мой", ["sber sber"])
    with pytest.raises(ValueError):
        controller.create("Portfolio-1", ["SBER"])
    with pytest.raises(ValueError):
        controller.create("show", ["SBER"])
    # A whitespace-only name is "no name": it becomes the next auto name.
    assert controller.create("   ", ["SBER"]).name == "portfolio-3"


def test_controller_create_rejects_duplicate_name_case_insensitively(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    controller.create("мой", ["SBER"])
    with pytest.raises(ValueError):
        controller.create("МОЙ", ["GAZP"])
    with pytest.raises(ValueError):
        controller.create("DEFAULT", ["GAZP"])


def test_controller_default_is_protected(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    assert controller.rename(DEFAULT_PORTFOLIO_ID, "x") is False
    assert controller.set_tickers(DEFAULT_PORTFOLIO_ID, ["SBER"]) is False
    assert controller.remove(DEFAULT_PORTFOLIO_ID, ["SBER"]) is False
    assert controller.add(DEFAULT_PORTFOLIO_ID, ["SBER"]) is False
    assert controller.delete(DEFAULT_PORTFOLIO_ID, active_id=None) is False
    assert controller.active(None).tickers == DEFAULT_PORTFOLIO_TICKERS


def test_controller_rename_rules(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    first = controller.create("one", ["SBER"])
    second = controller.create("two", ["GAZP"])
    assert controller.rename(first.id, "  Мой  ") is True
    assert controller.get(first.id).name == "Мой"  # type: ignore[union-attr]
    # Same name in a different case is not a collision with itself.
    assert controller.rename(first.id, "мой") is True
    with pytest.raises(ValueError):
        controller.rename(first.id, second.name.upper())
    with pytest.raises(ValueError):
        controller.rename(first.id, "   ")
    with pytest.raises(ValueError):
        controller.rename(first.id, "remove")
    assert controller.rename("missing", "x") is False


def test_controller_update_validates_before_writing(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    portfolio = controller.create("one", ["SBER"])
    with pytest.raises(ValueError):
        controller.update(portfolio.id, name="renamed", tickers=[])
    # The rename from the failed call must not have been applied.
    assert controller.get(portfolio.id).name == "one"  # type: ignore[union-attr]
    assert controller.update(portfolio.id, name="renamed", tickers=["GAZP", "LKOH"]) is True
    updated = controller.get(portfolio.id)
    assert updated.name == "renamed"  # type: ignore[union-attr]
    assert updated.tickers == ("GAZP", "LKOH")  # type: ignore[union-attr]
    assert controller.update(DEFAULT_PORTFOLIO_ID, name="x", tickers=["SBER"]) is False


def test_controller_add_and_remove(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    portfolio = controller.create("one", ["SBER", "GAZP"])
    assert controller.add(portfolio.id, ["gazp", "LKOH"]) is True
    assert controller.get(portfolio.id).tickers == ("SBER", "GAZP", "LKOH")  # type: ignore[union-attr]
    assert controller.remove(portfolio.id, ["gazp"]) is True
    assert controller.get(portfolio.id).tickers == ("SBER", "LKOH")  # type: ignore[union-attr]
    assert controller.remove(portfolio.id, ["SPBE"]) is False
    with pytest.raises(ValueError):
        controller.remove(portfolio.id, ["SBER", "LKOH"])
    assert controller.get(portfolio.id).tickers == ("SBER", "LKOH")  # type: ignore[union-attr]
    assert controller.add(portfolio.id, []) is False


def test_controller_add_respects_cap(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    portfolio = controller.create("big", [f"T{index:04d}" for index in range(MAX_PORTFOLIO_TICKERS)])
    with pytest.raises(ValueError):
        controller.add(portfolio.id, ["SBER"])


def test_controller_delete_rules(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    portfolio = controller.create("one", ["SBER"])
    assert controller.delete(portfolio.id, active_id=portfolio.id) is False
    assert controller.delete(portfolio.id, active_id="other") is True
    assert controller.get(portfolio.id) is None
    assert controller.delete("missing", active_id=None) is False


def test_controller_cache_is_invalidated(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    assert len(controller.list()) == 1
    controller.create("one", ["SBER"])
    assert len(controller.list()) == 2
    controller.rename(controller.find("one").id, "two")  # type: ignore[union-attr]
    assert controller.find("two") is not None
    assert controller.find("one") is None


def test_controller_find_by_name_or_id(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    portfolio = controller.create("Мой", ["SBER"])
    assert controller.find("мой").id == portfolio.id  # type: ignore[union-attr]
    assert controller.find(portfolio.id).id == portfolio.id  # type: ignore[union-attr]
    assert controller.find("  ") is None
    assert controller.find("missing") is None


def test_controller_survives_write_failure(tmp_path: Path, monkeypatch) -> None:
    controller = _controller(tmp_path)
    portfolio = controller.create("one", ["SBER"])

    def explode(*args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr("tinvest.portfolios.store.atomic_write_json", explode)
    assert controller.add(portfolio.id, ["GAZP"]) is False
    assert controller.rename(portfolio.id, "two") is False
