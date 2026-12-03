"""Rating: what a call costs, in whole atomic units (contract C2)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .settings import atomic_to_usd, usd_to_atomic

PACKAGED_RATES = Path(__file__).with_name("rates.json")


class RatingError(RuntimeError):
    """The rate table is malformed. Raised at start-up only."""


class NotRateable(Exception):
    """No rate covers the destination."""


@dataclass(frozen=True)
class Rate:
    prefix: str
    label: str
    rate_per_minute: int    # atomic units
    connect_fee: int        # atomic units
    increment_seconds: int

    @property
    def per_increment(self) -> int:
        return self.rate_per_minute * self.increment_seconds // 60

    def increments(self, billsec: int) -> int:
        """Billing increments of an answered call; the first one is always due."""
        return -(-max(billsec, 1) // self.increment_seconds)

    def rate_call(self, *, answered: bool, billsec: int) -> tuple[int, int | None]:
        """``(rated, increments)``. An unanswered call costs nothing."""
        if not answered:
            return 0, None
        increments = self.increments(billsec)
        return self.connect_fee + increments * self.per_increment, increments

    def round_up(self, seconds: int) -> int:
        return -(-seconds // self.increment_seconds) * self.increment_seconds

    def block(self, seconds: int) -> int:
        """Price of ``seconds`` of talk time; a whole number of increments."""
        if seconds <= 0 or seconds % self.increment_seconds:
            raise ValueError("a block must be a positive multiple of the increment")
        return seconds // self.increment_seconds * self.per_increment

    def capped_ceiling(self, max_seconds: int) -> int:
        return self.connect_fee + self.block(self.round_up(max_seconds))

    def view(self) -> dict[str, Any]:
        return {
            "prefix": self.prefix,
            "label": self.label,
            "rate_per_minute_usd": atomic_to_usd(self.rate_per_minute),
            "connect_fee_usd": atomic_to_usd(self.connect_fee),
        }


@dataclass(frozen=True)
class RateTable:
    increment_seconds: int
    rates: tuple[Rate, ...]

    @classmethod
    def load(cls, path: Path | None) -> "RateTable":
        source = path or PACKAGED_RATES
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RatingError(f"rate table {source.name} cannot be read") from e
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Any) -> "RateTable":
        if not isinstance(raw, dict):
            raise RatingError("rate table must be a JSON object")
        increment = raw.get("increment_seconds")
        if type(increment) is not int or increment <= 0:
            raise RatingError("increment_seconds must be a positive whole number")
        rows = raw.get("rates")
        if not isinstance(rows, list) or not rows:
            raise RatingError("rates must be a non-empty list")
        rates: list[Rate] = []
        for row in rows:
            rates.append(cls._rate(row, increment))
        if len({r.prefix for r in rates}) != len(rates):
            raise RatingError("rate prefixes must be unique")
        return cls(increment_seconds=increment, rates=tuple(rates))

    @staticmethod
    def _rate(row: Any, increment: int) -> Rate:
        if not isinstance(row, dict):
            raise RatingError("each rate must be a JSON object")
        prefix, label = row.get("prefix"), row.get("label")
        if not isinstance(prefix, str) or not prefix.isascii() or not prefix.isdigit():
            raise RatingError("a rate prefix must be digits")
        if not isinstance(label, str) or not label:
            raise RatingError(f"rate {prefix} needs a label")
        amounts = []
        for name in ("rate_per_minute_usd", "connect_fee_usd"):
            value = row.get(name)
            # Strings only: a JSON number would pass through a float.
            if not isinstance(value, str):
                raise RatingError(f"rate {prefix}: {name} must be a decimal string")
            try:
                amounts.append(usd_to_atomic(value))
            except ValueError as e:
                raise RatingError(f"rate {prefix}: {name} is not a dollar amount") from e
        per_minute, connect_fee = amounts
        if per_minute * increment % 60:
            raise RatingError(
                f"rate {prefix}: the price of one {increment}-second increment is not a whole number of atomic units"
            )
        return Rate(prefix, label, per_minute, connect_fee, increment)

    def match(self, number: str) -> Rate:
        """Longest prefix of the number without ``+``."""
        digits = number.lstrip("+")
        best: Rate | None = None
        for rate in self.rates:
            if digits.startswith(rate.prefix) and (best is None or len(rate.prefix) > len(best.prefix)):
                best = rate
        if best is None:
            raise NotRateable(number)
        return best

    def view(self) -> dict[str, Any]:
        return {"increment_seconds": self.increment_seconds, "rates": [r.view() for r in self.rates]}
