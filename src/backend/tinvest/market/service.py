"""The single writer of market data: candles, catalog and sample snapshot.

``MarketService.build_sample`` is the only place in the working path that
writes market data to ClickHouse. The order is deliberate:

1. candles first (the truth), by ``market.ingest``;
2. the catalog snapshot and its registry marker;
3. the panel and market frames, built from candles **read back** from
   ClickHouse, so the catalog describes what is actually stored;
4. ``dropped_returns`` for the sample, then ``publish_sample`` — the same
   function the previous architecture used, unchanged, so ``sample_id`` and the
   snapshot columns keep their meaning;
5. read-back of the published snapshot into the returned bundle.

Read-back is not a formality: analytics consumes frames read from ClickHouse,
which makes "the panel is stored in ClickHouse" literally true and catches any
type drift between the writer and the reader.

The service knows nothing about ``project_root``: ClickHouse is global, which is
what removes the file-based "last builder wins" limitation. Domain functions
(``clean_ohlcv``, ``_ticker_panel_rows``, ``equal_weight_market``,
``select_included``) are imported as they are, so the numbers do not change.
"""

from __future__ import annotations

from datetime import date
import logging
from typing import Any, Callable, Sequence

import pandas as pd
from t_tech.invest import Client, InstrumentStatus

from tinvest.clickhouse.candles import DEFAULT_CLASS_CODE, read_candles_bulk
from tinvest.clickhouse.catalog import publish_catalog, read_catalog
from tinvest.clickhouse.client import get_client, reset_client
from tinvest.clickhouse.config import clickhouse_settings
from tinvest.clickhouse.errors import ClickHouseDisabled, ClickHouseUnavailable
from tinvest.clickhouse.identity import catalog_content_id, sample_content_id
from tinvest.clickhouse.journals import write_dropped_returns
from tinvest.clickhouse.migrate import ensure_schema
from tinvest.clickhouse.publish import publish_sample
from tinvest.clickhouse.reader import count_rows, is_published, read_market, read_panel
from tinvest.common.cancel import RunCancelled, check_cancel
from tinvest.execution.model import SampleBundle, SampleKey
from tinvest.execution.period import period_bounds
from tinvest.market.ingest import ingest_ticker
from tinvest.research.panel import (
    PanelFrame,
    _ticker_panel_rows,
    equal_weight_market,
)
from tinvest.research.universe import (
    EXCLUDE_FETCH_ERROR,
    CandidateEval,
    UniverseFrame,
    card_row,
    clean_ohlcv,
    median_turnover_rub,
    moscow_today,
    passes_card_filter,
    select_included,
)
from tinvest.client import CandleFrame

logger = logging.getLogger(__name__)

_DROPPED_COLUMNS = (
    "ticker",
    "time",
    "close_prev",
    "close",
    "simple_return",
    "reason",
)

_STRING_COLUMNS = (
    "ticker",
    "figi",
    "name",
    "class_code",
    "currency",
    "country_of_risk",
    "sector",
    "share_type",
    "exclude_reason",
)
_FLAG_COLUMNS = (
    "div_yield_flag",
    "liquidity_flag",
    "short_enabled_flag",
    "included",
)


