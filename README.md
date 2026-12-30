# SwiftShip

SwiftShip Logistics (a fictional company) keeps its orders, carrier tracking and carrier bills in three systems that do not agree.
This project loads all three safely, finds every mismatch, puts a dollar figure on each one and explains it in plain English.
A simple dashboard shows the VP of Operations where the money goes and what to do first.

Live link: https://swiftship-money-finder.onrender.com

For the VP of Operations: [CUSTOMER_HANDOVER.md](CUSTOMER_HANDOVER.md)

The free host sleeps when nobody uses it, so the first visit can take about a minute.

All data is invented sample data for December 2026.

## How it works

```
orders.csv ----------+
tracking_events.jsonl +--> ingest.py --> clean tables --> reconcile.py --> exceptions --> summary.py --> dashboard
billing.csv ---------+        |                                                |
rate_card.csv -------+        +--> quarantine (record + reason)                +--> diagnose.py --> outputs/ (3 documents)
                              +--> raw_records (every line, as it arrived)                              |
                                                                                 verify_outputs.py checks every figure
```

| File | What it does |
|---|---|
| `config.py` | Every assumption, in one place |
| `seed/generate_seed.py` | Creates the messy sample files, always identical |
| `pipeline/normalize.py` | Reads dates, money and codes, or says why it cannot |
| `pipeline/ingest.py` | Loads, skips repeats, sets bad records aside |
| `pipeline/reconcile.py` | The exception rules and their dollar amounts |
| `pipeline/summary.py` | Totals, late rates and the top 3 fixes |
| `pipeline/diagnose.py` | Root causes and the two emails |
| `pipeline/replay.py` | Sends a corrected quarantined record through the same intake code |
| `pipeline/simulate.py` | The three messy demo batches and the reset |
| `pipeline/audit.py` | Approve, resolve and escalate, with their history |
| `app/` | The API and the dashboard |

## The dashboard

| Page | The question it answers |
|---|---|
| Overview | Where is the money going, and what should we do first? |
| Problems | Which orders? Filter by problem, carrier and customer, then open one to see the order, tracking and bill side by side |
| Records to fix | Which records could we not use, and why? Correct one here |

Details such as the calculation, tracking times and raw records stay folded until you open them.

## Run it

You need Git and Python 3.11 or newer. First download the project and go into its folder:

```
git clone https://github.com/aryano06-paul/swiftship-money-finder.git
cd swiftship-money-finder
```

Run every command below inside that folder. If you see `No such file or directory: 'requirements-dev.txt'` or `No module named 'pipeline'`, you are in a different folder.

Windows (PowerShell):

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
python -m pipeline.run
uvicorn app.main:app
```

If PowerShell refuses to run `activate`, type `cmd` first and repeat that line.

Mac or Linux:

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
python -m pipeline.run
uvicorn app.main:app
```

Then open http://127.0.0.1:8000. To start again from the sample files, stop the app and delete `swiftship.db`.

## Test it

```
python -m pytest
python tools/check_all.py
```

`check_all.py` also opens the page in a real browser. It uses Microsoft Edge or Chrome if one is installed.
`python tools/verify_outputs.py` checks only the written documents.

## Assumptions

The brief does not give these values. They are ours, they live in `config.py`, and SwiftShip should confirm them.

| Setting | Value |
|---|---|
| As-of time | 30 December 2026, 12:00 UTC. Fixed, so the same files always give the same answer |
| Late penalty | Enterprise 5%, Standard 2% of the order value per calendar day late |
| Penalty cap | 20% of the order value |
| Promise deadline | The end of the promised date, in UTC |
| Billing tolerance | The larger of 2% of the contracted rate or $1.00 |
| Stalled | More than 48 hours since the last tracking event |
| Value at risk while stalled | 10% of the order value |
| Advice to change carrier | Only when 3 or more orders in the group were late |
| Exchange rates | 1 EUR = 1.10 USD, 1 INR = 0.012 USD. Illustrative, not market rates |
| Dates like 03/04/2026 | Day first, so 3 April |
| Times with no time zone | UTC |
| Carrier charges | One delivery charge per order is expected |

Money is stored as whole cents and calculated with `Decimal`. Each exception is rounded once.

## The four exception types

