"""Prices for a fictional stationary shop, expressed in integer cents."""


def line_total(unit_cents: int, quantity: int) -> int:
    if unit_cents < 0 or quantity <= 0:
        raise ValueError("invalid line item")
    return unit_cents * quantity


def format_total(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"
