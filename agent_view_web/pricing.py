"""Approximate Anthropic API pricing per 1M tokens (USD).

Tuple order: ``(input, output, cache_write, cache_read)``.

Override the defaults by setting ``AGENT_VIEW_PRICING`` to a JSON file shaped
like ``{"model-id": [input, output, cache_write, cache_read]}``. Anything in
the override file replaces the matching default, so you can keep billing
accurate without forking the package when Anthropic moves prices.
"""

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("agent_view_web")

_DEFAULT_RATES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-4-7": (15.0, 75.0, 18.75, 1.50),
    "claude-opus-4-6": (15.0, 75.0, 18.75, 1.50),
    "claude-opus-4-5": (15.0, 75.0, 18.75, 1.50),
    "claude-sonnet-4-6": (3.0, 15.0, 3.75, 0.30),
    "claude-sonnet-4-5": (3.0, 15.0, 3.75, 0.30),
    "claude-haiku-4-5": (0.80, 4.0, 1.00, 0.08),
    "claude-haiku-4-5-20251001": (0.80, 4.0, 1.00, 0.08),
}

DEFAULT_RATE: tuple[float, float, float, float] = (5.0, 25.0, 6.25, 0.50)


def _load_overrides() -> dict[str, tuple[float, float, float, float]]:
    path = os.environ.get("AGENT_VIEW_PRICING")
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        log.warning("AGENT_VIEW_PRICING=%s unreadable: %s", path, exc)
        return {}
    out: dict[str, tuple[float, float, float, float]] = {}
    if not isinstance(data, dict):
        return out
    for k, v in data.items():
        if isinstance(v, (list, tuple)) and len(v) == 4:
            try:
                out[str(k)] = (float(v[0]), float(v[1]), float(v[2]), float(v[3]))
            except (TypeError, ValueError):
                continue
    return out


RATES: dict[str, tuple[float, float, float, float]] = {
    **_DEFAULT_RATES,
    **_load_overrides(),
}

_WARNED: set[str] = set()


def cost_for(model, tokens_in, tokens_out, cache_create, cache_read):
    """Per-message cost in USD. Unrounded — callers sum and round once at the end."""
    key = model or ""
    rate = RATES.get(key)
    if rate is None:
        rate = DEFAULT_RATE
        if key and key not in _WARNED:
            _WARNED.add(key)
            log.warning("unknown model %r, billing at DEFAULT_RATE", key)
    inp, out, cw, cr = rate
    return (
        tokens_in * inp
        + tokens_out * out
        + cache_create * cw
        + cache_read * cr
    ) / 1_000_000


def reload_rates() -> None:
    """Re-read overrides from disk. Mainly for tests that monkeypatch the env."""
    global RATES, _WARNED
    RATES = {**_DEFAULT_RATES, **_load_overrides()}
    _WARNED = set()