class MarketService:
    """Build one research sample from ClickHouse, with ClickHouse as truth."""

    def __init__(self, *, client_factory: Callable[..., Any] = get_client) -> None:
        # Dependency injection for tests: a fake client must be usable without a
        # server, and the environment client must stay lazily created.
        self._client_factory = client_factory

    def build_sample(self, token: str, key: SampleKey) -> SampleBundle:
        """Collect, publish and read back one sample.

        ClickHouse is mandatory for a live build: an empty ``TINVEST_CLICKHOUSE_HOST``
        is a configuration error with a readable message, never an empty result.
        """
        if clickhouse_settings() is None:
            raise ClickHouseDisabled(
                "ClickHouse обязателен: задайте TINVEST_CLICKHOUSE_HOST. "
                "Live-сборка не может работать без рыночного хранилища."
            )
        try:
            return self._build(token, key)
        except RunCancelled:
            raise
        except ClickHouseUnavailable:
            reset_client()
            raise

    # ------------------------------------------------------------------
    # internals

    def _build(self, token: str, key: SampleKey) -> SampleBundle:
        client = self._client_factory()
        ensure_schema(client)

        # One cutoff for the whole build: a sweep that crosses Moscow midnight
        # must not evaluate the catalog and the panel against different days.
        today = moscow_today()

        logger.info(
            "Собираю каталог: %s тикеров, min_bars=%s, refresh=%s",
            len(key.tickers),
            key.min_bars,
            key.refresh,
        )
        universe, catalog_artifacts = self._collect_universe(client, token, key, today)
        logger.info(
            "Каталог: включено %s из %s",
            int(pd.DataFrame(universe)["included"].astype(bool).sum())
            if not universe.empty
            else 0,
            len(universe),
        )

        check_cancel()
        panel, dropped = self._collect_panel(
            client,
            universe,
            return_jump=key.return_jump,
            today=today,
            start=key.start,
            end=key.end,
        )
        market = equal_weight_market(panel)

        bundle = SampleBundle(
            key=key,
            universe=universe,
            panel=panel,
            market=market,
        )
        sample_id = sample_content_id(bundle)
        write_dropped_returns(client, sample_id, dropped)

        artifacts = list(catalog_artifacts)
        published = publish_sample(bundle)
        if published:
            artifacts.extend(published)
            read_back = True
        elif not panel.empty and is_published(sample_id, client=client):
            # The only other early exit of publish_sample is an empty panel, so
            # a non-empty unpublished result means the snapshot already exists.
            artifacts.extend(_reused_artifacts(client, sample_id))
            read_back = True
        else:
            logger.info("Панель пуста: снапшот в ClickHouse не публиковался")
            read_back = False

        if read_back:
            bundle.panel = read_panel(sample_id=sample_id, client=client)
            bundle.market = read_market(sample_id=sample_id, client=client)
        bundle.sample_id = sample_id
        bundle.artifacts = artifacts
        return bundle

    def _collect_universe(
        self,
        client: Any,
        token: str,
        key: SampleKey,
        today: date,
    ) -> tuple[UniverseFrame, list[dict[str, Any]]]:
        """Download the portfolio's cards, ingests its candles and publishes the catalog."""
        with Client(token) as api:
            response = api.instruments.shares(
                instrument_status=InstrumentStatus.INSTRUMENT_STATUS_BASE
            )
            shares = list(response.instruments)

        cards = [card_row(share) for share in shares if passes_card_filter(share)]
        cards.sort(key=lambda row: str(row["ticker"]))

        wanted = set(key.tickers)
        cards = [card for card in cards if str(card["ticker"]) in wanted]
        missing = sorted(wanted - {str(card["ticker"]) for card in cards})
        if missing:
            logger.warning(
                "Тикеры портфеля отсутствуют в каталоге TQBR: %s",
                ", ".join(missing),
            )

        errors: list[dict[str, Any]] = []
        reasons: dict[str, str] = {}
        for card in cards:
            check_cancel()
            ticker = str(card["ticker"])
            result = ingest_ticker(
                client,
                token,
                ticker=ticker,
                figi=str(card["figi"]),
                class_code=str(card["class_code"]),
                refresh=key.refresh,
                start=key.start,
                end=key.end,
            )
            if result.error is None:
                continue
            errors.append(
                {
                    "ticker": ticker,
                    "figi": str(card["figi"]),
                    "stage": result.mode,
                    "error": result.error,
                }
            )
            if result.n_total == 0:
                # No data at all: the ticker cannot be evaluated.
                reasons[ticker] = EXCLUDE_FETCH_ERROR
                logger.warning(
                    "Нет данных по %s (%s): %s", ticker, result.mode, result.error
                )
            else:
                # Degraded top-up: keep the accumulated history in the panel.
                logger.warning(
                    "Докачка %s (%s) не удалась, использую накопленную историю: %s",
                    ticker,
                    result.mode,
                    result.error,
                )

        tickers = [str(card["ticker"]) for card in cards]
        # One SQL read for the whole portfolio: the catalog then describes the
        # rows stored in ClickHouse, not an in-memory mix of downloads.
        lo, hi = period_bounds(key.start, key.end)
        frames = read_candles_bulk(
            client,
            tickers,
            class_code=DEFAULT_CLASS_CODE,
            start=lo,
            end=hi,
        )

        evaluations: list[CandidateEval] = []
        for card in cards:
            ticker = str(card["ticker"])
            if reasons.get(ticker) == EXCLUDE_FETCH_ERROR:
                continue
            cleaned = clean_ohlcv(
                _clip_candles(frames.get(ticker, CandleFrame.blank()), lo, hi),
                today=today,
            )
            evaluations.append(
                CandidateEval(
                    ticker=ticker,
                    figi=str(card["figi"]),
                    n_bars=len(cleaned),
                    median_turnover_rub=median_turnover_rub(cleaned, int(card["lot"])),
                )
            )
        reasons.update(select_included(evaluations, min_bars=key.min_bars))
        if cards and not any(reason == "" for reason in reasons.values()):
            logger.warning(
                "Каталог непустой, но не включён ни один тикер: "
                "проверьте min_bars и полноту истории"
            )

        catalog = _catalog_frame(cards, reasons)
        artifacts = publish_catalog(
            client,
            catalog,
            tickers=key.tickers,
            min_bars=key.min_bars,
            fetch_errors=errors,
        )
        if catalog.empty:
            return UniverseFrame.blank(), artifacts
        return read_catalog(client, catalog_id=catalog_content_id(catalog)), artifacts

    def _collect_panel(
        self,
        client: Any,
        universe: UniverseFrame,
        *,
        return_jump: float,
        today: date,
        start: date | None = None,
        end: date | None = None,
    ) -> tuple[PanelFrame, pd.DataFrame]:
        """Assemble the long panel for the included tickers, without any CSV."""
        if universe.empty:
            return PanelFrame.blank(), _empty_dropped()

        included = universe.loc[universe["included"].astype(bool)]
        tickers = [str(ticker) for ticker in included["ticker"]]
        bounds = period_bounds(start, end) if start is not None and end is not None else (None, None)
        lo, hi = bounds
        frames = read_candles_bulk(
            client,
            tickers,
            class_code=DEFAULT_CLASS_CODE,
            start=lo,
            end=hi,
        )

        panels: list[pd.DataFrame] = []
        dropped_parts: list[pd.DataFrame] = []
        for row in included.itertuples(index=False):
            check_cancel()
            cleaned = clean_ohlcv(
                _clip_candles(frames.get(str(row.ticker), CandleFrame.blank()), lo, hi),
                today=today,
            )
            part, dropped = _ticker_panel_rows(
                cleaned,
                ticker=str(row.ticker),
                lot=int(row.lot),
                sector=str(row.sector),
                share_type=str(row.share_type),
                return_jump=return_jump,
            )
            if not part.empty:
                panels.append(part)
            if not dropped.empty:
                dropped_parts.append(dropped)

        if not panels:
            return PanelFrame.blank(), _empty_dropped()

        frame = pd.concat(panels, ignore_index=True)
        frame["time"] = pd.to_datetime(frame["time"], utc=True)
        frame["volume"] = frame["volume"].astype("int64")
        frame["lot"] = frame["lot"].astype("int64")
        for column in ("open", "high", "low", "close", "log_return"):
            frame[column] = frame[column].astype("float64")
        for column in ("ticker", "sector", "share_type"):
            frame[column] = frame[column].astype(str)

        dropped_frame = (
            pd.concat(dropped_parts, ignore_index=True)
            if dropped_parts
            else _empty_dropped()
        )
        if not dropped_frame.empty:
            dropped_frame["time"] = pd.to_datetime(dropped_frame["time"], utc=True)
        return PanelFrame.build(frame), dropped_frame


