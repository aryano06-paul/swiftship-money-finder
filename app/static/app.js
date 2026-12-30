"use strict";
// Four simple pages: overview, problems, one order, records to fix. The address (#problems) says which one is open.
// The page asks the API for everything and adds no figures of its own.
// All data goes in through textContent, never as HTML, so a raw record cannot run code.

const ROWS_AT_FIRST = 10;
const TYPE_NAMES = {
  sla_breach: "Late",
  billing_overcharge: "Overcharged",
  stalled_shipment: "Stuck",
  orphan_or_conflict: "Does not match",
};
const GROUPS = [
  ["lost", "Already lost", "Late penalties so far"],
  ["claim_back", "Can claim back", "From carriers"],
  ["prevent", "Can still save", "Stuck packages, refund claims"],
];
const KIND_NAMES = { lost: "Already lost", claim_back: "Can claim back", prevent: "Can still save", review: "To check" };
const state = { summary: null, allGroups: [], showAll: false, request: 0 };

const byId = (id) => document.getElementById(id);

/** Make an element. Children are text or other elements. */
function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "onclick") node.addEventListener("click", value);
    else if (value === true) node.setAttribute(name, "");
    else if (value !== false && value !== null) node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child !== null));
  return node;
}

/** Cents to text: 120050 becomes $1,200.50. */
function money(cents) {
  return (cents / 100).toLocaleString("en-US", { style: "currency", currency: "USD" });
}

const count = (number, one, many) => `${number} ${number === 1 ? one : many}`;

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("The server did not answer. Check your connection and reload the page.");
  }
  const body = await response.json().catch(() => ({ error: "The server sent something we could not read." }));
  if (!response.ok) throw new Error(body.error || "Something went wrong.");
  return body;
}

const post = (path, body) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function showError(error) {
  byId("page-error").textContent = error.message;
  byId("page-error").hidden = false;
}

/** A folded section: only its title shows until someone opens it. */
const more = (title, ...children) => el("details", { class: "more" }, el("summary", {}, title), el("div", {}, ...children));

const listLine = (left, right) => el("li", {}, el("span", {}, left), el("span", {}, right));

// ---- page 1: overview, always about the whole company ----------------------------------------

function headlineText(summary) {
  if (summary.total_cents === 0) return "We found no money at risk in these records.";
  const [type] = Object.entries(summary.by_type).sort((a, b) => b[1].amount_cents - a[1].amount_cents)[0];
  const first = {
    sla_breach: "Late deliveries cost you the most.",
    billing_overcharge: "Carrier overcharges cost you the most.",
    stalled_shipment: "Stuck packages are your biggest risk.",
    orphan_or_conflict: "Records that do not match are your biggest risk.",
  }[type];
  const carriers = Object.entries(summary.late.by_carrier).filter(([code]) => code !== "UNKNOWN")
    .sort((a, b) => b[1].late / b[1].orders - a[1].late / a[1].orders);
  if (!carriers.length || carriers[0][1].late === 0) return first;
  const [code, worst] = carriers[0];
  return `${first} ${summary.carrier_names[code]} is late most often: ${worst.late} of ${worst.orders} orders.`;
}

