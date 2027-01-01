"""Existing checkout calls the pricing helper."""

from pricing import line_total


def checkout_total(items: list[tuple[int, int]]) -> int:
    return sum(line_total(unit_cents, quantity) for unit_cents, quantity in items)
