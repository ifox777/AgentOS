"""Summarize synthetic session activity, retaining the first delivery per ID."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Message:
    id: str
    text: str


def activity(messages: list[Message]) -> list[str]:
    seen = set()
    lines = []
    for message in messages:
        if message.id not in seen:
            seen.add(message.id)
            lines.append(message.text)
    return lines