function drawOverview(summary) {
  byId("headline").textContent = headlineText(summary);
  byId("total").textContent = money(summary.total_cents);
  byId("total-label").textContent = `at risk in ${summary.period}. Sample data, assumed penalty rates.`;
  byId("groups").replaceChildren(...GROUPS.map(([key, title, note]) => {
    const cents = summary.by_group[key].amount_cents;
    const fill = el("div", { class: "fill" }, money(cents));
    fill.style.height = `${(cents / Math.max(1, summary.total_cents)) * 100}%`;
    return el("li", { class: key }, el("div", { class: "column" }, fill), el("strong", {}, title), el("span", { class: "quiet" }, note));
  }));
  byId("fixes").replaceChildren(...summary.top_fixes.map((fix) =>
    el("li", {}, el("strong", {}, fix.action), el("span", {}, `Worth up to ${money(fix.amount_cents)}`))));
  const tile = (href, title, value, note) =>
    el("a", { class: "tile", href }, el("span", { class: "name" }, title), el("strong", {}, value), el("span", { class: "quiet" }, note));
  byId("tiles").replaceChildren(
    tile("#problems/sla_breach", "Late orders", `${summary.late.percent}%`, `${summary.late.late} of ${summary.late.orders} orders`),
    tile("#problems/billing_overcharge", "Overcharges found", money(summary.overcharges_cents),
      count(summary.by_type.billing_overcharge.count, "bill", "bills")),
    tile("#fix", "Records to fix", String(summary.quarantined), "Not in the total yet"));
  byId("by-type").replaceChildren(...Object.entries(summary.by_type).map(([type, part]) =>
    listLine(TYPE_NAMES[type], money(part.amount_cents))));
  byId("by-carrier").replaceChildren(...Object.entries(summary.by_carrier)
    .filter(([code, part]) => code !== "UNKNOWN" || part.amount_cents > 0)
    .sort((a, b) => b[1].amount_cents - a[1].amount_cents)
    .map(([code, part]) => {
      const late = summary.late.by_carrier[code];
      return listLine(summary.carrier_names[code], `${money(part.amount_cents)}${late ? `, ${late.late} of ${late.orders} late` : ""}`);
    }));
  const statuses = summary.by_status;
  byId("notes").replaceChildren(...[
    `You estimated ${money(summary.estimate_cents).replace(".00", "")} a month. These records show ${summary.traced_percent}% of that. ` +
      "Time spent on spreadsheets is not counted.",
    `${money(summary.assumed_cents)} of the total uses penalty and risk rates that we assumed. Please check them against your contracts.`,
    "Penalties you already owe cannot be won back. The amounts beside the three actions show what a month like this one costs.",
    "The late rate includes orders that are still on their way and not due yet.",
    summary.demo.actions > 0 &&
      `Decisions so far: ${money(statuses.resolved)} is marked resolved, ${money(summary.total_cents - statuses.resolved)} is still open.`,
    `This is sample data as of ${summary.as_of_text}. The companies are invented.`,
  ].filter(Boolean).map((text) => el("li", {}, text)));
}

// ---- page 2: the problem list -------------------------------------------------------------------

/** One row per order: two problems on one order are shown together with the combined amount. */
function groupByOrder(exceptions) {
  const groups = new Map();
  for (const item of exceptions) {
    if (!groups.has(item.order_id)) groups.set(item.order_id, { ...item, amount_cents: 0, problems: [] });
    const group = groups.get(item.order_id);
    group.amount_cents += item.amount_cents;
    group.problems.push(item);
    // Two problems on one order can involve two carriers.
    group.carrier = [...new Set(group.problems.map((problem) => problem.carrier))].join(", ");
  }
  return [...groups.values()].sort((a, b) => b.amount_cents - a.amount_cents);
}

/** "Late and overcharged" for a pair the list sees often, otherwise the problems one after another. */
function describe(group) {
  if (group.problems.length === 1) return group.problems[0].problem;
  const types = new Set(group.problems.map((item) => item.type));
  if (types.size === 1 && types.has("billing_overcharge")) return `${group.problems.length} bills to dispute`;
  if (types.has("sla_breach") && types.has("billing_overcharge")) return "Late and overcharged";
  if (types.has("sla_breach") && types.has("stalled_shipment")) return "Late and no updates";
  return group.problems.map(({ problem }, index) => (index ? problem[0].toLowerCase() + problem.slice(1) : problem)).join(" and ");
}

/** The same three colours and words as the bar on the overview. An order can hold two kinds of money. */
function moneyKind(group) {
  const kinds = [...new Set(group.problems.filter((item) => item.amount_cents > 0).map((item) => item.money_group))];
  if (kinds.length === 0) kinds.push("review");
  const short = { lost: "Lost", claim_back: "Claim back", prevent: "Save", review: "Check" };
  return el("span", { class: "kinds" }, ...kinds.map((kind) =>
    el("span", { class: `kind ${kind}` }, kinds.length > 1 ? short[kind] : KIND_NAMES[kind])));
}

