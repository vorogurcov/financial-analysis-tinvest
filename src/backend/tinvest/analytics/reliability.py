"""Reliability warnings for cross-sectional experiments on a small portfolio.

Three experiments (correlations, hypotheses, volatility forecast) estimate
*across* names. On a portfolio of fifteen tickers those estimates are noisier
than on the old eighty-name sweep, but a smaller sample is a legitimate research
choice, not an error: the experiment still runs, it just says so. The helpers
here produce that one sentence, log it at WARNING (yellow in ``/log``) and hand
it back so the run card can show the same text.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

REASON_CORRELATION = (
    "средняя парная корреляция — кросс-секционная величина: на малом числе имён "
    "среднее по окну и сравнение режимов с рыночной волатильностью неустойчивы"
)
REASON_HYPOTHESES = (
    "доля отклонений после поправки Холма считается по семейству тикеров: "
    "на малом числе имён доля неустойчива"
)
REASON_VOL_FORECAST = (
    "модель прогноза обучается и проверяется на кросс-секции: "
    "на малом числе тикеров ROC-AUC и сравнение с `rv_21` шумные"
)


def warn_small_cross_section(
    *,
    experiment: str,
    n_names: int,
    required: int,
    reason: str,
) -> str | None:
    """Warn when the portfolio is below the recommended size for an experiment.

    Returns the message (which is also logged at WARNING) or ``None`` when the
    threshold is met. Never raises: a warning must not be able to fail a run.
    """
    if n_names >= required:
        return None
    message = (
        f"Эксперимент «{experiment}» рассчитан на портфель не меньше {required} имён: "
        f"{reason}. Сейчас в портфеле {n_names} имён; прогон продолжается, "
        "результаты могут быть менее надёжными."
    )
    logger.warning(message)
    return message
