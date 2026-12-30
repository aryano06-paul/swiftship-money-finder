"use strict";
// The page asks the API for everything. It adds no figures of its own.
// All data goes in through textContent, never as HTML, so a raw record cannot run code.

const ROWS_AT_FIRST = 9;
const TYPE_NAMES = {
  sla_breach: "Late delivery",
  billing_overcharge: "Overcharged",
  stalled_shipment: "Stuck in transit",
  orphan_or_conflict: "No match or conflict",
};
const state = { everything: null, groups: [], selected: null, showAll: false, request: 0 };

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
  const box = byId("page-error");
  box.textContent = error.message;
  box.hidden = false;
}

// ---- left side: always about the whole company -----------------------------------------

function headlineText(summary) {
  const types = Object.entries(summary.by_type).sort((a, b) => b[1].amount_cents - a[1].amount_cents);
  if (summary.total_cents === 0) return "We found no money at risk in these records.";
  const first = {
    sla_breach: "Late deliveries are costing you the most.",
    billing_overcharge: "Carrier overcharges are costing you the most.",
    stalled_shipment: "Stuck packages are your biggest risk.",
    orphan_or_conflict: "Records that do not match are your biggest risk.",
  }[types[0][0]];
  const carriers = Object.entries(summary.late.by_carrier)
    .filter(([code]) => code !== "UNKNOWN")
    .sort((a, b) => b[1].late / b[1].orders - a[1].late / a[1].orders);
  if (!carriers.length || carriers[0][1].late === 0) return first;
  const [code, worst] = carriers[0];
  const numbers = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];
  const rank = carriers.length > 1 ? `, the worst rate of your ${numbers[carriers.length] || carriers.length} carriers` : "";
  return `${first} ${summary.carrier_names[code]} is late on ${worst.late} of ${worst.orders} orders${rank}.`;
}

function drawSide(summary) {
  byId("headline").textContent = headlineText(summary);
  byId("fixes").replaceChildren(...summary.top_fixes.map((fix) =>
    el("li", {}, el("span", {}, fix.action), el("strong", {}, money(fix.amount_cents)))));
  byId("set-aside-title").textContent = `${count(summary.quarantined, "record", "records")} set aside`;
}

// ---- top and cards: follow the filters -----------------------------------------------------

function drawTop(summary, filters) {
  const names = [filters.carrier && summary.carrier_names[filters.carrier], filters.tier, TYPE_NAMES[filters.type]].filter(Boolean);
  const filtered = names.length > 0;
  byId("total-label").textContent = `${filtered ? `At risk for ${names.join(", ")}` : "Total at risk"}, ${summary.period} (sample data)`;
  byId("total").textContent = money(summary.total_cents);
  const groups = [
    ["Already lost", "lost", "late penalties so far"],
    ["Can claim back", "claim_back", "from carriers"],
    ["Can still prevent", "prevent", "stuck packages, claims"],
  ];
  byId("groups").replaceChildren(...groups.map(([title, key, note]) => el("div", {},
    el("dt", {}, title), el("dd", {}, money(summary.by_group[key].amount_cents), el("div", { class: "quiet" }, note)))));
  byId("estimate").textContent = filtered
    ? `This is part of the ${money(state.everything.total_cents)} total. Clear the filters to see all of it.`
    : `You estimated ${money(summary.estimate_cents).replace(".00", "")} a month. These records show ${money(summary.total_cents)} at risk, ` +
      `which is ${summary.traced_percent}% of that. Manual spreadsheet time is not counted. ` +
      `${money(summary.assumed_cents)} of it uses penalty and risk rates we assumed, so please check your contracts.`;
}

/** Open and resolved money side by side, once anyone has decided anything. */
function drawDecisions(summary) {
  const names = { open: "Open", dispute_approved: "Dispute approved", escalated: "Escalated", resolved: "Resolved" };
  const line = byId("decisions");
  line.hidden = summary.demo.actions === 0;
  line.textContent = Object.entries(names).filter(([key]) => key === "open" || key === "resolved" || summary.by_status[key] > 0)
    .map(([key, name]) => `${name}: ${money(summary.by_status[key])}`).join(". ") + ".";
}