function currentFilters() {
  return Object.fromEntries([...new FormData(byId("filters"))].filter(([, value]) => value));
}

function drawList(groups, summary, filters) {
  byId("clear-filters").hidden = Object.keys(filters).length === 0;
  byId("list-note").textContent = groups.length === 0 ? "No problems match these filters."
    : `${count(groups.length, "order", "orders")}, ${money(summary.total_cents)} at risk. Open one to see what happened.`;
  const shown = state.showAll ? groups : groups.slice(0, ROWS_AT_FIRST);
  byId("rows").replaceChildren(...shown.map((group) => el("li", {},
    el("a", { class: "row", href: `#order/${group.order_id}` },
      el("strong", {}, describe(group), group.problems.every((item) => item.status === "resolved") ? " (resolved)" : ""),
      el("span", { class: "order-id" }, group.order_id),
      el("span", { class: "carrier" }, group.carrier),
      moneyKind(group),
      el("span", { class: "amount" }, group.amount_cents === 0 ? "None yet" : money(group.amount_cents))))));
  byId("show-all").hidden = groups.length <= ROWS_AT_FIRST;
  byId("show-all").textContent = state.showAll ? "Show fewer" : `Show all ${groups.length}`;
}

function drawCarrierOptions(summary) {
  const select = byId("filters").elements.carrier;
  const chosen = select.value;
  select.replaceChildren(el("option", { value: "" }, "All carriers"),
    ...Object.entries(summary.carrier_names).map(([code, name]) => el("option", { value: code }, name)));
  select.value = chosen;
}

// ---- page 3: one order ------------------------------------------------------------------------------

async function showOrder(orderId) {
  const group = state.allGroups.find((item) => item.order_id === orderId);
  const back = el("a", { class: "back", href: "#problems" }, "Back to all problems");
  if (!group) {
    byId("order").replaceChildren(back, el("h1", { tabindex: "-1" }, orderId), el("p", {}, "There is no open problem on this order."));
    return;
  }
  const detail = await api(`/api/exceptions/${encodeURIComponent(group.id)}`);
  if (location.hash === `#order/${orderId}`) byId("order").replaceChildren(back, ...orderParts(detail));
}

/** OVR-INV-3010 is about INV-3010. */
const recordOf = (problem) => problem.id.slice(problem.id.indexOf("-") + 1);

function orderParts(detail) {
  const order = detail.order;
  const several = detail.problems.length > 1;
  const story = el("div", { class: "panel" },
    ...detail.problems.map((problem) => el("div", { class: "problem" },
      el("h2", {}, several ? `${problem.problem}: ${money(problem.amount_cents)}` : problem.problem), el("p", {}, problem.explanation))),
    compareTable(detail.comparison));

  const folds = [more("How we worked out the money",
    ...detail.problems.map((problem) => el("div", { class: "steps" }, several ? el("h3", {}, problem.problem) : null,
      el("ul", {}, ...problem.calculation.map((step) => el("li", {}, step))))),
    el("p", { class: "quiet" }, assumption(detail)))];
  if (detail.tracking_events.length) {
    folds.push(more("Tracking updates", el("ul", { class: "lines" },
      ...detail.tracking_events.map((event) => listLine(event.status, event.time_text)))));
  }
  if (detail.bills.length) {
    folds.push(more("Bills and claims", el("ul", { class: "lines" }, ...detail.bills.map((bill) => listLine(
      `${bill.record_id}, ${bill.record_type === "refund_claim" ? "refund claim" : bill.carrier}, ${bill.date_text}`,
      `${bill.amount_text}${bill.currency === "USD" ? "" : ` (${bill.original_amount_text})`}`)))));
  }
  if (detail.history.length) folds.push(historyPart(detail.history));
  const raw = more("Raw records", ...detail.raw_records.flatMap((record) => [
    el("p", { class: "quiet" }, `${record.record_id}: ${record.source_file}, line ${record.line_number}`), el("pre", {}, record.content)]));
  raw.classList.add("raw");
  folds.push(raw);

  return [
    el("div", { class: "order-head" }, el("h1", { tabindex: "-1" }, detail.order_id), el("p", { class: "amount" }, money(detail.total_cents))),
    el("p", { class: "quiet" }, order ? `${order.customer_name}, ${order.tier} customer, ${order.carrier}` : "No matching order in the order file"),
    el("div", { class: "order-pair" }, story, whatToDo(detail)),
    el("div", { class: "folds" }, ...folds),
  ];
}

