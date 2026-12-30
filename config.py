"""Every assumption in one place.

The assignment does not give these values. They are ours, they are shown in the
README, and no other file is allowed to repeat them.
"""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SEED_DIR = ROOT / "seed"
DEMO_DIR = SEED_DIR / "demo_batches"   # one numbered folder per "Simulate dirty feed" press
OUTPUT_DIR = ROOT / "outputs"
DEFAULT_DB = ROOT / "swiftship.db"

# The fixed "now". Calculations never read the real clock, so the same files
# always give the same answer.
AS_OF = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
PERIOD_LABEL = "December 2026"

# Late penalty: share of the order value owed for each calendar day late.
PENALTY_PER_DAY = {"Enterprise": Decimal("0.05"), "Standard": Decimal("0.02")}
# A penalty never grows past this share of the order value.
PENALTY_CAP = Decimal("0.20")

# A bill may exceed the contracted rate by the larger of these two before we
# call it an overcharge. This ignores small rounding differences.
TOLERANCE_SHARE = Decimal("0.02")
TOLERANCE_MIN_USD = Decimal("1.00")

# A package is stalled when its last event is MORE than this many hours old.
STALLED_HOURS = 48
# Share of the order value we treat as at risk while a package is stalled.
STALLED_SHARE = Decimal("0.10")

# Fixed, illustrative exchange rates to USD. They are not market rates.
FX_TO_USD = {"USD": Decimal("1"), "EUR": Decimal("1.10"), "INR": Decimal("0.012")}

# Only advise moving orders off a carrier when at least this many were late.
# One late order is a question to ask, not a pattern.
MIN_LATE_TO_MOVE = 3

# SwiftShip's own guess at its monthly loss. The only outside figure we use.
CLIENT_ESTIMATE_USD = Decimal("18000")

# Records outside these limits are treated as typing errors and set aside.
MAX_AMOUNT = Decimal("10000000")
MAX_DAYS_FROM_AS_OF = 365

# Days the drafted emails allow: a carrier to reply, us to update a customer.
CARRIER_REPLY_DAYS = 7
CUSTOMER_UPDATE_DAYS = 1

# Column names we have agreed mean the same thing. Any other name is not guessed:
# the whole batch is set aside until a person decides.
COLUMN_ALIASES = {
    "delivery_promise": "promised_date",
    "promise_date": "promised_date",
    "carrier": "carrier_code",
    "customer": "customer_name",
}

# The live page is a public demo, so everything a visitor can add has a limit.
MAX_RECORD_LENGTH = 2000
MAX_REPLAYS = 200
MAX_ACTIONS = 500
MAX_NOTE_LENGTH = 300

# How each carrier code is written for people.
CARRIER_NAMES = {
    "NORTHLINE": "Northline",
    "QUICKHAUL": "Quickhaul",
    "METRO_CARGO": "Metro Cargo",
    "UNKNOWN": "Unknown carrier",
}

# The normal order of delivery steps. Used only to break a tie when two events
# have exactly the same time.
DELIVERY_SEQUENCE = ["PickedUp", "InTransit", "Delayed", "OutForDelivery", "Delivered"]

ORDER_STATUSES = ["Processing", "Shipped", "Complete", "Cancelled"]
SERVICE_LEVELS = ["ground", "express"]