function drawCards(summary, filters) {
  const biggest = Math.max(...Object.values(summary.by_type).map((part) => part.amount_cents));
  const notes = {
    sla_breach: () => `${summary.late.late} of ${summary.late.orders} orders late (${summary.late.percent}%)`,
    billing_overcharge: (n) => `${count(n, "bill", "bills")} to dispute`,
    stalled_shipment: (n) => `${count(n, "package", "packages")}, ${summary.stalled_hours}+ hours`,
    orphan_or_conflict: (n) => `${count(n, "record", "records")} to question`,
  };
  byId("cards").replaceChildren(...Object.entries(summary.by_type).map(([type, part]) => {
    const hiddenByFilter = filters.type && filters.type !== type;
    const highlight = biggest > 0 && part.amount_cents === biggest;
    // Each card is also a button that shows only its own problems.
    return el("button", {
      type: "button", class: highlight ? "card biggest" : "card", "aria-pressed": String(filters.type === type),
      onclick: () => {
        byId("filters").elements.type.value = filters.type === type ? "" : type;
        refresh();
      },
    }, el("span", { class: "card-title" }, TYPE_NAMES[type]),
      el("span", { class: "value" }, hiddenByFilter ? "Hidden" : money(part.amount_cents)),
      el("span", { class: "quiet" }, hiddenByFilter ? "by your filter" : notes[type](part.count)));
  }));
}

function drawBars(summary) {
  const rows = Object.keys(summary.carrier_names)
    .map((code) => ({
      name: summary.carrier_names[code],
      cents: summary.by_carrier[code]?.amount_cents ?? 0,
      late: summary.late.by_carrier[code],
      known: code !== "UNKNOWN",
    }))
    .filter((row) => row.known || row.cents > 0)
    .sort((a, b) => b.cents - a.cents);
  document.querySelector(".by-carrier").hidden = rows.length === 0;
  const most = Math.max(1, ...rows.map((row) => row.cents));
  byId("bars").replaceChildren(...rows.map((row, index) => {
    const bar = el("div", { class: index === 0 && row.cents > 0 ? "bar most" : "bar" });
    bar.style.width = `${(row.cents / most) * 100}%`;
    return el("div", {},
      el("div", { class: "bar-head" }, el("span", {}, row.name), el("span", {}, money(row.cents))), bar,
      el("p", { class: "quiet" }, row.late ? `${row.late.late} of ${row.late.orders} orders late` : "No orders in this view"));
  }));
}

// ---- the problem list -------------------------------------------------------------------------

