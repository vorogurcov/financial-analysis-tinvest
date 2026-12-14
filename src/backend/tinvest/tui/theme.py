"""Theme names and resolution order.

Only native Textual themes are used: ``Theme.variables`` and hot switching are
already in Textual 8.2, so there is no generated CSS in this project. The short
names (``dark``/``light``) are UI aliases; the built-in ANSI themes are used as
is (a custom ``Theme(ansi=True)`` crashes in 8.2.8).
"""

from __future__ import annotations

import os
import sys

from textual.theme import BUILTIN_THEMES

THEME_ALIASES: dict[str, str] = {
    "dark": "textual-dark",
    "light": "textual-light",
    "ansi-dark": "ansi-dark",
    "ansi-light": "ansi-light",
}

#: Order shown by ``/theme`` and the settings modal.
THEME_CHOICES: tuple[str, ...] = ("dark", "light", "ansi-dark", "ansi-light")

THEME_ENV = "TINVEST_TUI_THEME"
DEFAULT_THEME = "dark"


def normalize_theme(name: str | None) -> str:
    """Map a UI name/alias to an installed Textual theme name."""
    raw = (name or "").strip().lower()
    if not raw:
        return THEME_ALIASES[DEFAULT_THEME]
    if raw in THEME_ALIASES:
        return THEME_ALIASES[raw]
    if raw in BUILTIN_THEMES:
        return raw
    return THEME_ALIASES[DEFAULT_THEME]


def resolve_theme(settings_theme: str | None, env: dict[str, str] | None = None) -> str:
    """Apply the priority ``TINVEST_TUI_THEME`` → settings → ``dark``."""
    environment = os.environ if env is None else env
    from_env = environment.get(THEME_ENV, "").strip()
    if from_env:
        return normalize_theme(from_env)
    return normalize_theme(settings_theme)


def display_theme(name: str) -> str:
    """Short UI alias for a resolved theme (``textual-dark`` → ``dark``)."""
    for alias, target in THEME_ALIASES.items():
        if target == name:
            return alias
    return name


def theme_choices() -> tuple[str, ...]:
    """Installed built-ins plus the short aliases, de-duplicated."""
    names: list[str] = list(THEME_CHOICES)
    for name in sorted(BUILTIN_THEMES):
        if name not in names:
            names.append(name)
    return tuple(names)


def is_ascii(env: dict[str, str] | None = None) -> bool:
    environment = os.environ if env is None else env
    return bool(environment.get("TINVEST_ASCII"))


def use_color(env: dict[str, str] | None = None) -> bool:
    environment = os.environ if env is None else env
    return not bool(environment.get("NO_COLOR"))


def supports_unicode(stream=None) -> bool:
    encoding = getattr(stream or sys.stdout, "encoding", "") or ""
    return "utf" in encoding.lower()
