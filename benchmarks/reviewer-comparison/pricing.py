"""Prices for a fictional stationary shop, expressed in integer cents."""


def line_total(unit_cents: int, quantity: int, *, discount_cents: int) -> int:
    if unit_cents < 0 or quantity <= 0:
        raise ValueError("invalid line item")
    if discount_cents < 0:
        raise ValueError("invalid discount")
    return max(0, unit_cents * quantity - discount_cents)


def format_total(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"
