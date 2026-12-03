"""Rating: every rule of contract C2."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from svc_fakes import FakeClock, FakeGate, make_settings

from x402demo.app import build_app
from x402demo.rating import NotRateable, RateTable, RatingError

US = {"prefix": "1", "label": "US and Canada", "rate_per_minute_usd": "0.060000", "connect_fee_usd": "0.010000"}


def table(*rates: dict, increment: object = 6) -> RateTable:
    return RateTable.from_dict({"increment_seconds": increment, "rates": list(rates or (US,))})


def test_packaged_table_is_the_contract_example() -> None:
    packaged = RateTable.load(None)
    assert packaged.view() == {"increment_seconds": 6, "rates": [US]}
    assert packaged.match("+16175550123").per_increment == 6_000


@pytest.mark.parametrize(
    ("answered", "billsec", "rated", "increments"),
    [
        (False, 0, 0, None),
        (False, 45, 0, None),
        (True, 0, 16_000, 1),       # an answered call always owes the first increment
        (True, 1, 16_000, 1),
        (True, 6, 16_000, 1),
        (True, 7, 22_000, 2),
        (True, 42, 52_000, 7),
        (True, 60, 70_000, 10),
        (True, 61, 76_000, 11),
        (True, 600, 610_000, 100),
    ],
)
def test_call_rating(answered: bool, billsec: int, rated: int, increments: int | None) -> None:
    assert table().rates[0].rate_call(answered=answered, billsec=billsec) == (rated, increments)


@pytest.mark.parametrize(("seconds", "price"), [(6, 6_000), (30, 30_000), (120, 120_000)])
def test_block_price(seconds: int, price: int) -> None:
    assert table().rates[0].block(seconds) == price


@pytest.mark.parametrize("seconds", [0, -6, 7, 31])
def test_block_must_be_whole_increments(seconds: int) -> None:
    with pytest.raises(ValueError):
        table().rates[0].block(seconds)


@pytest.mark.parametrize(
    ("max_seconds", "ceiling"), [(6, 16_000), (7, 22_000), (120, 130_000), (121, 136_000), (600, 610_000)]
)
def test_capped_ceiling_rounds_up_to_an_increment(max_seconds: int, ceiling: int) -> None:
    assert table().rates[0].capped_ceiling(max_seconds) == ceiling


def test_longest_prefix_wins_and_plus_is_ignored() -> None:
    boston = {**US, "prefix": "1617", "label": "Boston"}
    rates = table(US, boston)
    assert rates.match("+16175550123").label == "Boston"
    assert rates.match("16175550123").label == "Boston"
    assert rates.match("+12125550123").label == "US and Canada"
    with pytest.raises(NotRateable):
        rates.match("+442071234567")


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"increment_seconds": 0, "rates": [US]},
        {"increment_seconds": "6", "rates": [US]},
        {"increment_seconds": True, "rates": [US]},
        {"increment_seconds": 6, "rates": []},
        {"increment_seconds": 6, "rates": [US, US]},
        {"increment_seconds": 6, "rates": [{**US, "prefix": "+1"}]},
        {"increment_seconds": 6, "rates": [{**US, "label": ""}]},
        {"increment_seconds": 6, "rates": [{**US, "rate_per_minute_usd": 0.06}]},
        {"increment_seconds": 6, "rates": [{**US, "connect_fee_usd": "0.0000001"}]},
        {"increment_seconds": 6, "rates": [{**US, "rate_per_minute_usd": "-1"}]},
        # 0.000001 a minute is a tenth of an atomic unit per 6 seconds
        {"increment_seconds": 6, "rates": [{**US, "rate_per_minute_usd": "0.000001"}]},
    ],
)
def test_bad_tables_are_refused_at_start_up(raw: object) -> None:
    with pytest.raises(RatingError):
        RateTable.from_dict(raw)


def test_unreadable_file_is_refused(tmp_path: Path) -> None:
    broken = tmp_path / "rates.json"
    broken.write_text("{not json")
    with pytest.raises(RatingError):
        RateTable.load(broken)
    with pytest.raises(RatingError):
        RateTable.load(tmp_path / "missing.json")


def test_service_refuses_block_sizes_off_the_increment(tmp_path: Path) -> None:
    rates_file = tmp_path / "rates.json"
    rates_file.write_text(json.dumps({"increment_seconds": 6, "rates": [US]}))
    clock = FakeClock()
    for name in ("open_initial_seconds", "open_extend_seconds"):
        settings = make_settings(tmp_path / "data", rates_file=rates_file, **{name: 20})
        with pytest.raises(RatingError):
            build_app(settings, gate=FakeGate(clock), driver_factory=lambda *a: None, clock=clock)
