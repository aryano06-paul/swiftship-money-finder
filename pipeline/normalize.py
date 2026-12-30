"""Turn messy text into clean values, or say exactly why we cannot.

Every function returns a clean value or raises RecordError. The reason is shown
to people as it is, so it is written in plain English.
"""

import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

import config

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
FULL_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
               "october", "november", "december"]
SYMBOLS = {"$": "USD", "\u20ac": "EUR", "\u20b9": "INR"}

ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
SLASH_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
WORD_DATE = re.compile(r"(\d{1,2}) ([A-Za-z]+) (\d{4})")
# A date, then a time, then an optional time zone.
TIMESTAMP = re.compile(r"(.+?)[T ](\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*(Z|[+-]\d{2}:?\d{2})?", re.IGNORECASE)

PLAIN_NUMBER = re.compile(r"\d+(\.\d{1,2})?", re.ASCII)
COMMA_NUMBER = re.compile(r"\d{1,3}(,\d{3})+(\.\d{1,2})?", re.ASCII)
INDIAN_NUMBER = re.compile(r"\d{1,2}(,\d{2})*,\d{3}(\.\d{1,2})?", re.ASCII)   # 1,00,000.00
# What other systems write when they mean "nothing here".
EMPTY_WORDS = {"NULL", "NONE", "N/A", "NA", "NAN"}
RECORD_ID = re.compile(r"[A-Z0-9][A-Z0-9_-]{1,39}", re.ASCII)


AS_OF_TEXT = f"{config.AS_OF.day} {MONTHS[config.AS_OF.month - 1].capitalize()} {config.AS_OF:%Y, %H:%M} UTC"


class RecordError(Exception):
    """The record cannot be used. Carries the field and a readable reason."""

    def __init__(self, field: str, reason: str) -> None:
        super().__init__(reason)
        self.field = field
        self.reason = reason