/** The three systems side by side. Dark boxes mark what does not agree. */
function compareTable(rows) {
  const show = (cell) => el("td", {}, cell.differs && cell.text ? el("span", { class: "differs" }, cell.text) : cell.text);
  // The carrier row is only useful when it is part of the problem.
  const useful = rows.filter((row) => row.label !== "Carrier" || row.order.differs || row.tracking.differs || row.bill.differs);
  return el("div", { class: "compare-box" }, el("table", { class: "compare" },
    el("thead", {}, el("tr", {}, el("td"), ...["Order", "Tracking", "Bill"].map((name) => el("th", { scope: "col" }, name)))),
    el("tbody", {}, ...useful.map((row) => el("tr", {}, el("th", { scope: "row" }, row.label),
      show(row.order), show(row.tracking), show(row.bill))))));
}

function assumption(detail) {
  const types = new Set(detail.problems.map((problem) => problem.type));
  const share = (value) => `${Math.round(Number(value) * 100)}%`;
  const rules = state.summary;
  const notes = [];
  if (types.has("sla_breach")) {
    notes.push(`The ${share(rules.penalty_per_day[detail.order.tier])} daily penalty and its ${share(rules.penalty_cap)} limit are our ` +
      "assumptions. Please check your contract.");
  }
  if (types.has("stalled_shipment")) notes.push(`Counting ${share(rules.stalled_share)} of the order value as at risk is our assumption.`);
  if (detail.order?.repair) {
    notes.push(`The order file had no carrier. We filled in ${detail.order.carrier} because ${detail.order.repair}.`);
  }
  return notes.join(" ");
}

const ACTION_NAMES = { approve_dispute: "Approve dispute", mark_resolved: "Mark resolved", escalate: "Escalate", reopen: "Reopen" };

/** The dispute email, and a record of what was decided. Nothing is sent and the total stays the same. */
function whatToDo(detail) {
  const note = el("input", { type: "text", maxlength: "300", id: "action-note" });
  const result = el("p", { role: "status" });
  const act = async (problem, action) => {
    try {
      await post(`/api/exceptions/${encodeURIComponent(problem.id)}/actions`, { action, note: note.value });
      await refresh();
    } catch (error) {
      result.textContent = error.message;
    }
  };
  const disputes = detail.problems.filter((item) => item.type === "billing_overcharge" && item.status !== "Resolved");
  return el("section", { class: "panel act" },
    el("h2", {}, "What to do"),
    el("p", { class: "quiet" }, "Nothing is sent from this page."),
    disputes.length ? el("div", { class: "buttons" }, ...disputes.map((problem) =>
      el("button", { type: "button", class: "primary money", "data-dispute": problem.id, onclick: () => openEmail(problem.id) },
        `Dispute ${money(problem.amount_cents)} overcharge${disputes.length > 1 ? ` on ${recordOf(problem)}` : ""}`))) : null,
    ...detail.problems.map((problem) => el("div", { class: "decision", "data-problem": problem.id },
      el("p", {}, `${problem.problem}: `, el("strong", {}, problem.status)),
      el("div", { class: "buttons" }, ...problem.allowed_actions.map((action) =>
        el("button", { type: "button", class: "secondary", onclick: () => act(problem, action) }, ACTION_NAMES[action]))))),
    el("label", { class: "note" }, "Note (optional)", note), result);
}

