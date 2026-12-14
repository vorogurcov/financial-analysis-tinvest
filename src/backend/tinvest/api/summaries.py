"""Backward-compatible re-export; serialization lives in ``tinvest.execution``."""

from tinvest.execution.summaries import summary_to_dict

__all__ = ["summary_to_dict"]
