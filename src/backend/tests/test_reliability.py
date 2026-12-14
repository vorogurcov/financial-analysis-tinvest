"""The small-cross-section warning helper: text, level, and silence."""

from __future__ import annotations

import logging

from tinvest.analytics.reliability import (
    REASON_CORRELATION,
    REASON_HYPOTHESES,
    REASON_VOL_FORECAST,
    warn_small_cross_section,
)


def test_warns_below_the_threshold(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="tinvest.analytics.reliability"):
        note = warn_small_cross_section(
            experiment="Корреляции",
            n_names=15,
            required=20,
            reason=REASON_CORRELATION,
        )
    assert note is not None
    assert "менее надёжными" in note
    assert "15" in note and "20" in note
    assert "Корреляции" in note
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert note in caplog.records[0].message


def test_silent_at_or_above_the_threshold(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="tinvest.analytics.reliability"):
        assert (
            warn_small_cross_section(
                experiment="Корреляции", n_names=20, required=20, reason=REASON_CORRELATION
            )
            is None
        )
        assert (
            warn_small_cross_section(
                experiment="Гипотезы", n_names=40, required=15, reason=REASON_HYPOTHESES
            )
            is None
        )
    assert caplog.records == []


def test_every_reason_is_non_empty() -> None:
    for reason in (REASON_CORRELATION, REASON_HYPOTHESES, REASON_VOL_FORECAST):
        assert reason and reason == reason.strip()