| Type | Raised when | Amount |
|---|---|---|
| Late delivery (`sla_breach`) | Delivered after the promised date, or past it and still not delivered | The penalty, up to the cap |
| Overcharged (`billing_overcharge`) | A second bill for one order, a bill for a cancelled order, or a bill above the contracted rate beyond the tolerance | The full bill, or the difference |
| Stuck in transit (`stalled_shipment`) | No tracking update for more than 48 hours and not delivered | 10% of the order value |
| No match or conflict (`orphan_or_conflict`) | A bill, claim or tracking event with no order, a refund claim for an on-time order, or records that contradict each other | The bill or claim, or $0 when a person must decide |

Some records contradict each other. The contradiction itself gets $0 until a person decides: a cancelled order that was delivered, an order marked complete that is still moving, a tracking update after delivery, a bill from another carrier, and an order whose carrier or contracted rate we do not know. If such an order is also late, its penalty is still counted, because tracking shows no delivery.

A missing carrier code is filled in only when tracking and billing both name the same single carrier. Otherwise the order says `UNKNOWN`.

The late rate is late orders divided by all orders that were not cancelled. That includes orders that are still on their way and not due yet, so the final rate for the month can be higher.

### No dollar is counted twice

- The original bill is the earliest one from the order's own carrier. Any other bill is extra.
- A bill gets at most one exception. The checks run in a fixed order and stop at the first match: no order, extra bill, cancelled, above contract.
- An order that is both late and stalled keeps both flags, but only the late penalty has a value.
- A refund claim on a late order is linked to that penalty and adds nothing.
- If a cancelled order was delivered after all, its bill is not claimed. It goes to review.

Totals keep three things apart: money already lost, money to claim back and money that can still be saved.

### Quarantine and orphans are different

- **Quarantine** holds records we cannot use safely: an impossible date, a missing ID, broken JSON, or the same ID with different contents. The original line and the exact reason are kept.
- An **orphan** is a perfectly readable record whose order does not exist. It is loaded and shown as a problem.

## Try it with messy new data

The live page is a shared demo. Anyone with the link can change its data, and `Reset demo data` brings the original back.

- **Fix and replay.** Go to Records to fix, correct one and replay it. It goes through the normal intake code. If it loads, every total updates. If not, you see the new reason. The original and the edited version are both kept.
- **Simulate dirty feed.** At the bottom of Records to fix. Loads the next of three small messy batches and shows what was loaded, skipped and set aside. In batch 1 the order file calls `promised_date` `delivery_promise`. That name is on an agreed list, so it is mapped and logged. In batch 2 the column is called `eta_window`, which nobody agreed on, so those rows are set aside.
- **Approve dispute, Mark resolved, Escalate and Reopen.** Open an order, then "Approve, resolve or escalate". Each decision is added to `audit_log` with the time, the old and new status and an optional note. Nothing is sent. The total does not change: open and resolved amounts are shown separately.

The files in `outputs/` always describe the original sample data, whatever happens in the demo.

## What works, what does not, what is next

Works: everything described above, checked by the tests and by a separate SQL calculation of the total.

Does not work yet:

- It reads files. It is not connected to a live ERP, carrier or billing system.
- An order that changes legitimately (a new promised date, for example) looks like a conflicting duplicate. The first version is kept and the change waits in quarantine.
- It does not check that tracking comes from the order's own carrier, or that a refund claim on a late order is larger than the penalty.
- Credit notes and other negative amounts are set aside, not processed.
- One month of data and three carriers. The late rates come from small numbers of orders.
- There is no login. That is fine for sample data and not for real data.
- The demo has limits (3 batches, 200 replays, 500 decisions), so one busy visitor can use them up until someone resets it.
- On the free host, demo changes disappear when the server restarts.

Next: order version history, a daily scheduled load, alerts when a feed goes quiet, and the real penalty terms from SwiftShip's contracts.

## A note on AI

I used AI coding tools to build this project. `CUSTOMER_HANDOVER.md` is written by hand. No language model is used when the project runs: every figure comes from the database, and every sentence comes from a template. `tools/verify_outputs.py` then checks the IDs, dates, times, dollar figures, late counts and days late in the documents. It cannot judge whether a sentence is well argued.
