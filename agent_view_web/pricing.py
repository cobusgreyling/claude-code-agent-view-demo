"""Approximate Anthropic API pricing per 1M tokens (USD).

Tuple order: (input, output, cache_write, cache_read).
"""

RATES = {
    "claude-opus-4-7": (15.0, 75.0, 18.75, 1.50),
    "claude-opus-4-6": (15.0, 75.0, 18.75, 1.50),
    "claude-opus-4-5": (15.0, 75.0, 18.75, 1.50),
    "claude-sonnet-4-6": (3.0, 15.0, 3.75, 0.30),
    "claude-sonnet-4-5": (3.0, 15.0, 3.75, 0.30),
    "claude-haiku-4-5": (0.80, 4.0, 1.00, 0.08),
    "claude-haiku-4-5-20251001": (0.80, 4.0, 1.00, 0.08),
}

DEFAULT_RATE = (5.0, 25.0, 6.25, 0.50)


def cost_for(model, tokens_in, tokens_out, cache_create, cache_read):
    rate = RATES.get(model or "", DEFAULT_RATE)
    inp, out, cw, cr = rate
    total = (
        tokens_in * inp
        + tokens_out * out
        + cache_create * cw
        + cache_read * cr
    ) / 1_000_000
    return round(total, 4)
