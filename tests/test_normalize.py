"""One small check for every accepted format, and for the bad ones."""

from datetime import date

import pytest

from pipeline import normalize as n


@pytest.mark.parametrize("text, expected", [
    ("2026-12-05", date(2026, 12, 5)), ("05/12/2026", date(2026, 12, 5)), ("5 Dec 2026", date(2026, 12, 5)),
    ("5 december 2026", date(2026, 12, 5)), ("  2026-12-05 ", date(2026, 12, 5)),
    ("03/04/2026", date(2026, 4, 3)),   # day first: 3 April, not 4 March
])
def test_good_dates(text, expected):
    assert n.parse_date("d", text) == expected


@pytest.mark.parametrize("text, reason", [
    ("31/02/2026", 'd "31/02/2026" is not a real date'), ("2026-13-01", "is not a real date"),
    ("12/25/2026", "is not a real date"), ("soon", "not in a date format we know"),
    ("5 Dek 2026", "unknown month name"), ("", "d is missing"), (None, "d is missing"),
    ("2062-12-05", "typing error"), ([1], "simple text"),
])
def test_bad_dates(text, reason):
    with pytest.raises(n.RecordError, match=None) as caught:
        n.parse_date("d", text)
    assert reason in caught.value.reason


@pytest.mark.parametrize("text, expected", [
    ("2026-12-05T10:30:00Z", "2026-12-05T10:30:00+00:00"),
    ("2026-12-05T10:30:00", "2026-12-05T10:30:00+00:00"),            # no zone means UTC
    ("2026-12-06T01:30:00+05:30", "2026-12-05T20:00:00+00:00"),      # crosses midnight
    ("2026-12-05T20:00:00-0500", "2026-12-06T01:00:00+00:00"),
    ("05/12/2026 10:30", "2026-12-05T10:30:00+00:00"),
    ("5 Dec 2026 10:30", "2026-12-05T10:30:00+00:00"),
    ("2026-12-30T12:00:00Z", "2026-12-30T12:00:00+00:00"),           # exactly the as-of time is allowed
])
def test_good_times(text, expected):
    assert n.parse_past_time("t", text).isoformat() == expected


@pytest.mark.parametrize("text, reason", [
    ("2026-12-30T12:01:00Z", "after the as-of time"), ("2026-12-05", "not a date with a time"),
    ("2026-12-05T25:00:00Z", "not a real time"), ("2026-12-05T10:00:00+99:00", "impossible time zone"),
])
def test_bad_times(text, reason):
    with pytest.raises(n.RecordError) as caught:
        n.parse_past_time("t", text)
    assert reason in caught.value.reason


@pytest.mark.parametrize("text, currency, expected", [
    ("$1,200.00", "USD", 120000), ("1200", "USD", 120000), ("1,200.00", "USD", 120000), ("1200.5", "USD", 120050),
    ("\u20ac1,200.00", "EUR", 120000), ("\u20b91,200.00", "INR", 120000), ("1,00,000.00", "INR", 10000000),
    ("0.01", "USD", 1),
])
def test_good_money(text, currency, expected):
    assert n.parse_cents("amount", text, currency) == expected


@pytest.mark.parametrize("text, currency, reason", [
    ("one hundred", "USD", 'amount "one hundred" is not a number'), ("1.200,00", "EUR", "separators we cannot read"),
    ("12,00.00", "USD", "separators we cannot read"), ("1.234", "USD", "separators we cannot read"),
    ("-50.00", "USD", "negative"), ("(50.00)", "USD", "negative"), ("0", "USD", "more than zero"),
    ("$100", "EUR", "symbol but the currency says EUR"), ("99999999999", "USD", "too large"), ("", "USD", "missing"),
    ("NaN", "USD", "not a number"), ("1e5", "USD", "not a number"),
])
def test_bad_money(text, currency, reason):
    with pytest.raises(n.RecordError) as caught:
        n.parse_cents("amount", text, currency)
    assert reason in caught.value.reason


def test_codes_and_choices():
    assert n.parse_carrier("c", " Metro Cargo ") == "METRO_CARGO"
    assert n.parse_carrier("c", "") is None
    assert n.parse_choice("s", "out_for_delivery", ["OutForDelivery"], "") == "OutForDelivery"
    assert n.parse_id("order_id", " ord-1 ") == "ORD-1"
    with pytest.raises(n.RecordError):
        n.parse_id("order_id", "<script>")
    with pytest.raises(n.RecordError):
        n.parse_currency("currency", "XYZ")


def test_rounding_is_half_up():
    from decimal import Decimal
    assert n.round_to_cents(Decimal("1.005")) == 101
    assert n.round_to_cents(Decimal("1.00499")) == 100
