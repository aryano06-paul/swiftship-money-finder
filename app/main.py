"""The web server: one page and a small API.

    uvicorn app.main:app
"""

import os
import sqlite3
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

import config
from app.views import list_item, order_detail, quarantine_list
from pipeline import db
from pipeline.audit import current_status, record_action
from pipeline.diagnose import dispute_email
from pipeline.normalize import day_text, time_text
from pipeline.reconcile import carrier_name
from pipeline.replay import DemoError, replay_record
from pipeline.simulate import demo_state, push_next_batch, reset_demo
from pipeline.run import build
from pipeline.summary import exception_filter, summarize

STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 20_000

# Two visitors may press a button together. Changes wait for each other, so the limits hold.
one_change_at_a_time = threading.Lock()


def database_path() -> Path:
    """Tests and the browser check point this at a temporary file."""
    return Path(os.environ.get("SWIFTSHIP_DB", config.DEFAULT_DB))


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Build the database from the seed files. If it exists, this changes nothing, because loading
    twice is safe. If an earlier start was interrupted half-way, this finishes the job."""
    conn = db.connect(database_path())
    build(conn)
    conn.close()
    yield


app = FastAPI(title="SwiftShip money finder", lifespan=lifespan)


def open_db() -> Iterator[sqlite3.Connection]:
    """Every request gets its own connection."""
    conn = db.connect(database_path())
    try:
        yield conn
    finally:
        conn.close()


Database = Annotated[sqlite3.Connection, Depends(open_db)]
Tier = Literal["Enterprise", "Standard"]
Kind = Literal["sla_breach", "billing_overcharge", "stalled_shipment", "orphan_or_conflict"]
ExceptionId = Annotated[str, PathParam(pattern=r"^[A-Z0-9_-]{3,50}$")]


def check_carrier(conn: Database, carrier: Annotated[str | None, Query(max_length=40)] = None) -> str | None:
    """Only accept a carrier we have records for."""
    if carrier is None:
        return None
    known = {row[0] for row in conn.execute("SELECT carrier_code FROM orders UNION SELECT carrier_code FROM exceptions")}
    if carrier not in known:
        raise HTTPException(400, f"There is no carrier with that code. Choose one of: {', '.join(sorted(known))}")
    return carrier


Carrier = Annotated[str | None, Depends(check_carrier)]


# ---- errors people can read --------------------------------------------------------

@app.exception_handler(StarletteHTTPException)
async def show_http_error(_: Request, error: StarletteHTTPException) -> JSONResponse:
    return JSONResponse({"error": error.detail}, status_code=error.status_code, headers=error.headers)


@app.exception_handler(RequestValidationError)
async def show_validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
    first = error.errors()[0]
    return JSONResponse({"error": f"{first['loc'][-1]}: {first['msg']}"}, status_code=422)


@contextmanager
def readable_errors() -> Iterator[None]:
    """Turn a refused change into a normal error answer."""
    try:
        yield
    except DemoError as error:
        raise HTTPException(error.status, str(error)) from None


@app.middleware("http")
async def limit_body_size(request: Request, call_next):
    """Refuse a large upload before reading it."""
    if request.method == "POST":
        length = request.headers.get("content-length", "")
        if not length.isdigit():
            return JSONResponse({"error": "The request must state its size"}, status_code=411)
        if int(length) > MAX_BODY_BYTES:
            return JSONResponse({"error": "That is too large for this demo"}, status_code=413)
    return await call_next(request)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi")):
        # Only our own scripts may run, so text inside a raw record can never become code.
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
            "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-cache"
    return response


# ---- the API ----------------------------------------------------------------------------

@app.get("/health")
def health(conn: Database) -> dict:
    return {"status": "ok", "orders": conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]}


@app.get("/api/summary")
def summary(conn: Database, carrier: Carrier = None, tier: Tier | None = None, type: Kind | None = None) -> dict:
    result = summarize(conn, carrier, tier, type)
    codes = {*result["by_carrier"], *result["late"]["by_carrier"]}
    return {**result, "demo": demo_state(conn), "period": config.PERIOD_LABEL, "as_of_text": time_text(config.AS_OF),
            "as_of_day": day_text(config.AS_OF.date()), "stalled_hours": config.STALLED_HOURS,
            "stalled_share": str(config.STALLED_SHARE), "penalty_cap": str(config.PENALTY_CAP),
            "penalty_per_day": {name: str(rate) for name, rate in config.PENALTY_PER_DAY.items()},
            "carrier_names": {code: carrier_name(code) for code in sorted(codes)}}


@app.get("/api/exceptions")
def exceptions(conn: Database, carrier: Carrier = None, tier: Tier | None = None, type: Kind | None = None) -> list[dict]:
    where, values = exception_filter(carrier, tier, type)
    rows = conn.execute(f"SELECT * FROM exceptions WHERE {where} ORDER BY amount_cents DESC, id", values)
    return [{**list_item(row), "status": current_status(conn, row["id"])} for row in rows.fetchall()]


def find_exception(conn: sqlite3.Connection, exception_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM exceptions WHERE id = ?", (exception_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"There is no exception called {exception_id}")
    return row


@app.get("/api/exceptions/{exception_id}")
def exception_detail(conn: Database, exception_id: ExceptionId) -> dict:
    return order_detail(conn, find_exception(conn, exception_id))


@app.get("/api/exceptions/{exception_id}/dispute-email")
def exception_dispute_email(conn: Database, exception_id: ExceptionId) -> dict:
    row = find_exception(conn, exception_id)
    if row["type"] != "billing_overcharge":
        raise HTTPException(400, "A dispute email is only for a billing overcharge")
    return {**dispute_email(conn, exception_id), "amount_cents": row["amount_cents"]}


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve_dispute", "mark_resolved", "escalate", "reopen"]
    note: str = Field(default="", max_length=config.MAX_NOTE_LENGTH)


@app.post("/api/exceptions/{exception_id}/actions")
def act(conn: Database, exception_id: ExceptionId, chosen: Action) -> dict:
    with one_change_at_a_time, readable_errors():
        return record_action(conn, exception_id, chosen.action, chosen.note)


@app.get("/api/quarantine")
def quarantine(conn: Database) -> list[dict]:
    return quarantine_list(conn)


class Replay(BaseModel):
    """An edited record. The header is only needed for CSV files."""
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=config.MAX_RECORD_LENGTH)
    header: str | None = Field(default=None, max_length=config.MAX_RECORD_LENGTH)


class Empty(BaseModel):
    """These requests carry no data. Requiring {} keeps out stray form posts."""
    model_config = ConfigDict(extra="forbid")


@app.post("/api/quarantine/{quarantine_id}/replay")
def replay(conn: Database, quarantine_id: Annotated[int, PathParam(ge=1, le=10**9)], edited: Replay) -> dict:
    with one_change_at_a_time, readable_errors():
        return replay_record(conn, quarantine_id, edited.content, edited.header)


@app.post("/api/demo/batches")
def simulate_dirty_feed(conn: Database, _: Empty) -> dict:
    with one_change_at_a_time, readable_errors():
        return push_next_batch(conn)


@app.post("/api/demo/reset")
def reset(conn: Database, _: Empty) -> dict:
    with one_change_at_a_time:
        reset_demo(conn)
    return {"demo": demo_state(conn)}


# ---- the page ---------------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def page() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