function historyPart(entries) {
  const when = (text) => new Date(text).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
  const part = more("History", el("ol", { class: "history" }, ...entries.map((entry) => el("li", {},
    `${when(entry.acted_at)} UTC: ${entry.problem}, ${entry.old_status.toLowerCase()} to ${entry.new_status.toLowerCase()}` +
    `${entry.note ? `. Note: ${entry.note}` : ""}`))));
  part.open = true;
  return part;
}

async function openEmail(id) {
  try {
    const email = await api(`/api/exceptions/${encodeURIComponent(id)}/dispute-email`);
    byId("email-to").textContent = `To: ${email.to}`;
    byId("email-subject").textContent = `Subject: ${email.subject}`;
    byId("email-body").textContent = email.body;
    byId("copy-result").textContent = "";
    byId("email-dialog").showModal();
  } catch (error) {
    showError(error);
  }
}

async function copyEmail() {
  const text = `${byId("email-subject").textContent}\n\n${byId("email-body").textContent}`;
  try {
    await navigator.clipboard.writeText(text);
    byId("copy-result").textContent = "Copied";
  } catch {
    // Some browsers block copying. Select the text so the person can press Ctrl+C.
    const range = document.createRange();
    range.selectNodeContents(byId("email-body"));
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    byId("copy-result").textContent = "Your browser blocked copying. The text is selected, so press Ctrl+C.";
  }
}

// ---- page 4: records to fix -----------------------------------------------------------------------------

function drawRecords(records) {
  byId("fix-list").replaceChildren(...(records.length ? records.map(recordItem) : [el("li", { class: "record" }, "Nothing to fix.")]));
}

const FIELD_NAMES = {
  order_id: "order number", record_id: "bill number", event_id: "update number", promised_date: "promised date",
  order_value: "order value", event_time: "time", received_at: "arrival time", record_date: "bill date",
  carrier_code: "carrier", customer_name: "customer name", service_level: "service level", record_type: "record type",
};

/** The stored reason in everyday words. The exact reason is shown when the record is opened. */
function plainReason(reason) {
  if (reason.startsWith("conflicting duplicate")) return "We already have this one with different details. We kept the first.";
  if (reason.startsWith("the line is damaged")) return "The record is damaged and cannot be read.";
  const text = Object.entries(FIELD_NAMES).reduce((all, [field, name]) => all.replaceAll(field, name), reason)
    .replace(/ is in the future:.*/, " is in the future");
  return `${text[0].toUpperCase()}${text.slice(1)}.`;
}

function recordItem(record) {
  const kind = record.source_file.endsWith("orders.csv") ? "Order" : record.source_file.endsWith("billing.csv") ? "Bill" : "Tracking update";
  const name = record.record_key ? `${kind} ${record.record_key}` : `${kind} without a number`;
  const resolved = record.status === "resolved";
  return el("li", { class: "record", "data-record": record.id },
    el("h2", {}, resolved ? `${name} (fixed)` : name),
    el("p", {}, resolved ? record.resolution : plainReason(record.reason)),
    resolved ? versions(record) : fixForm(record));
}

/** Both versions stay visible after a fix. */
function versions(record) {
  const part = more("See both versions", el("p", { class: "quiet" }, `As it arrived: ${record.source_file}, line ${record.line_number}`),
    el("pre", {}, record.content), ...(record.last_content ? [el("p", { class: "quiet" }, "After the fix"), el("pre", {}, record.last_content)] : []));
  part.classList.add("raw");
  return part;
}