/** One row per order: two problems on one order are shown together with the combined amount. */
function groupByOrder(exceptions) {
  const groups = new Map();
  for (const item of exceptions) {
    if (!groups.has(item.order_id)) groups.set(item.order_id, { ...item, amount_cents: 0, problems: [] });
    // Two problems on one order can involve two carriers.
    const group = groups.get(item.order_id);
    group.amount_cents += item.amount_cents;
    group.problems.push(item);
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

function drawRows() {
  const shown = state.showAll ? state.groups : state.groups.slice(0, ROWS_AT_FIRST);
  byId("rows").replaceChildren(...shown.map((group) => {
    const selected = group.order_id === state.selected;
    return el("tr", { class: selected ? "selected" : null },
      el("td", {}, el("button", {
        type: "button", class: "row-button", "aria-pressed": String(selected), "data-id": group.id,
        "aria-label": `${group.order_id}, ${describe(group)}, ${money(group.amount_cents)}`,
        onclick: () => select(group, true),
      }, group.order_id)),
      el("td", {}, group.tier || "No order"),
      el("td", {}, group.carrier),
      el("td", {}, describe(group), group.problems.every((item) => item.status === "resolved") ? " (resolved)" : ""),
      el("td", { class: "amount" }, group.amount_cents === 0 ? "To check" : money(group.amount_cents)));
  }));
  const total = state.groups.length;
  byId("list-note").textContent = total === 0
    ? "No problems match these filters."
    : `Showing ${shown.length} of ${count(total, "order", "orders")} with problems, highest amount first. ` +
      `As of ${state.everything.as_of_text}.`;
  const more = byId("show-all");
  more.hidden = total <= ROWS_AT_FIRST;
  more.textContent = state.showAll ? "Show fewer" : `Show all ${total}`;
}

// ---- the right panel -----------------------------------------------------------------------------

async function select(group, byPerson = false) {
  state.selected = group.order_id;
  for (const button of document.querySelectorAll(".row-button")) {
    const selected = button.textContent === group.order_id;
    button.setAttribute("aria-pressed", String(selected));
    button.closest("tr").classList.toggle("selected", selected);
  }
  const panel = byId("panel");
  try {
    const detail = await api(`/api/exceptions/${encodeURIComponent(group.id)}`);
    if (state.selected !== group.order_id) return; // the person already chose another row
    drawPanel(detail);
    panel.scrollTop = 0;
  } catch (error) {
    panel.replaceChildren(el("h2", {}, group.order_id), el("p", { role: "alert" }, error.message));
  }
  if (byPerson && window.matchMedia("(max-width: 1240px)").matches) {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    panel.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
    panel.focus({ preventScroll: true });
  }
}

function compareTable(rows) {
  const show = (cell) => el("td", {}, cell.differs && cell.text ? el("span", { class: "differs" }, cell.text) : cell.text);
  return el("div", { class: "compare-box" }, el("table", { class: "compare" },
    el("thead", {}, el("tr", {}, el("td"), el("th", { scope: "col" }, "Order"), el("th", { scope: "col" }, "Tracking"),
      el("th", { scope: "col" }, "Bill"))),
    el("tbody", {}, ...rows.map((row) => el("tr", {}, el("th", { scope: "row" }, row.label),
      show(row.order), show(row.tracking), show(row.bill))))));
}

/** OVR-INV-3010 is about INV-3010. */
const recordOf = (problem) => problem.id.slice(problem.id.indexOf("-") + 1);

function drawPanel(detail) {
  const order = detail.order;
  const foreign = order && order.currency !== "USD" ? ` (${order.original_value_text})` : "";
  const parts = [
    el("h2", {}, `Order ${detail.order_id}`),
    el("p", { class: "quiet" }, order
      ? `${order.customer_name}, ${order.tier} customer, ${order.value_text} order${foreign}`
      : "No matching order in the order file"),
    compareTable(detail.comparison),
  ];
  for (const problem of detail.problems) {
    parts.push(el("div", { class: "problem" },
      el("p", { class: "sum" }, el("span", {}, problem.problem), el("span", {}, money(problem.amount_cents))),
      el("p", {}, problem.explanation),
      el("ul", { class: "steps quiet" }, ...problem.calculation.map((step) => el("li", {}, step)))));
  }
  parts.push(el("p", { class: "sum at-risk" }, el("span", {}, "At risk on this order"), el("span", {}, money(detail.total_cents))));
  const disputes = detail.problems.filter((item) => item.type === "billing_overcharge" && item.status !== "Resolved");
  for (const problem of disputes) {
    parts.push(el("button", { type: "button", class: "primary", "data-dispute": problem.id, onclick: () => openEmail(problem.id) },
      `Dispute ${money(problem.amount_cents)} overcharge${disputes.length > 1 ? ` on ${recordOf(problem)}` : ""}`));
  }
  const text = assumption(detail);
  if (text) parts.push(el("p", { class: "quiet assumption" }, text));
  if (order?.repair) {
    parts.push(el("p", { class: "quiet assumption" }, `The order file had no carrier. We filled in ${order.carrier} because ${order.repair}.`));
  }
  parts.push(actionSection(detail));
  if (detail.tracking_events.length) {
    parts.push(el("h3", {}, "Tracking updates"), el("ul", { class: "times" }, ...detail.tracking_events.map((event) =>
      el("li", {}, el("span", {}, event.status), el("span", {}, event.time_text)))));
  }
  if (detail.bills.length) {
    parts.push(el("h3", {}, "Bills and claims"), el("ul", { class: "times" }, ...detail.bills.map((bill) =>
      el("li", {},
        el("span", {}, `${bill.record_id}, ${bill.record_type === "refund_claim" ? "refund claim" : bill.carrier}`),
        el("span", {}, `${bill.amount_text}${bill.currency === "USD" ? "" : ` (${bill.original_amount_text})`}, ${bill.date_text}`)))));
  }
  parts.push(rawSection(detail.raw_records));
  byId("panel").replaceChildren(...parts);
}

function assumption(detail) {
  const types = new Set(detail.problems.map((problem) => problem.type));
  const share = (value) => `${Math.round(Number(value) * 100)}%`;
  const rules = state.everything;
  if (types.has("sla_breach")) {
    return `The ${share(rules.penalty_per_day[detail.order.tier])} daily penalty and its ${share(rules.penalty_cap)} cap are our ` +
      "assumptions. Please check them against your contract.";
  }
  if (types.has("stalled_shipment")) {
    return `Counting ${share(rules.stalled_share)} of the order value as at risk is our assumption.`;
  }
  return "";
}

const ACTION_NAMES = { approve_dispute: "Approve dispute", mark_resolved: "Mark resolved", escalate: "Escalate", reopen: "Reopen" };

/** Buttons for each problem, one optional note, and the history. */
function actionSection(detail) {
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
  const rows = detail.problems.map((problem) => el("div", { class: "decision", "data-problem": problem.id },
    el("p", {}, `${problem.problem}${detail.problems.length > 1 ? ` (${recordOf(problem)})` : ""}: `, el("strong", {}, problem.status)),
    el("div", { class: "actions" }, ...problem.allowed_actions.map((action) =>
      el("button", { type: "button", class: "secondary small", onclick: () => act(problem, action) }, ACTION_NAMES[action])))));
  const past = detail.history.map((entry) => el("li", {},
    `${new Date(entry.acted_at).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" })} UTC: ` +
    `${entry.problem}, ${entry.old_status.toLowerCase()} to ${entry.new_status.toLowerCase()}${entry.note ? `. Note: ${entry.note}` : ""}`));
  return el("section", {},
    el("h3", {}, "Decide what happens next"),
    el("p", { class: "quiet" }, "This only records your decision. Nothing is sent, and the totals do not change."),
    el("label", { class: "note" }, "Note (optional)", note),
    ...rows, result,
    past.length ? el("h3", {}, "History") : null,
    past.length ? el("ol", { class: "history quiet" }, ...past) : null);
}

function rawSection(records) {
  const box = el("div", { class: "raw", id: "raw-records", hidden: true }, ...records.flatMap((record) => [
    el("p", { class: "quiet" }, `${record.record_id}: ${record.source_file}, line ${record.line_number}`),
    el("pre", {}, record.content)]));
  const button = el("button", {
    type: "button", class: "link", id: "raw-toggle", "aria-expanded": "false", "aria-controls": "raw-records",
    onclick: () => {
      box.hidden = !box.hidden;
      button.setAttribute("aria-expanded", String(!box.hidden));
      button.textContent = box.hidden ? "Show raw records" : "Hide raw records";
    },
  }, "Show raw records");
  return el("div", { class: "assumption" }, button, box);
}

// ---- dialogs ------------------------------------------------------------------------------------------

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

async function openQuarantine() {
  try {
    const records = await api("/api/quarantine");
    byId("quarantine-result").textContent = "";
    byId("quarantine-list").replaceChildren(...(records.length ? records.map(quarantineRecord)
      : [el("p", { class: "record" }, "Nothing is set aside.")]));
    if (!byId("quarantine-dialog").open) byId("quarantine-dialog").showModal();
  } catch (error) {
    showError(error);
  }
}

function quarantineRecord(record) {
  return el("article", { class: "record" },
    el("h3", {}, `${record.source_file}, line ${record.line_number}${record.record_key ? ` (${record.record_key})` : ""}`),
    el("p", {}, `Reason: ${record.reason}`),
    el("pre", { tabindex: "0" }, record.content),
    record.status === "resolved" ? resolvedNote(record) : fixForm(record));
}

/** Both versions stay visible: the original above, the edited one here. */
function resolvedNote(record) {
  return el("div", {}, el("p", {}, `Fixed. ${record.resolution}${record.last_content ? " The edited version:" : ""}`),
    record.last_content ? el("pre", {}, record.last_content) : null);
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
  const form = el("form", { class: "fix", hidden: true }, ...inputs.labels.filter(Boolean), send);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    send.disabled = true;
    try {
      const answer = await post(`/api/quarantine/${record.id}/replay`, inputs.read());
      if (answer.outcome === "failed") {
        byId("quarantine-result").textContent = "";
        result.textContent = `Still not usable: ${answer.reason}`;
      } else {
        await refresh();
        await openQuarantine();
        byId("quarantine-result").textContent = `${answer.reason} Total at risk was ${money(answer.total_before_cents)} ` +
          `and is now ${money(answer.total_after_cents)}.`;
        byId("quarantine-title").focus();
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
  }, "Fix and replay");
  return el("div", {}, open, form, result);
}

// ---- the shared demo ----------------------------------------------------------------------------------------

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
  const files = answer.files.map((file) => el("tr", {}, el("td", {}, FILE_NAMES[file.file] || file.file),
    el("td", {}, String(file.loaded)), el("td", {}, String(file.skipped)), el("td", {}, String(file.quarantined))));
  const notes = answer.files.flatMap((file) => file.notes.map((note) => `${file.file}: ${note}`));
  return [
    el("p", { class: "result" }, `Batch ${answer.batch} of ${answer.max_batches}. Total at risk was ` +
      `${money(answer.total_before_cents)} and is now ${money(answer.total_after_cents)}.`),
    el("div", { class: "compare-box" }, el("table", { class: "compare" },
      el("thead", {}, el("tr", {}, ...["File", "Loaded", "Skipped", "Set aside"].map((name) => el("th", { scope: "col" }, name)))),
      el("tbody", {}, ...files))),
    ...notes.map((note) => el("p", { class: "quiet" }, note)),
    ...answer.set_aside.map((row) => el("p", { class: "quiet" }, `Set aside ${row.record_key || "a record"}: ${row.reason}`)),
  ];
}

async function simulate() {
  byId("simulate").disabled = true;
  try {
    const answer = await post("/api/demo/batches", {});
    await refresh();
    byId("demo-result").replaceChildren(...batchReport(answer));
  } catch (error) {
    byId("demo-result").replaceChildren(el("p", { class: "result" }, error.message));
    await refresh();
  }
}

async function resetDemo() {
  try {
    await post("/api/demo/reset", {});
    byId("reset-dialog").close();
    state.selected = null;
    await refresh();
    byId("demo-result").replaceChildren(el("p", { class: "result" }, "The original sample data is back."));
  } catch (error) {
    byId("reset-dialog").close();
    showError(error);
  }
}

// ---- loading ---------------------------------------------------------------------------------------------

function currentFilters() {
  return Object.fromEntries([...new FormData(byId("filters"))].filter(([, value]) => value));
}

/** Load everything for the current filters. An older, slower answer is ignored. */
async function refresh() {
  const request = ++state.request;
  const filters = currentFilters();
  const query = new URLSearchParams(filters);
  document.querySelector("main").setAttribute("aria-busy", "true");
  try {
    const [everything, summary, exceptions] = await Promise.all([
      api("/api/summary"), api(`/api/summary?${query}`), api(`/api/exceptions?${query}`)]);
    if (request !== state.request) return;
    state.everything = everything;
    byId("page-error").hidden = true;
    byId("clear-filters").hidden = Object.keys(filters).length === 0;
    drawSide(everything);
    drawCarrierOptions(everything, filters.carrier);
    drawTop(summary, filters);
    drawDecisions(summary);
    drawCards(summary, filters);
    drawBars(summary);
    drawFooter(everything);
    drawDemo(everything.demo);
    state.groups = groupByOrder(exceptions);
    const keep = state.groups.find((group) => group.order_id === state.selected) || state.groups[0];
    state.selected = keep ? keep.order_id : null;
    drawRows();
    if (keep) await select(keep);
    else byId("panel").replaceChildren(el("p", { class: "quiet" }, "Nothing to show. Change or clear the filters."));
  } catch (error) {
    showError(error);
    byId("list-note").textContent = "The problems could not be loaded.";
  } finally {
    if (request === state.request) document.querySelector("main").setAttribute("aria-busy", "false");
  }
}

function drawCarrierOptions(summary, chosen) {
  const select = byId("filters").elements.carrier;
  select.replaceChildren(el("option", { value: "" }, "All carriers"),
    ...Object.entries(summary.carrier_names).map(([code, name]) => el("option", { value: code }, code === "UNKNOWN" ? "Unknown" : name)));
  select.value = chosen || "";
}

function drawFooter(summary) {
  byId("footer").replaceChildren(`Sample data for ${summary.period}, as of ${summary.as_of_text}. The companies are invented. ` +
    "Late rates include orders that are not due yet. Penalty rates, the price tolerance and exchange rates are our assumptions. ",
  el("a", { href: "https://github.com/aryano06-paul/swiftship-money-finder#assumptions" }, "See the full list"));
}

byId("filters").addEventListener("change", () => { state.showAll = false; refresh(); });
byId("clear-filters").addEventListener("click", () => { byId("filters").reset(); state.showAll = false; refresh(); });
byId("show-all").addEventListener("click", () => { state.showAll = !state.showAll; drawRows(); });
byId("open-quarantine").addEventListener("click", openQuarantine);
byId("simulate").addEventListener("click", simulate);
byId("open-reset").addEventListener("click", () => byId("reset-dialog").showModal());
byId("confirm-reset").addEventListener("click", resetDemo);
byId("copy-email").addEventListener("click", copyEmail);
for (const button of document.querySelectorAll("[data-close]")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}
refresh();