def required_text(field: str, value: object, max_length: int = 120) -> str:
    """Trim the value and insist that it is there."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float, type(None))):
        raise RecordError(field, f"{field} should be simple text")
    text = "" if value is None else str(value).strip()
    if not text:
        raise RecordError(field, f"{field} is missing")
    if len(text) > max_length:
        raise RecordError(field, f"{field} is longer than {max_length} characters")
    if any(unicodedata.category(char) in ("Cc", "Cf", "Cs") for char in text):
        raise RecordError(field, f"{field} contains an invisible character, often left over from copy and paste")
    return text


def parse_date(field: str, value: object) -> date:
    """Accept 2026-12-05, 05/12/2026 (day first) and 5 Dec 2026."""
    text = required_text(field, value)
    if match := ISO_DATE.fullmatch(text):
        year, month, day = (int(part) for part in match.groups())
    elif match := SLASH_DATE.fullmatch(text):
        day, month, year = (int(part) for part in match.groups())
    elif match := WORD_DATE.fullmatch(text):
        name = match.group(2).lower()
        if name in MONTHS:
            month = MONTHS.index(name) + 1
        elif name in FULL_MONTHS:
            month = FULL_MONTHS.index(name) + 1
        else:
            raise RecordError(field, f'{field} "{text}" has an unknown month name')
        day, year = int(match.group(1)), int(match.group(3))
    else:
        raise RecordError(field, f'{field} "{text}" is not in a date format we know')
    try:
        parsed = date(year, month, day)
    except ValueError:
        raise RecordError(field, f'{field} "{text}" is not a real date') from None
    if abs((parsed - config.AS_OF.date()).days) > config.MAX_DAYS_FROM_AS_OF:
        raise RecordError(field, f'{field} "{text}" is more than {config.MAX_DAYS_FROM_AS_OF} days '
                                 "from the as-of date, so it looks like a typing error")
    return parsed


def parse_past_date(field: str, value: object) -> date:
    """A date that has already happened, such as an invoice date."""
    parsed = parse_date(field, value)
    if parsed > config.AS_OF.date():
        raise RecordError(field, f'{field} "{str(value).strip()}" is in the future: it is after the as-of time ({AS_OF_TEXT})')
    return parsed


def parse_past_time(field: str, value: object) -> datetime:
    """A date with a time, converted to UTC. No time zone means UTC."""
    text = required_text(field, value)
    match = TIMESTAMP.fullmatch(text)
    if not match:
        raise RecordError(field, f'{field} "{text}" is not a date with a time we can read. '
                                 "A good example is 2026-12-05T10:30:00Z or 2026-12-05T16:00:00+05:30")
    day_text, hour, minute, second, zone = match.groups()
    day = parse_date(field, day_text)
    try:
        moment = datetime(day.year, day.month, day.day, int(hour), int(minute), int(second or 0), tzinfo=timezone.utc)
    except ValueError:
        raise RecordError(field, f'{field} "{text}" is not a real time') from None
    if zone and zone.upper() != "Z":
        hours, minutes = int(zone[1:3]), int(zone[-2:])
        if hours > 14 or minutes > 59:
            raise RecordError(field, f'{field} "{text}" has an impossible time zone')
        offset = timedelta(hours=hours, minutes=minutes)
        moment = moment - offset if zone[0] == "+" else moment + offset
    if moment > config.AS_OF:
        raise RecordError(field, f'{field} "{text}" is in the future: it is after the as-of time ({AS_OF_TEXT})')
    return moment


def parse_currency(field: str, value: object) -> str:
    code = required_text(field, value).upper()
    if code not in config.FX_TO_USD:
        known = ", ".join(sorted(config.FX_TO_USD))
        raise RecordError(field, f'{field} "{code}" is not one we can convert ({known})')
    return code


def parse_cents(field: str, value: object, currency: str) -> int:
    """Accept $1,200.00, 1200 and 1,200.00. Return whole cents of that currency."""
    text = required_text(field, value)
    number = text
    if text[0] in SYMBOLS:
        if SYMBOLS[text[0]] != currency:
            raise RecordError(field, f'{field} "{text}" has a {SYMBOLS[text[0]]} symbol but the currency says {currency}')
        number = text[1:].strip()
    is_number = PLAIN_NUMBER.fullmatch(number) or COMMA_NUMBER.fullmatch(number) or (
        currency == "INR" and INDIAN_NUMBER.fullmatch(number))
    if not is_number:
        if re.fullmatch(r"-[\d,.]+|\([\d,.]+\)", number):
            raise RecordError(field, f'{field} "{text}" is negative, and credits are not supported yet')
        if re.fullmatch(r"[\d.,]*\d[\d.,]*", number):
            raise RecordError(field, f'{field} "{text}" uses separators we cannot read safely')
        raise RecordError(field, f'{field} "{text}" is not a number')
    amount = Decimal(number.replace(",", ""))
    if amount == 0:
        raise RecordError(field, f'{field} "{text}" must be more than zero')
    if amount > config.MAX_AMOUNT:
        raise RecordError(field, f'{field} "{text}" is too large to be real')
    return int(amount * 100)


def parse_id(field: str, value: object) -> str:
    text = required_text(field, value).upper()
    if text in EMPTY_WORDS:
        raise RecordError(field, f'{field} is missing (it says "{text}")')
    if not RECORD_ID.fullmatch(text):
        raise RecordError(field, f'{field} "{text}" is not a valid ID')
    return text


def parse_carrier(field: str, value: object) -> str | None:
    """'Metro Cargo' and 'METRO_CARGO' are the same carrier. Empty gives None."""
    if value is None or str(value).strip().upper() in {"", *EMPTY_WORDS}:
        return None
    text = required_text(field, value).upper().replace(" ", "_").replace("-", "_")
    if not RECORD_ID.fullmatch(text):
        raise RecordError(field, f'{field} "{str(value).strip()}" is not a valid carrier code')
    return text


def parse_choice(field: str, value: object, choices: list[str], description: str) -> str:
    """Match one of a fixed list, ignoring capitals, spaces and underscores."""
    text = required_text(field, value)

    def simplify(word: str) -> str:
        return re.sub(r"[\s_-]", "", word).lower()

    for choice in choices:
        if simplify(choice) == simplify(text):
            return choice
    raise RecordError(field, f'{field} "{text}" is not {description}')


# ---- money helpers used by the rules ----------------------------------------

def to_usd(cents: int, currency: str) -> Decimal:
    """Exact dollars, NOT rounded. Rounding happens once, at the end of a rule."""
    return Decimal(cents) / 100 * config.FX_TO_USD[currency]


def round_to_cents(usd: Decimal) -> int:
    """Round half up to whole cents. Call this once per exception."""
    return int((usd * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def money(cents: int, currency: str = "USD") -> str:
    """Write cents for people: 120050 becomes $1,200.50."""
    symbol = {code: sign for sign, code in SYMBOLS.items()}[currency]
    return f"{symbol}{Decimal(cents) / 100:,.2f}"


def rate_text(currency: str) -> str:
    """1 EUR = 1.10 USD"""
    return f"1 {currency} = {config.FX_TO_USD[currency]} USD"


def usd_text(amount: Decimal) -> str:
    return money(round_to_cents(amount))


def day_text(day: date) -> str:
    """5 Dec 2026, the same on Windows and Linux."""
    return f"{day.day} {MONTHS[day.month - 1].capitalize()} {day.year}"


def time_text(moment: datetime) -> str:
    return f"{day_text(moment.date())} at {moment:%H:%M} UTC"