/** Put a value back into a CSV line, with quotes where they are needed. */
const csvValue = (text) => (/[",]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text);

/** One box per field when the record can be split, otherwise the whole line. */
function recordInputs(record) {
  const labelled = (label, box, value) => {
    box.value = value;
    return el("label", {}, label, box);
  };
  const area = () => el("textarea", { rows: "3", maxlength: "2000", spellcheck: "false" });
  if (!record.fields) {
    const content = area();
    const header = record.header ? area() : null;
    return {
      labels: [header && labelled("Column names", header, record.header),
        labelled("Record", content, record.last_content || record.content)],
      read: () => ({ content: content.value, header: header ? header.value : null }),
    };
  }
  const isCsv = record.header !== null;
  // When a column is not one we know, its name is what needs fixing.
  const nameIsWrong = record.reason.startsWith("the file has no");
  const header = nameIsWrong ? area() : null;
  const boxes = record.fields.map(() => el("input", { type: "text", maxlength: "300", spellcheck: "false" }));
  return {
    labels: [header && labelled("Column names", header, record.header),
      el("div", { class: "fields" }, ...record.fields.map(([name, value], index) => labelled(name, boxes[index], value)))],
    read: () => ({
      content: isCsv ? boxes.map((box) => csvValue(box.value)).join(",")
        : JSON.stringify(Object.fromEntries(record.fields.map(([name], index) => [name, boxes[index].value]))),
      header: header ? header.value : record.header,
    }),
  };
}

/** Edit the record and send it back through the same checks. */
function fixForm(record) {
  const inputs = recordInputs(record);
  const result = el("p", { role: "status" }, record.last_reason ? `Last try did not work: ${record.last_reason}` : "");
  const send = el("button", { type: "submit", class: "primary" }, "Replay this record");
  const form = el("form", { class: "fix-form", hidden: true }, ...inputs.labels.filter(Boolean), send,
    el("div", { class: "raw" }, el("p", { class: "quiet" }, `Exact reason: ${record.reason}`),
      el("p", { class: "quiet" }, `As it arrived: ${record.source_file}, line ${record.line_number}`), el("pre", {}, record.content)));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    send.disabled = true;
    try {
      const answer = await post(`/api/quarantine/${record.id}/replay`, inputs.read());
      if (answer.outcome === "failed") {
        byId("fix-result").textContent = "";
        result.textContent = `Still not usable: ${answer.reason}`;
      } else {
        await refresh();
        byId("fix-result").textContent = `${answer.reason} Total at risk was ${money(answer.total_before_cents)} ` +
          `and is now ${money(answer.total_after_cents)}.`;
        byId("fix-title").focus();
      }
    } catch (error) {
      result.textContent = error.message;
    } finally {
      send.disabled = false;
    }
  });
  const open = el("button", {
    type: "button", class: "link", "aria-expanded": "false",
    onclick: () => {
      form.hidden = !form.hidden;
      open.setAttribute("aria-expanded", String(!form.hidden));
    },
    "aria-label": `Fix and replay ${record.record_key || "this record"}`,
  }, "Fix and replay");
  return el("div", {}, open, form, result);
}

// ---- the shared demo ------------------------------------------------------------------------------------------

function drawDemo(demo) {
  const parts = [
    demo.batches && count(demo.batches, "simulated batch", "simulated batches"),
    demo.fixes && count(demo.fixes, "fixed record", "fixed records"),
    demo.actions && count(demo.actions, "decision", "decisions"),
  ].filter(Boolean);
  byId("changed").hidden = parts.length === 0;
  byId("changed").textContent = `The demo data has changed: ${parts.join(", ")}. ` +
    "The written diagnosis and the two emails in the project still describe the original sample data.";
  const left = demo.max_batches - demo.batches;
  byId("simulate").disabled = left === 0;
  byId("simulate").textContent = left === 0 ? "All batches are loaded" : "Simulate dirty feed";
}

const FILE_NAMES = { "orders.csv": "Orders", "tracking_events.jsonl": "Tracking", "billing.csv": "Bills" };

function batchReport(answer) {
  const notes = answer.files.flatMap((file) => file.notes.map((note) => `${FILE_NAMES[file.file]}: ${note}`));
  return [
    el("p", { class: "result" }, `Batch ${answer.batch} of ${answer.max_batches}. Total at risk was ` +
      `${money(answer.total_before_cents)} and is now ${money(answer.total_after_cents)}.`),
    el("div", { class: "compare-box" }, el("table", { class: "compare" },
      el("thead", {}, el("tr", {}, ...["File", "Added", "Repeats", "To fix"].map((name) => el("th", { scope: "col" }, name)))),
      el("tbody", {}, ...answer.files.map((file) => el("tr", {}, el("td", {}, FILE_NAMES[file.file]),
        el("td", {}, String(file.loaded)), el("td", {}, String(file.skipped)), el("td", {}, String(file.quarantined))))))),
    ...notes.map((note) => el("p", {}, note)),
  ];
}