def _clip_candles(
    frame: Any,
    lo: Any,
    hi: Any,
) -> pd.DataFrame:
    """Keep only rows inside the inclusive bounds when bounds are given."""
    data = pd.DataFrame(frame)
    if data.empty or (lo is None and hi is None):
        return data
    times = pd.to_datetime(data["time"], utc=True)
    mask = pd.Series(True, index=data.index)
    if lo is not None:
        mask &= times >= lo
    if hi is not None:
        mask &= times <= hi
    return data.loc[mask].reset_index(drop=True)


def _catalog_frame(
    cards: Sequence[dict[str, Any]],
    reasons: dict[str, str],
) -> UniverseFrame:
    """Normalize catalog rows exactly like the legacy ``build_universe``."""
    rows: list[dict[str, object]] = []
    for card in cards:
        ticker = str(card["ticker"])
        reason = reasons.get(ticker, EXCLUDE_FETCH_ERROR)
        row = dict(card)
        row["included"] = reason == ""
        row["exclude_reason"] = reason
        rows.append(row)

    frame = pd.DataFrame(rows)
    if frame.empty:
        return UniverseFrame.blank()
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True)
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in _FLAG_COLUMNS:
        frame[flag] = frame[flag].astype(bool)
    for column in _STRING_COLUMNS:
        frame[column] = frame[column].astype(str)
    return UniverseFrame.build(frame)


def _reused_artifacts(client: Any, sample_id: str) -> list[dict[str, Any]]:
    counts = count_rows(sample_id=sample_id, client=client)
    return [
        {
            "kind": "clickhouse",
            "table": table,
            "rows": rows,
            "sample_id": sample_id,
            "status": "reused",
        }
        for table, rows in (
            ("panel_daily", counts["panel"]),
            ("market_daily", counts["market"]),
            ("sample_publications", 1),
        )
    ]


def _empty_dropped() -> pd.DataFrame:
    return pd.DataFrame(columns=list(_DROPPED_COLUMNS))


market_service = MarketService()

__all__ = ["MarketService", "market_service"]