async function simulate() {
  byId("simulate").disabled = true;
  try {
    const answer = await post("/api/demo/batches", {});
    await refresh();
    byId("demo-result").replaceChildren(...batchReport(answer));
  } catch (error) {
    await refresh();
    byId("demo-result").replaceChildren(el("p", { class: "result" }, error.message));
  }
}

async function resetDemo() {
  byId("reset-dialog").close();
  try {
    await post("/api/demo/reset", {});
    byId("fix-result").textContent = "";
    await refresh();
    byId("demo-result").replaceChildren(el("p", { class: "result" }, "The original sample data is back."));
  } catch (error) {
    showError(error);
  }
}

// ---- opening pages and loading data --------------------------------------------------------------------------------

/** "#problems/sla_breach" means the problem list, filtered. "#order/ORD-1003" means one order. */
function currentPage() {
  const [page, detail] = location.hash.slice(1).split("/");
  return ["overview", "problems", "order", "fix"].includes(page) ? { page, detail } : { page: "overview" };
}

/** Load everything for the open page. An older, slower answer is ignored. */
async function refresh() {
  const request = ++state.request;
  const { page, detail } = currentPage();
  const main = document.querySelector("main");
  main.setAttribute("aria-busy", "true");
  const filters = currentFilters();
  const query = new URLSearchParams(filters);
  try {
    const [summary, all, filteredSummary, filtered, records] = await Promise.all([
      api("/api/summary"), api("/api/exceptions"), api(`/api/summary?${query}`), api(`/api/exceptions?${query}`), api("/api/quarantine")]);
    if (request !== state.request) return;
    state.summary = summary;
    state.allGroups = groupByOrder(all);
    byId("page-error").hidden = true;
    drawOverview(summary);
    drawCarrierOptions(summary);
    drawList(groupByOrder(filtered), filteredSummary, filters);
    drawRecords(records);
    drawDemo(summary.demo);
    if (page === "order") await showOrder(decodeURIComponent(detail || ""));
  } catch (error) {
    showError(error);
  } finally {
    if (request === state.request) main.setAttribute("aria-busy", "false");
  }
}

/** Show the page the address asks for. */
async function openPage() {
  const { page, detail } = currentPage();
  if (page === "problems" && TYPE_NAMES[detail]) {
    byId("filters").reset();
    byId("filters").elements.type.value = detail;
    state.showAll = false;
    history.replaceState(null, "", "#problems");   // so Back returns to the list as the person left it
  }
  for (const section of document.querySelectorAll(".page")) section.hidden = section.id !== page;
  for (const link of document.querySelectorAll("nav a")) {
    // An order belongs to the Problems page.
    if (link.dataset.page === (page === "order" ? "problems" : page)) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (page === "order") byId("order").replaceChildren();
  await refresh();
  return page;
}

window.addEventListener("hashchange", async () => {
  const page = await openPage();
  window.scrollTo(0, 0);
  document.querySelector(`#${page} h1`)?.focus({ preventScroll: true });
});
history.scrollRestoration = "manual";
byId("filters").addEventListener("change", () => { state.showAll = false; refresh(); });
byId("clear-filters").addEventListener("click", () => { byId("filters").reset(); state.showAll = false; refresh(); });
byId("show-all").addEventListener("click", () => { state.showAll = !state.showAll; refresh(); });
byId("copy-email").addEventListener("click", copyEmail);
byId("simulate").addEventListener("click", simulate);
byId("open-reset").addEventListener("click", () => byId("reset-dialog").showModal());
byId("confirm-reset").addEventListener("click", resetDemo);
for (const button of document.querySelectorAll("[data-close]")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}
openPage().then(() => window.scrollTo(0, 0));
