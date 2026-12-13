const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const SYM = { usd: "$", eur: "€" };
const money = (c, cur = "usd") => (c < 0 ? "−" : "") + (SYM[cur] || "") + (Math.abs(c) / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const whole = c => "$" + Math.round(c / 100).toLocaleString("en-US");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const signed = p => (p > 0 ? "+" : p < 0 ? "−" : "") + Math.abs(p) + "%";
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;

let STATE = {}, PREVIEW = null, SELECTED = null, LOGSEQ = 0, GUARD = null, SPIKED = false;

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "content-type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || r.statusText);
  return j;
}
function toast(msg, err) {
  const t = $("#toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast.h); toast.h = setTimeout(() => (t.hidden = true), err ? 6000 : 3000);
}
async function busy(btn, fn) {
  const label = btn.textContent; btn.disabled = true;
  if (STATE.mode === "live") btn.textContent = "Working with Stripe…";
  try { return await fn(); } catch (e) { toast(e.message, true); } finally { btn.disabled = false; btn.textContent = label; pollLog(); }
}

// ---------------------------------------------------------------- tabs ---
$$("#beats button").forEach(b => b.onclick = () => show(b.dataset.beat));
function show(beat) {
  $$("#beats button").forEach(b => b.dataset.beat === beat ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  $$(".beat").forEach(s => (s.hidden = s.id !== "beat-" + beat));
  scrollTo(0, 0);
  if (beat === "guardrail") loadGuardrail();
  if (beat === "canary") loadRollout();
  document.body.classList.toggle("intro", beat === "start"); // the activity feed means nothing yet
  if (beat === "start") loadSetup();
  if (beat === "map") loadMap();
  if (beat === "stripe") loadFeatures();
}

// --------------------------------------------------------------- setup ---
let SETUP = null;
const tokens = n => n >= 1e9 ? (n / 1e9).toFixed(1) + " billion" : n >= 1e6 ? (n / 1e6).toFixed(n < 1e7 ? 1 : 0) + " million" : Math.round(n / 1e3) + " thousand";
async function loadSetup() {
  const d = SETUP = await api("/api/setup"), row = (big, name, text) => `<div><dt><strong>${big}</strong></dt><dd><b>${name}</b><span class="sub">${text}</span></dd></div>`;
  $("#shared").innerHTML = row(d.customers, "customers, from Stripe", `${d.seats} seats, paying ${sums(d.revenue)} a month`)
    + row(tokens(d.tokens).replace(" billion", "B").replace(" million", "M"), "tokens a month, from your product", `Used to resolve ${d.tickets.toLocaleString("en-US")} tickets, counted for each customer`)
    + row(units(d.token_cost, "usd"), "a month, from your AI provider", `At ${units(d.token_price, "usd")} per million tokens`);
  $("#rule").textContent = `Your rule: the first AI bill can't be more than ${d.cap_pct}% above the old one. That's an example; you choose the number.`;
  const even = d.curve.find(p => p.new >= p.old);
  $("#why-note").textContent = `${d.counted} customers who pay in dollars and have usage data. Sample figures.` + (even && even.x > 1 ? ` AI pricing earns a little less today, and pulls ahead once usage grows about ${Math.round((even.x - 1) * 100)}%.` : "");
  drawCurve();
}
function drawCurve() {
  const svg = $("#curve"), W = svg.clientWidth, H = svg.clientHeight;
  if (!SETUP || !W) return;
  const c = SETUP.curve, at = c[+$("#grow").value], T = 12, B = 34, R = 18, all = c.flatMap(p => [p.old, p.new]);
  const hi = Math.max(...all) * 1.06, lo = Math.min(0, ...all) * 1.5;
  const X = x => 4 + (x - 1) / 2 * (W - R - 4), Y = v => T + (hi - v) / (hi - lo) * (H - T - B);
  const path = k => c.map((p, i) => `${i ? "L" : "M"}${X(p.x).toFixed(1)} ${Y(p[k]).toFixed(1)}`).join("");
  const cross = c.findIndex(p => p.new >= p.old), gap = c.slice(Math.max(0, cross));
  const fill = gap.map((p, i) => `${i ? "L" : "M"}${X(p.x)} ${Y(p.new)}`).join("") + gap.slice().reverse().map(p => `L${X(p.x)} ${Y(p.old)}`).join("") + "Z";
  const x = X(at.x);
  $("#profit").innerHTML = [["old", "Seat pricing"], ["new", "AI pricing"]].map(([k, name]) => `<div class="${k}"><span>${name}</span><strong>${at[k] < 0 ? "−" : ""}${units(Math.abs(at[k]), "usd")}</strong></div>`).join("");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = `<defs><linearGradient id="lift" x1="0" x2="1"><stop offset="0" stop-color="#8fb3d1" stop-opacity="0"/><stop offset="1" stop-color="#8fb3d1" stop-opacity=".26"/></linearGradient></defs>
    <path d="${fill}" fill="url(#lift)"/>
    <line x1="0" x2="${W}" y1="${Y(0)}" y2="${Y(0)}" class="zero"/><text x="4" y="${Y(0) - 8}" class="axis">Break even</text>
    <line x1="${x}" x2="${x}" y1="0" y2="${H - B}" class="guide"/>
    <path d="${path("old")}" class="line old"/><path d="${path("new")}" class="line new"/>
    <circle cx="${x}" cy="${Y(at.old)}" r="7" class="dot old"/><circle cx="${x}" cy="${Y(at.new)}" r="7" class="dot new"/>
    <text x="4" y="${H - 8}" class="axis">AI use today</text><text x="${X(2)}" y="${H - 8}" text-anchor="middle" class="axis">2 times</text><text x="${W - 4}" y="${H - 8}" text-anchor="end" class="axis">3 times</text>`;
  $("#grow-x").textContent = at.x === 1 ? "just" : `${at.x.toFixed(1).replace(".0", "")} times`;
}
$("#grow").oninput = drawCurve;
const curveSize = new ResizeObserver(drawCurve);
curveSize.observe($("#curve"));
$("#enter").onclick = () => show("map");

// ----------------------------------------------------------- customers ---
const MOVABLE = ["ready", "phase_in"];
const FILTERS = [["all", "All", () => true], ["ready", "Ready", p => p.status === "ready"],
  ["phase_in", "Needs a phase-in", p => p.status === "phase_in"],
  ["blocked", "Can't move yet", p => ["no_usage", "excluded", "stuck"].includes(p.status)],
  ["old", "", p => p.stage === "old"], ["scheduled", "", p => p.stage === "scheduled"],
  ["switched", "", p => p.stage === "switched"], ["done", "", p => p.stage === "done"]];
// Every customer is in exactly one of these, and moves left to right.
const STAGES = [["old", "Old plan", "Paying $30 a seat"],
  ["scheduled", "Scheduled", "Switch date set in Stripe. Price hasn't changed."],
  ["switched", "Switched", "On the new plan. First bill is for seats only."],
  ["done", "Done", "Paid a full bill with AI usage"]];
const sums = o => Object.entries(o).map(([cur, v]) => units(v, cur)).join(" and ") || "$0";
let PICKED = new Set(), FILTER = "all", SORT = ["", 1], CANARY = true, PLAN = null, WORKING = false;

async function loadMap() {
  PREVIEW = await api("/api/preview");
  PREVIEW.points.forEach(p => { if (!MOVABLE.includes(p.status)) PICKED.delete(p.customer); });
  $("#today").textContent = PREVIEW.today;
  $("#cap-note").textContent = `The ${PREVIEW.cap_pct}% limit on bill rises is an example; you choose your own.`;
  if (!WORKING) $("#skip").textContent = "Skip to billing day, " + PREVIEW.next_billing_day.slice(0, 6);
  drawStages(); drawList(); drawScatter();
  if (VIEW === "schedule") drawSchedule();
  return SELECTED ? selectCustomer(SELECTED) : drawPlan();
}

function drawStages() {
  const pts = PREVIEW.points, n = k => pts.filter(p => p.stage === k).length, failed = pts.filter(p => p.status === "failed").length;
  $("#stages").innerHTML = `<div class="flow" aria-hidden="true">${STAGES.map(([k]) => `<i class="s-${k}" style="flex-grow:${n(k)}"></i>`).join("")}</div>
    <ol>${STAGES.map(([k, name, text]) => `<li><button type="button" data-f="${k}" aria-pressed="${FILTER === k}" class="${n(k) ? "" : "none"}">
      <span class="top-line"><i class="s-${k}"></i>${name}</span><strong>${n(k)}</strong><span class="sub">${text}</span>${k === "switched" && failed ? `<span class="sub bad">${plural(failed, "card")} declined</span>` : ""}</button></li>`).join("")}</ol>`;
}
$("#stages").onclick = e => { const b = e.target.closest("[data-f]"); if (b) { FILTER = FILTER === b.dataset.f ? "all" : b.dataset.f; setView("list"); drawStages(); drawList(); } };

function shown() {
  const rows = PREVIEW.points.filter(FILTERS.find(f => f[0] === FILTER)[2]), [key, dir] = SORT;
  // until a column is chosen, whoever just moved is on top, then whoever moves next
  const rank = p => p.status === "failed" ? 0 : p.status === "switched" ? 1 : p.status === "scheduled" && p.switch_date === PREVIEW.next_billing_day ? 2 : 3;
  rows.sort(key ? (a, b) => dir * (typeof a[key] === "string" ? a[key].localeCompare(b[key]) : a[key] - b[key]) : (a, b) => rank(a) - rank(b));
  return rows;
}
function migrationCell(p) {
  const btn = text => `<button type="button" class="btn go" data-go="${esc(p.customer)}" aria-label="${text} ${esc(p.name)}">${text}</button>`;
  const sub = t => `<span class="sub">${t}</span>`, b = p.bill, m = v => money(v, p.currency);
  switch (p.status) {
    case "ready": return btn("Migrate") + (p.released ? sub("Released, still on the old price") : "");
    case "phase_in": return btn("Phase in") + sub(`${plural(p.phase.cycles, "month")}, ${m(p.phase.credit)} in credits`);
    case "scheduled": return `<b class="st wait">Switches ${esc(p.switch_date)}</b>` + sub("Still on the old price");
    case "failed": return `<b class="st bad">Payment failed</b>` + sub(`${m(b.due)} due ${esc(b.date)}`);
    case "switched": return p.stage === "done"
      ? `<b class="st ok">Paid ${m(b.due)}</b>` + sub(b.cut ? `Would have been ${m(b.due + b.cut)}` : `Seats and ${b.tickets.toLocaleString("en-US")} AI tickets`)
      : `<b class="st ok">${b ? `Paid ${m(b.due)}` : "Switched"}</b>` + sub("Switched. Seats only so far.");
    case "canceled": return `<b class="st">Cancelled</b>`;
    case "no_usage": return `<b class="st off">No usage data</b>` + sub("Nothing to price yet");
    case "excluded": return `<b class="st off">Key account</b>` + sub("Customer Success said wait");
    default: return `<b class="st off">Too big a jump</b>` + sub("No phase-in fits");
  }
}
function drawList() {
  $("#chips").innerHTML = FILTERS.filter(f => f[1]).map(([k, label, fn]) => `<button type="button" data-f="${k}" aria-pressed="${k === FILTER}">${label} <b>${PREVIEW.points.filter(fn).length}</b></button>`).join("");
  const rows = shown();
  $("#people tbody").innerHTML = rows.map(p => {
    const top = Math.max(...p.history, 1), can = MOVABLE.includes(p.status), id = esc(p.customer);
    const isNew = p.stage === "switched" || p.stage === "done";
    const tags = [plural(p.seats, "seat"), isNew && "on AI pricing", p.currency === "eur" && "Pays in euros", p.pct_off && `${p.pct_off}% coupon`].filter(Boolean).join(", ");
    const usage = p.history.length ? `<div class="use"><span class="spark" role="img" aria-label="Last ${p.history.length} months: ${p.history.join(", ")}">${p.history.map(v => `<i style="height:${Math.max(8, v / top * 100)}%"></i>`).join("")}</span>
      <span><b>${Math.round(p.avg_usage).toLocaleString("en-US")}</b><span class="sub">${Math.round(p.avg_usage / p.seats)} per seat</span></span></div>` : `<span class="sub">None recorded</span>`;
    const price = p.history.length;
    return `<tr data-c="${id}" class="${p.customer === SELECTED ? "sel" : ""}">
      <td class="tick-col"><input type="checkbox" data-pick="${id}" ${PICKED.has(p.customer) ? "checked" : ""} ${can ? "" : "disabled"} aria-label="Select ${esc(p.name)}"></td>
      <td><button type="button" class="who" data-open="${id}">${esc(p.name)}</button>${tags ? `<span class="sub">${tags}</span>` : ""}</td>
      <td>${usage}</td>
      <td class="num">${p.history.length ? `${units(p.ai_cost, "usd")}<span class="sub">${tokens(p.tokens).replace(" million", "M")} tokens</span>` : "–"}</td><td class="num">${esc(p.old_label)}</td>
      <td class="num">${price ? esc(p.new_label) : "–"}</td>
      <td class="num ${price && p.change_pct > PREVIEW.cap_pct ? "bad" : ""}">${price ? signed(Math.round(p.change_pct)) : "–"}</td>
      <td class="mig">${migrationCell(p)}</td></tr>`;
  }).join("") || `<tr><td colspan="8" class="muted">Nobody here yet.</td></tr>`;
  const can = rows.filter(p => MOVABLE.includes(p.status)), on = can.filter(p => PICKED.has(p.customer)).length;
  Object.assign($("#all"), { checked: on > 0 && on === can.length, indeterminate: on > 0 && on < can.length, disabled: !can.length });
  $$("#people th[data-sort]").forEach(th => th.dataset.sort === SORT[0] ? th.setAttribute("aria-sort", SORT[1] > 0 ? "ascending" : "descending") : th.removeAttribute("aria-sort"));
}
function pickChanged() { SELECTED = null; drawList(); drawScatter(); drawPlan(); }
const pickAll = list => { list.filter(p => MOVABLE.includes(p.status)).forEach(p => PICKED.add(p.customer)); pickChanged(); };

$("#chips").onclick = e => { const b = e.target.closest("[data-f]"); if (b) { FILTER = b.dataset.f; drawStages(); drawList(); } };
$("#people thead").onclick = e => {
  const th = e.target.closest("th[data-sort]"); if (!th) return;
  const k = th.dataset.sort; SORT = [k, SORT[0] === k ? -SORT[1] : k === "name" ? 1 : -1]; drawList();
};
$("#all").onchange = e => e.target.checked ? pickAll(shown()) : (shown().forEach(p => PICKED.delete(p.customer)), pickChanged());
$("#people tbody").onchange = e => { const id = e.target.dataset.pick; if (!id) return; e.target.checked ? PICKED.add(id) : PICKED.delete(id); pickChanged(); };
$("#people tbody").onclick = e => {
  const go = e.target.closest("[data-go]"), row = e.target.closest("tr[data-c]");
  if (go) { START = 1; return migrate([go.dataset.go], false); } // the row button means the next billing day
  if (row && !e.target.closest("input")) selectCustomer(row.dataset.c);
};
let VIEW = "list";
function setView(v) {
  VIEW = v;
  $$("#views button").forEach(b => b.setAttribute("aria-pressed", b.dataset.view === v));
  ["list", "schedule", "chart"].forEach(k => ($(`#${k}-view`).hidden = k !== v));
  $("#chips").style.visibility = v === "list" ? "" : "hidden"; // filters only apply to the list
  if (v === "chart") drawScatter();
  if (v === "schedule") drawSchedule();
  if (!SELECTED) drawPlan();
}
$("#views").onclick = e => { const b = e.target.closest("[data-view]"); if (b) setView(b.dataset.view); };

const units = (c, cur) => money(Math.round(c / 100) * 100, cur).replace(".00", "");
async function drawSchedule() {
  const days = await api("/api/schedule"), top = Math.max(...days.map(d => Math.max(d.usd, d.old_usd)));
  $("#schedule-view").innerHTML = days.map(d => {
    const gap = d.usd - d.old_usd, n = d.switching.length;
    return `<li><div class="when"><strong>${esc(d.date)}</strong><span class="sub">${n ? `${plural(n, "customer")} ${n === 1 ? "switches" : "switch"}` : "No one switches"}</span></div>
      <div class="bill-day"><div class="lane-bar"><i style="width:${d.usd / top * 100}%"></i><u style="left:${d.old_usd / top * 100}%"></u></div>
        <p><b>${units(d.usd, "usd")}</b> billed${d.eur ? `, plus ${units(d.eur, "eur")}` : ""}<span class="sub">${Math.abs(gap) < 100 ? "Same as the old plan" : `${units(Math.abs(gap), "usd")} ${gap < 0 ? "less" : "more"} than the old plan`}</span></p>
        ${n ? `<div class="names">${d.switching.map(c => `<button type="button" data-open="${esc(c.customer)}">${esc(c.name)}${c.phased ? " <small>phased in</small>" : ""}</button>`).join("")}</div>` : ""}</div></li>`;
  }).join("");
}
$("#schedule-view").onclick = e => { const b = e.target.closest("[data-open]"); if (b) selectCustomer(b.dataset.open); };

// Which billing day the next migration starts on: 1 is the next one.
let START = 1;
const startPicker = () => `<label class="start" for="start">Switch on<select id="start">${PREVIEW.billing_days.slice(0, 4).map((d, i) => `<option value="${i + 1}" ${START === i + 1 ? "selected" : ""}>${esc(d)}${i ? "" : ", next billing day"}</option>`).join("")}</select></label>`;
const onStart = again => { if ($("#start")) $("#start").onchange = e => { START = +e.target.value; again(); }; };

// Runs a slow action while the list keeps refreshing, so rows change as Stripe confirms each one.
async function working(label, fn) {
  if (WORKING) return;
  WORKING = true; document.body.classList.add("working");
  const skip = $("#skip"); skip.textContent = label; skip.disabled = true;
  const tick = setInterval(() => loadMap().catch(() => {}), 2500);
  try { return await fn(); } catch (e) { toast(e.message, true); }
  finally { clearInterval(tick); WORKING = false; skip.disabled = false; document.body.classList.remove("working"); await loadMap(); pollLog(); }
}
const migrate = (ids, canary) => working(`Scheduling ${plural(ids.length, "customer")}…`, async () => {
  const r = await api("/api/migrate", { method: "POST", body: { customers: ids, canary, start: START } });
  ids.forEach(i => PICKED.delete(i));
  const missed = (r.not_scheduled || []).length;
  toast(missed ? `${plural(missed, "customer")} couldn't be scheduled. See the activity feed.` : `${plural(ids.length, "customer")} scheduled`, !!missed);
});
$("#skip").onclick = () => working("Running billing day…", async () => { await api("/api/billing-day", { method: "POST" }); });

// Says what the last action did, then offers the one thing to do next.
function overview() {
  const pts = PREVIEW.points, st = PREVIEW.story, all = k => pts.filter(p => p.stage === k);
  const movable = pts.filter(p => MOVABLE.includes(p.status)), waiting = all("scheduled"), failed = pts.filter(p => p.status === "failed");
  const li = (kind, text) => `<li class="${kind}">${text}</li>`, names = a => a.length > 2 ? `${a.length} customers` : a.map(esc).join(" and ");
  const nextDay = PREVIEW.next_billing_day, due = waiting.filter(p => p.switch_date === nextDay).length;
  const next = (text, id, label) => `<div class="next"><h3>Next</h3><p>${text}</p><button type="button" class="btn primary" id="${id}">${label}</button></div>`;
  const skip = text => next(text, "next", `Skip to ${nextDay}`);
  const goOn = () => {
    if (PREVIEW.rollout === "paused" && !waiting.length && movable.length) return next(`The ${movable.length} others are safe on the old price. Select them to try again with a different first group.`, "pick-ready", `Select ${plural(movable.length, "customer")}`);
    if (due) return skip(`${plural(due, "customer")} ${due === 1 ? "switches" : "switch"} and ${due === 1 ? "gets" : "get"} a first bill.`);
    if (all("switched").some(p => p.status !== "failed")) return skip("The customers who switched get their first bill with AI usage. Glidepath checks each one against the limit before Stripe charges it.");
    if (waiting.length) return skip("A normal month passes. More customers switch after it.");
    return movable.length ? next(`${plural(movable.length, "customer")} can still move.`, "pick-ready", `Select ${plural(movable.length, "customer")}`) : "";
  };

  if (st.last_action === "schedule" && waiting.length) {
    const days = [...new Set(waiting.map(p => p.switch_date))].map(d => [d, waiting.filter(p => p.switch_date === d).length]).sort((a, b) => new Date(a[0]) - new Date(b[0]));
    const phased = waiting.filter(p => p.phase), run = PREVIEW.rollout === "running" && days.length > 1;
    return `<h2>${plural(waiting.length, "switch", "switches")} scheduled</h2><ul class="did">
      ${li("yes", `Each customer has a switch date in Stripe`)}
      ${days.map(([d, n], i) => li("yes", `<b>${esc(d)}:</b> ${plural(n, "customer")} ${n === 1 ? "switches" : "switch"}${run && i ? ", only if the first group pays" : ""}`)).join("")}
      ${phased.length ? li("yes", `${plural(phased.length, "customer")} got credits so their bill rises gradually`) : ""}
      ${li("same", "Nobody has been charged, and no price has changed yet")}</ul>${goOn()}
      <button type="button" class="link" id="see-schedule">See every switch date</button>`;
  }
  if (st.last_action === "billing") {
    const finished = !movable.length && !waiting.length && !all("switched").some(p => p.status !== "failed");
    const blocked = pts.filter(p => ["no_usage", "excluded", "stuck"].includes(p.status)).length, steps = [];
    if (st.switched.length) {
      steps.push(li("yes", `${names(st.switched)} moved from $30 a seat to $10 a seat plus $0.50 per AI ticket`));
      if (st.switch_paid) steps.push(li("yes", `${st.switch_paid === st.switched.length ? "All" : st.switch_paid} paid their first bill, ${sums(st.switch_total)} for seats`));
    }
    if (st.usage_paid) steps.push(li("yes", `${plural(st.usage_paid, "customer")} paid ${sums(st.usage_total)}, including ${st.tickets.toLocaleString("en-US")} AI tickets`));
    if (st.credited) steps.push(li("yes", `${plural(st.credited, "customer")} used ${sums(st.credit_total)} of phase-in credits`));
    if (st.usage_paid) steps.push(li("yes", st.capped ? `${plural(st.capped, "bill")} would have broken the limit, so Glidepath cut ${sums(st.cut_total)} before Stripe charged` : `Every bill was checked against the limit before Stripe charged it`));
    if (st.failed.length) steps.push(li("no", `${names(st.failed)}: card declined`));
    if (st.paused_now) steps.push(li("no", `Glidepath stopped the rollout and released ${plural(st.released, "customer")} before their price changed`));
    if (!finished && st.unchanged) steps.push(li("same", `${plural(st.unchanged, "other customer")} renewed on the old plan as usual`));
    if (finished) return `<h2>Migration complete</h2><ul class="did">
      ${li("yes", `<b>${plural(st.done, "customer")}</b> on AI pricing and paying for it`)}
      ${li("yes", `They used to pay ${sums(st.done_old)} a month. Their latest bills came to ${sums(st.done_new)}.`)}
      ${st.over_limit ? li("no", `${plural(st.over_limit, "bill")} went over the limit`) : li("yes", "No bill went over its limit")}
      ${failed.length ? li("no", `${names(failed.map(p => p.name))} switched, but the card was declined. Chase this one.`) : ""}
      ${blocked ? li("same", `${plural(blocked, "customer")} stayed on the old plan: key accounts, or no usage data to price`) : ""}</ul>
      <h3>On ${esc(st.day)}</h3><ul class="did">${steps.filter(x => !x.includes("declined")).join("")}</ul>`;
    return `<h2>${st.paused_now ? "Glidepath hit the brakes" : `${esc(st.day)}: bills are out`}</h2><ul class="did">${steps.join("")}</ul>${goOn()}`;
  }
  const ready = pts.filter(p => p.status === "ready").length;
  return `<h2>How a migration goes</h2><ol class="how">
      <li><b>Pick customers.</b> You see the effect on revenue and on every bill first.</li>
      <li><b>Schedule.</b> Stripe gets a switch date for each one. Nothing changes yet.</li>
      <li><b>Switch.</b> On billing day the new price starts. Three customers go first, as a safety check.</li>
      <li><b>First AI bill.</b> A month later usage is billed, never more than your limit above the old bill (${PREVIEW.cap_pct}% in this example).</li></ol>
    ${ready ? next(`${ready} customers are ready now, and ${pts.filter(p => p.status === "phase_in").length} more with credits to soften the rise.`, "pick-ready", "Select everyone who can move") : ""}`;
}

async function drawPlan() {
  const box = $("#detail"), ids = [...PICKED];
  if (!ids.length) {
    box.innerHTML = overview();
    if ($("#next")) $("#next").onclick = () => $("#skip").click();
    if ($("#see-schedule")) $("#see-schedule").onclick = () => setView("schedule");
    if ($("#pick-ready")) $("#pick-ready").onclick = () => pickAll(PREVIEW.points);
    return;
  }
  const r = PLAN = await api("/api/plan", { method: "POST", body: { customers: ids, canary: CANARY, start: START } });
  if (SELECTED || ids.length !== PICKED.size) return; // the selection moved on while this was loading
  const n = r.customers, first = r.going_first < n, tooFew = n <= 3, round = m => money(Math.round(m / 100) * 100, "").replace(".00", "");
  const row = (label, note, values) => `<div><dt>${label}${note ? `<span class="sub">${note}</span>` : ""}</dt><dd>${values.join("<br>")}</dd></div>`;
  const each = (k, extra = () => "") => r.money.filter(m => m[k]).map(m => `${SYM[m.currency]}${round(m[k])}${extra(m)}`);
  box.innerHTML = `<h2>${plural(n, "customer")} selected</h2>
    ${startPicker()}
    <button type="button" class="btn primary" id="migrate-all" ${WORKING ? "disabled" : ""}>Schedule ${plural(n, "customer")}</button>
    <label class="check ${tooFew ? "off" : ""}"><input type="checkbox" id="canary" ${CANARY && !tooFew ? "checked" : ""} ${tooFew ? "disabled" : ""}>
      <span><b>Send ${tooFew ? "a few" : "3"} first</b><span class="sub">${tooFew ? "Needs at least 4 customers." : first ? `${r.going_first} switch on ${esc(r.switch_date)}. The other ${n - r.going_first} follow on ${esc(r.rest_date)}, only if those ${r.going_first} pay and stay.` : `Off: all ${n} switch on ${esc(r.switch_date)}.`}</span></span></label>
    <dl class="sums">
      ${row("They pay today, a month", "", each("old"))}
      ${row("On the new plan, a month", "", each("new", m => ` <small>${signed(Math.round(m.change_pct))}</small>`))}
      ${row("Tokens cost you, a month", "To serve these customers", [units(r.ai_cost, "usd")])}
      ${row("First bill after the switch", "Seats only. AI usage is billed a month later, so plan for the dip.", each("first_run"))}
      ${r.phased ? row("Second bill, with usage", "After phase-in credits", each("second_run")) + row("Credits you give", `To phase in ${plural(r.phased, "customer")}`, each("credits")) : ""}
      ${row("Biggest rise for anyone", `${esc(r.worst.name)}, first bill with usage. The example limit is ${r.cap_pct}%.`, [signed(r.worst.pct)])}
      ${row("Bills that go up", "", [`${r.up} of ${n}`])}
      ${row("Glidepath's fee", "$299, plus $0.50 each once they move", [money(r.fee)])}
    </dl>
    <button type="button" class="link" id="clear">Clear selection</button>`;
  onStart(drawPlan);
  $("#canary").onchange = e => { CANARY = e.target.checked; drawPlan(); };
  $("#migrate-all").onclick = () => migrate(ids, CANARY && !tooFew);
  $("#clear").onclick = () => { PICKED.clear(); pickChanged(); };
}

function drawScatter() {
  const svg = $("#scatter"), W = svg.clientWidth, H = svg.clientHeight;
  if (!PREVIEW || !W) return;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const cap = PREVIEW.cap_pct, pts = PREVIEW.points, L = 52, B = 46;
  const xs = pts.map(p => p.old_total / 100), ys = pts.map(p => p.change_pct);
  const x0 = Math.log(Math.min(...xs)), x1 = Math.log(Math.max(...xs));
  const top = Math.max(cap + 20, ...ys) + 16, low = Math.min(-20, ...ys) - 8;
  const X = v => L + 22 + (Math.log(v) - x0) / (x1 - x0 || 1) * (W - L - 44);
  const Y = v => (top - v) / (top - low) * (H - B);
  const t = (x, y, s, a = "start", extra = 'font-size="13" fill="var(--muted)"') => `<text x="${x}" y="${y}" text-anchor="${a}" ${extra}>${s}</text>`;
  const strong = 'font-size="15" font-weight="700" fill="var(--ink)"';
  let s = `<rect x="${L}" y="0" width="${W - L}" height="${Y(cap)}" fill="var(--over-bg)"/><rect x="${L}" y="${Y(cap)}" width="${W - L}" height="${H - B - Y(cap)}" fill="var(--panel)"/>`;
  s += `<line x1="${L}" x2="${W}" y1="${Y(cap)}" y2="${Y(cap)}" stroke="var(--over)" stroke-width="2"/><line x1="${L}" x2="${W}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--ink)" stroke-dasharray="2 4"/>`;
  for (let y = Math.ceil(low / 20) * 20; y <= top; y += 20) if (Y(y) > 8) s += t(L - 10, Y(y) + 5, signed(y), "end");
  [50, 100, 200, 500, 1000, 2000, 5000].filter(v => X(v) >= L && Math.log(v) <= x1 + .05).forEach(v =>
    s += `<line x1="${X(v)}" x2="${X(v)}" y1="${H - B}" y2="${H - B + 6}" stroke="var(--ink)"/>` + t(X(v), H - B + 22, "$" + v.toLocaleString("en-US"), "middle"));
  s += t(W, H - 4, "Monthly bill today", "end");
  s += t(L + 14, 26, "Above the ceiling", "start", strong) + (W > 560 ? t(L + 14, 46, "Glidepath won't schedule these as they are") : "");
  s += t(W - 12, Y(cap) - 9, `+${cap}% ceiling`, "end", strong);
  const order = [...pts].sort((a, b) => (a.customer === SELECTED) - (b.customer === SELECTED));
  order.forEach(p => {
    const x = X(p.old_total / 100), y = Y(p.change_pct), over = p.change_pct > cap, sel = p.customer === SELECTED;
    const col = over ? "var(--over)" : "var(--blue)", halo = over ? "var(--over-bg)" : "var(--panel)";
    const name = `${p.name}, ${p.seats} seats, ${p.old_label} to ${p.new_label}, ${signed(p.change_pct)}`;
    const a = `data-c="${esc(p.customer)}" tabindex="0" role="button" aria-label="${esc(name)}"`;
    const r = sel ? 11 : 7.5;
    if (p.no_usage_data) s += `<path d="M${x} ${y - r - 2} L${x + r + 2} ${y} L${x} ${y + r + 2} L${x - r - 2} ${y} Z" fill="#fff" stroke="${sel ? "var(--ink)" : col}" stroke-width="${sel ? 3 : 2}" ${a}><title>${esc(name)}, no usage data</title></path>`;
    else s += `<circle cx="${x}" cy="${y}" r="${r}" fill="${p.excluded ? "#fff" : col}" stroke="${sel ? "var(--ink)" : p.excluded ? col : halo}" stroke-width="${sel ? 3 : 2}" ${a}><title>${esc(name)}</title></circle>`;
    if (sel) { const end = x > W - 250; s += t(end ? x + 8 : Math.max(L + 8, x - 8), y - 19, `${esc(p.name)}, ${signed(p.change_pct)}`, end ? "end" : "start", `${strong} paint-order="stroke" stroke="${halo}" stroke-width="5"`); }
  });
  svg.innerHTML = s;
}
const pick = el => el && selectCustomer(el.dataset.c);
$("#scatter").onclick = e => pick(e.target.closest("[data-c]"));
$("#scatter").onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(e.target.closest("[data-c]")); } };
const scatterSize = new ResizeObserver(() => drawScatter());
scatterSize.observe($("#scatter"));

// One or two sentences that say what this customer's move means, before any chart.
function gist(d, pt, m, ceil, diff, near) {
  const p = d.projection, name = esc(d.customer.name), bill = pt.bill, now = `${name} pays <b>${m(p.old_total)}</b> a month today.`;
  const then = near ? "On AI pricing they'd pay about the same." : `On AI pricing they'd pay about <b>${m(p.new_total)}</b>, ${m(Math.abs(diff))} ${diff < 0 ? "less" : "more"}.`;
  const safe = `Even if their AI use spikes, the first full bill can't go above <b>${m(ceil)}</b>.`;
  switch (d.status) {
    case "scheduled": return `${now} Nothing changes until <b>${esc(pt.switch_date)}</b>, and you can cancel until then. ${safe}`;
    case "switched": return pt.stage === "done" ? `${name} is on AI pricing. Their latest bill was <b>${m(bill.due)}</b>, against ${m(p.old_total)} on seat pricing.${bill.due > ceil ? ` The limit rises ${PREVIEW.cap_pct}% a month, so they reach the full price gradually.` : ""}`
      : `${name} has switched${bill ? ` and paid <b>${m(bill.due)}</b> for seats` : ""}. AI usage joins the next bill, which can't go above <b>${m(ceil)}</b>.`;
    case "failed": return `${name} switched, but their card was declined${bill ? ` for <b>${m(bill.due)}</b>` : ""}. Ask them for a new card.`;
    case "phase_in": return `${now} AI pricing would jump to <b>${m(p.new_total)}</b>, past your limit. Glidepath gives <b>${d.phase_in.total_label}</b> in credits over ${plural(d.phase_in.cycles, "month")}, and the limit rises ${PREVIEW.cap_pct}% a month until they reach the full price.`;
    case "no_usage": return `${now} You haven't shared any AI usage for them, so there's nothing to price yet.`;
    case "excluded": return `${now} They're a key account, and your Customer Success team asked to leave them out.`;
    case "stuck": return `${now} The jump is too big to phase in within 6 months, so they stay where they are.`;
    case "canceled": return `${name} has cancelled.`;
    default: return `${now} ${then} ${safe}`;
  }
}
const fmtPoint = cid => PREVIEW.points.find(p => p.customer === cid) || {};
async function selectCustomer(cid) {
  SELECTED = cid;
  drawScatter();
  $$("#people tr[data-c]").forEach(tr => tr.classList.toggle("sel", tr.dataset.c === cid));
  const d = await api("/api/customers/" + encodeURIComponent(cid));
  if (SELECTED !== cid) return;
  const c = d.customer, p = d.projection, cur = c.currency, m = v => money(v, cur);
  const ceil = Math.round(p.old_total * (1 + PREVIEW.cap_pct / 100));
  const max = Math.max(p.old_total, p.new_total, ceil), pc = v => (v / max * 100).toFixed(2) + "%";
  const seat = Math.min(p.seat_part, ceil), use = Math.max(0, Math.min(p.new_total, ceil) - seat), over = Math.max(0, p.new_total - ceil);
  const pt = fmtPoint(cid), facts = [plural(c.seats, "seat")], brokeLimit = p.new_total > ceil;
  if (c.pct_off) facts.push(`${c.pct_off}% coupon`);
  if (c.history.length) facts.push(`${Math.round(p.avg_usage).toLocaleString("en-US")} AI tickets a month`);
  const rate = cur === "eur" ? [2800, 900, 45] : [3000, 1000, 50], whole = v => m(v).replace(".00", ""), off = c.pct_off ? `, ${c.pct_off}% off` : "";
  const diff = p.new_total - p.old_total, near = Math.abs(p.change_pct) < 2;
  const bar = (label, total, parts) => `<div><div class="k"><span>${label}</span><strong>${m(total)}</strong></div><div class="bar">${parts}</div></div>`;
  let h = `<button type="button" class="link" id="back">Back to ${PICKED.size ? "the plan" : "overview"}</button>
    <div><h2>${esc(c.name)}</h2><p class="muted">${facts.join(", ")}</p></div><p class="gist">${gist(d, pt, m, ceil, diff, near)}</p>`;
  const proof = !c.history.length ? "" : `<div class="bars">
      ${bar(`Seat pricing <small>${plural(c.seats, "seat")} at ${whole(rate[0])}${off}</small>`, p.old_total, `<i style="width:${pc(p.old_total)};background:var(--ink)"></i>`)}
      <div class="new">${bar(`AI pricing <small>${signed(p.change_pct)}</small>`, p.new_total, `<i style="width:${pc(seat)};background:var(--blue)"></i><i style="width:${pc(use)};background:var(--blue-soft)"></i><i style="width:${pc(over)};background:var(--over)"></i>`)}
        <div class="tick" style="left:calc(${pc(ceil)} - 2px)"></div><div class="cap" style="left:${pc(ceil)}">First AI bill limit <b>${m(ceil)}</b></div></div>
      <p class="keys"><span><i style="background:var(--blue)"></i>${plural(c.seats, "seat")} at ${whole(rate[1])}${off}<b>${m(p.seat_part)}</b></span><span><i style="background:var(--blue-soft)"></i>${Math.round(p.avg_usage).toLocaleString("en-US")} AI tickets at ${m(rate[2])}<b>${m(p.usage_part)}</b></span>${brokeLimit ? `<span><i style="background:var(--over)"></i>Over your ${PREVIEW.cap_pct}% limit<b>${m(over)}</b></span>` : ""}</p>
    </div>
    <p class="cost"><span>Their tokens cost you<span class="sub">${tokens(pt.tokens)} a month</span></span><strong>${money(pt.ai_cost)}</strong></p>`;
  const rec = d.record && d.record.state !== "released" ? d.record : null;
  if (rec) {
    const step = (on, title, text, ref) => `<li class="${on}"><b>${title}</b><span class="sub">${text}</span>${ref ? `<code>${esc(ref)}</code>` : ""}</li>`;
    const [b0, b1] = rec.bills, switched = rec.state === "switched", usageBill = rec.bills.find(b => b.tickets && b.status === "paid");
    h += `<ol class="journey">${step("yes", "Scheduled in Stripe", `Switch set for ${esc(pt.switch_date)}`, rec.schedule_id)}
      ${step(switched ? "yes" : "todo", switched ? "Switched to the new plan" : "Switch to the new plan", switched ? `On ${esc(b0 ? b0.date : pt.switch_date)}` : `On ${esc(pt.switch_date)}`, switched ? rec.sub_id : "")}
      ${step(b0 ? (b0.status === "paid" ? "yes" : "no") : "todo", b0 && b0.status !== "paid" ? "Card declined" : "First bill, seats only", b0 ? `${m(b0.due)} ${b0.status === "paid" ? "paid" : "still owed"}` : `${m(d.forecast[0].due)} expected`, b0 && b0.invoice)}
      ${step(usageBill ? "yes" : "todo", "First bill with AI usage", b1 && usageBill ? `${m(usageBill.due)} paid for ${usageBill.tickets.toLocaleString("en-US")} tickets and seats. The limit was ${m(ceil)}.` : `About ${m(d.forecast[1].due)}. Can't go over ${m(ceil)}.`, usageBill && usageBill.invoice)}</ol>`;
  }
  const bills = d.record ? d.record.bills : [], act = (id, text, cls = "primary") => `<button type="button" class="btn ${cls}" id="${id}" ${WORKING ? "disabled" : ""}>${text}</button>`;
  if (d.status === "scheduled") h += `${act("undo", "Cancel this switch", "")}`;
  else if (d.status === "switched" || d.status === "failed") h += "";
  else if (d.status === "canceled") h += "";
  else if (["excluded", "no_usage", "stuck"].includes(d.status)) h += "";
  else if (d.status === "phase_in") h += `${startPicker()}${act("one", "Phase in and migrate")}`;
  else h += startPicker() + act("one", "Schedule the switch");
  h += proof;
  if (bills.length > 2) h += `<table><thead><tr><th>Billed</th><th class="num">AI tickets</th><th class="num">Paid</th></tr></thead><tbody>${bills.map(b =>
    `<tr><td>${esc(b.date)}</td><td class="num">${b.tickets.toLocaleString("en-US")}</td><td class="num">${b.status === "failed" ? "Declined" : m(b.due)}${b.credit ? `<span class="sub">${m(b.credit)} credit used</span>` : ""}${b.cut ? `<span class="sub">${m(b.cut)} cut to stay in limit</span>` : ""}</td></tr>`).join("")}</tbody></table>`;
  else if (!rec && d.forecast.length) h += `<table><thead><tr><th>Forecast bills</th><th class="num">Credit</th><th class="num">They pay</th></tr></thead><tbody>${d.forecast.map((b, i) =>
    `<tr><td>${i ? `Month ${i + 1}` : "Switch month"}<span class="sub">${i ? "Seats and AI usage" : "Seats only"}</span></td><td class="num">${b.credit ? m(-b.credit) : "–"}</td><td class="num"><b>${m(b.due)}</b>${b.cut ? `<span class="sub">${m(b.cut)} cut</span>` : ""}</td></tr>`).join("")}</tbody></table>`;
  if (d.stripe_seat_preview !== undefined && c.history.length) h += d.stripe_seat_preview === d.engine_seat_part
    ? `<p class="small-text muted">Checked with Stripe: its own preview of the seat charge is also ${d.stripe_seat_preview_label}.</p>`
    : `<p class="small-text bad">Stripe's invoice preview for the seats is ${d.stripe_seat_preview_label}, but ours is ${m(d.engine_seat_part)}.</p>`;
  if (!["excluded", "no_usage", "stuck", "canceled"].includes(d.status)) h += `<details><summary>Customer notice</summary><div class="notice">${esc(d.notice)}</div></details>`;
  $("#detail").innerHTML = h;
  $("#back").onclick = () => { SELECTED = null; drawList(); drawScatter(); drawPlan(); };
  onStart(() => {});
  if ($("#one")) $("#one").onclick = () => migrate([cid], false);
  if ($("#undo")) $("#undo").onclick = () => working("Cancelling…", async () => { await api(`/api/customers/${encodeURIComponent(cid)}/cancel`, { method: "POST" }); toast(`${c.name} stays on the old price`); });
}

// ----------------------------------------------------------- guardrail ---
// Only the next valid step can be pressed, so the demo can't run out of order.
function lockSteps() {
  if (!GUARD) return;
  const rec = GUARD.record, since = rec ? rec.post_switch_invoices.length : 0;
  const done = [!!rec, since >= 1, since >= 1 && (SPIKED || since >= 2), since >= 2];
  const open = [!rec, !!rec && since === 0, since >= 1, done[2]];
  const next = done.indexOf(false);
  $$("#g-steps li").forEach((li, i) => {
    const b = $(".btn", li);
    li.classList.toggle("done", done[i]);
    b.classList.toggle("primary", i === next);
    b.disabled = !open[i];
  });
}
async function loadGuardrail() { renderGuardrail(await api("/api/guardrail")); }
function renderGuardrail(g) {
  const invs = g.invoices.filter(i => i.reason !== "subscription_create");
  GUARD = g;
  lockSteps();
  const last = [...invs].reverse().find(i => i.guardrail && i.guardrail.cut > 0);
  const first = g.name.split(" ")[0];
  if (last) {
    const a = last.guardrail, m = v => money(v, a.currency), max = a.draft_total * 1.04, pc = v => (v / max * 100).toFixed(2) + "%";
    const afterCredit = a.draft_total - a.credits_applied;
    $("#g-title").textContent = `${first}'s ${m(a.draft_total).replace(".00", "")} draft stops at ${m(a.ceiling).replace(".00", "")}`;
    const col = (lo, hi, style, big, small) => `<div class="col"><div style="bottom:${pc(lo)};height:${pc(hi - lo)};${style}"><strong>${big}</strong><span>${small}</span></div></div>`;
    $("#g-math").innerHTML = `<div class="fall"><div class="sky" style="height:${(100 - a.ceiling / max * 100).toFixed(2)}%"></div>
      <div class="cols">
        ${col(0, a.draft_total, "background:var(--blue-soft)", m(a.draft_total), "draft invoice, with the usage spike")}
        ${col(afterCredit, a.draft_total, "background:#fff;outline:2px dashed var(--blue);outline-offset:-2px", m(-a.credits_applied), "phase-in credits")}
        ${col(a.ceiling, afterCredit, "background:var(--ink);color:#fff", m(-a.cut), "negative item, added by the webhook")}
        ${col(0, a.ceiling, "background:var(--blue);color:#fff", m(a.ceiling), `${esc(first)} pays, ${signed(Math.round((a.ceiling / a.baseline - 1) * 100))} on ${m(a.baseline)}`)}
      </div><div class="capnote" style="top:${(100 - a.ceiling / max * 100).toFixed(2)}%"><strong>+${STATE.cap_pct}% ceiling</strong></div></div>`;
  } else {
    $("#g-title").textContent = "A promise the software can't break";
    $("#g-math").innerHTML = `<div class="fall"><div class="sky" style="height:50%"></div><p class="hint">Run the four steps. The draft invoice lands here, against the ceiling.</p><div class="capnote" style="top:50%"><strong>+${STATE.cap_pct}% ceiling</strong></div></div>`;
  }
  $("#g-invoices").innerHTML = g.invoices.length ? `<h2>${esc(first)}'s invoices</h2><div class="scroll"><table><thead><tr><th>Date</th><th>What's on it</th><th class="num">Total</th><th class="num">Credits</th><th class="num">${g.invoices.some(i => i.status !== "paid") ? "Due" : "Paid"}</th></tr></thead><tbody>${
    [...g.invoices].reverse().map(i => `<tr><td style="white-space:nowrap">${esc(i.date)}</td><td>${i.lines.map(l => `${esc(l.description)} ${esc(l.amount)}`).join("<br>")}</td>
    <td class="num">${esc(i.total_label)}</td><td class="num">${i.credits_applied ? money(-i.credits_applied) : ""}</td><td class="num"><strong>${esc(i.due_label)}</strong>${i.status === "paid" ? "" : `<br>${esc(i.status)}`}</td></tr>`).join("")}</tbody></table></div>` : "";
}
$$("#g-steps button").forEach(b => b.onclick = async () => { await busy(b, async () => {
  const act = b.dataset.g;
  let g;
  if (act === "schedule") {
    const cid = (await api("/api/guardrail")).customer;
    await api(`/api/customers/${cid}/schedule`, { method: "POST", body: { accept_phase_in: true } });
    g = await api("/api/guardrail");
  } else if (act === "spike") { g = await api("/api/guardrail/spike", { method: "POST", body: { tickets: 1200 } }); SPIKED = true; }
  else g = await api("/api/guardrail/advance", { method: "POST" });
  renderGuardrail(g);
}); lockSteps(); });

// --------------------------------------------------------------- crash ---
function seatRow(total, billed, color) {
  let s = `<svg viewBox="0 0 ${total * 56} 74" role="img" aria-label="${billed} of ${total} seats billed">`;
  for (let i = 0; i < total; i++) {
    const x = i * 56;
    s += `<path d="M${x + 9} 3 H${x + 37} V36 H${x + 43} V56 H${x + 3} V36 H${x + 9} Z M${x + 10} 56 V71 M${x + 36} 56 V71" fill="${i < billed ? color : "none"}" stroke="${color}" stroke-width="3" stroke-linejoin="round"/>`;
  }
  return s + "</svg>";
}
function renderRun(mode, r) {
  const naive = mode === "naive", el = $("#crash-" + mode), color = naive ? "var(--over)" : "var(--blue)";
  const name = naive ? "Naive script" : "Glidepath";
  if (!r) {
    el.innerHTML = `<div class="t"><h2>${name}</h2></div>${seatRow(10, 0, "var(--edge)")}<p>${naive ? "Swaps the price and forgets the quantity." : "Uses a Subscription Schedule, passes the quantity and carries the coupon."}</p>`;
    return;
  }
  const c = r.customers[0], row = c.rows[0], n = r.customers.reduce((a, x) => a + x.rows.length, 0);
  el.innerHTML = `<div class="t"><h2>${name}</h2><strong>${r.pass ? `All ${n} invoices match` : naive ? "Wrong bill" : "Mismatch"}</strong></div>
    ${seatRow(c.seats, row.seats_billed || 0, color)}
    <p class="amount"><strong>${esc(row.actual)}</strong><span>charged, ${esc(row.expected)} expected</span></p>
    <p>${esc(c.name.replace(" (naive)", ""))} has ${c.seats} seats and was billed for ${row.seats_billed ?? 0}.</p>`;
  if (naive) $("#crash-title").textContent = `The naive script turns ${c.seats} seats into ${row.seats_billed}`;
  else $("#crash-cases").innerHTML = r.customers.map(x => `<section><h3>${esc(x.name)}</h3><p class="muted">${x.seats} seats, ${esc(x.currency.toUpperCase())}${x.coupon ? ", 20% coupon" : ""}</p>
    <div class="scroll"><table><thead><tr><th>Invoice</th><th class="num">Expected</th><th class="num">Charged</th><th class="num">Cut</th></tr></thead><tbody>${x.rows.map(y =>
      `<tr><td>${y.cycle === 1 ? "Switch" : "Cycle " + (y.cycle - 1)}</td><td class="num">${esc(y.expected)}</td><td class="num ${y.pass ? "" : "bad"}">${esc(y.actual)}</td><td class="num">${y.guardrail ? money(-y.guardrail, x.currency) : ""}</td></tr>`).join("")}</tbody></table></div></section>`).join("");
}
$$("[data-crash]").forEach(b => b.onclick = () => busy(b, async () =>
  renderRun(b.dataset.crash, await api("/api/crash-test/" + b.dataset.crash, { method: "POST" }))));

// -------------------------------------------------------------- canary ---
async function loadRollout() { renderRollout(await api("/api/rollout")); }
function renderRollout(r) {
  const dots = (n, cls) => `<div class="dots">${Array.from({ length: n }, (_, i) => `<i class="${typeof cls === "function" ? cls(i) : cls}"></i>`).join("")}</div>`;
  const lane = (n, text, d, wide) => `<div class="lane${wide ? " wide" : ""}"><strong>${n}</strong><p>${text}</p>${d}</div>`;
  if (r.status === "not_started") {
    $("#c-title").textContent = "5% go first, everyone else waits behind them";
    $("#c-out").innerHTML = `<div class="lanes">${lane(STATE.customers, "customers, all on the old price", dots(STATE.customers, "out"), true)}</div>`;
    return;
  }
  const n = r.cohort.length, th = r.thresholds, cancelTrip = r.status === "paused" && (r.reason || "").startsWith("cancel");
  const other = STATE.customers - n - r.rest.length - r.skipped.length;
  const switched = r.cohort_detail.filter(c => c.state === "switched").length;
  $("#c-title").textContent = { running: `${n} customers go first`, canary_passed: "The canary passed a full billing cycle",
    paused: cancelTrip ? `${plural(r.cancellations, "cancellation")} stopped the rollout` : `${plural(r.failures, "failed payment")} stopped the rollout` }[r.status];
  const restText = { running: "scheduled behind them", paused: "released, still on their old price", canary_passed: "switching at their renewal" }[r.status];
  const gauge = (name, v, lim, trip, note) => `<section class="gauge"><div class="k"><span>${name}</span><strong>${v} of ${n}</strong></div>
    <div class="track"><b class="${trip ? "trip" : ""}" style="width:${Math.min(100, v / n * 100)}%"></b><i style="left:${lim}%"></i></div><p class="muted small-text">${note}</p></section>`;
  const note = (trip, lim) => trip ? `Over the ${lim}% limit. This paused the rollout.` : `Pauses above ${lim}%.`;
  const why = {};
  r.skipped.forEach(s => (why[s.reason] ||= []).push(s.name));
  $("#c-out").innerHTML = `<div class="lanes">
      ${lane(n, switched ? "switched first" : "going first", dots(n, i => { const c = r.cohort_detail[i]; return c.counted_failure || c.counted_cancel ? "trip" : c.state === "switched" ? "" : c.state === "released" ? "out" : "wait"; }))}
      ${lane(r.rest.length, restText, dots(r.rest.length, r.status === "paused" ? "out" : "wait"), true)}
      ${lane(r.skipped.length, "held back at the start", dots(r.skipped.length, "held"))}
      ${other > 0 ? lane(other, "handled separately", dots(other, "")) : ""}
    </div>
    <div class="trio">
      ${gauge("Failed payments, first billing window", r.failures, th.max_failure_rate, r.status === "paused" && !cancelTrip, note(r.status === "paused" && !cancelTrip, th.max_failure_rate))}
      ${gauge("Cancellations, notice window", r.cancellations, th.max_cancel_rate, cancelTrip, note(cancelTrip, th.max_cancel_rate))}
      <section><table><thead><tr><th>Why they were held back</th><th class="num">Customers</th></tr></thead><tbody>${Object.entries(why).map(([k, v]) =>
        `<tr title="${esc(v.join(", "))}"><td>${esc(k)}</td><td class="num">${v.length}</td></tr>`).join("")}</tbody></table></section>
    </div>`;
}
$("#c-start").onclick = e => busy(e.target, async () => renderRollout(await api("/api/rollout/start", { method: "POST" })));
$("#c-advance").onclick = e => busy(e.target, async () => { renderRollout(await api("/api/rollout/advance", { method: "POST" })); setTimeout(loadRollout, 3000); });
$("#c-cancel").onclick = e => busy(e.target, async () => { renderRollout(await api("/api/rollout/cancel-two", { method: "POST" })); setTimeout(loadRollout, 3000); });

// -------------------------------------------------------------- charge ---
const FEE = 29900, EACH = 50;
function renderBill(moved) {
  const known = moved !== undefined;
  $("#pay-out").innerHTML = `<h2>One migration</h2>
    <div><span><b>Platform fee</b><span class="muted small-text">Stripe Checkout, by card</span></span><strong>${money(FEE)}</strong></div>
    <div><span><b>${known ? plural(moved, "subscriber") + " moved" : "Each subscriber moved"}</b><span class="muted small-text">Billing meter${known ? ", $0.50 each" : ""}</span></span><strong>${money(known ? moved * EACH : EACH)}</strong></div>
    ${known ? `<div class="total"><span><b>Total so far</b></span><strong>${money(FEE + moved * EACH)}</strong></div>` : ""}`;
}
$("#pay").onclick = e => busy(e.target, async () => {
  const r = await api("/api/checkout", { method: "POST" });
  renderBill(r.migrated_subscribers);
  window.open(r.url, "_blank");
});

// -------------------------------------------------------------- stripe ---
async function loadFeatures() {
  $("#s-note").textContent = STATE.mode === "live" ? "Calls made to your Stripe sandbox since this demo was set up."
    : "This is the simulator, so these calls went to a stand-in. Live mode makes the same calls to your Stripe sandbox.";
  $("#features tbody").innerHTML = (await api("/api/stripe")).map(f => `<tr class="${f.count ? "" : "unused"}"><td><b>${esc(f.name)}</b></td><td>${esc(f.use)}</td><td class="num"><b>${f.count.toLocaleString("en-US")}</b></td></tr>`).join("");
}

// ----------------------------------------------------------------- log ---
const VIA = { schedule: "Subscription Schedules", rollout: "Subscription Schedules", pause: "Subscription Schedules", switch: "Subscriptions",
  guardrail: "Invoice items", paid: "Webhooks", webhook: "Webhooks", usage: "Billing Meters", month: "Test Clocks", crash: "Test Clocks", checkout: "Checkout" };
let polling = false;
async function pollLog() {
  if (polling) return; // two overlapping polls would print the same lines twice
  polling = true;
  try {
    const rows = await api("/api/log?after=" + LOGSEQ);
    rows.forEach(e => {
      LOGSEQ = Math.max(LOGSEQ, e.seq);
      if (e.kind === "usage" && !SPIKED) { SPIKED = true; lockSteps(); } // survives a page reload
      const li = document.createElement("li");
      li.className = "k-" + e.kind + " fresh";
      li.textContent = li.title = e.message;
      if (VIA[e.kind]) { const tag = document.createElement("span"); tag.textContent = VIA[e.kind]; li.prepend(tag); }
      $("#log").prepend(li);
    });
  } catch (_) {} finally { polling = false; }
}
$("#feed-all").onclick = e => {
  const open = $("#feed").classList.toggle("open");
  e.target.textContent = open ? "Show less" : "Show all";
  e.target.setAttribute("aria-expanded", open);
  $("#log").scrollTop = 0;
};

// ---------------------------------------------------------------- boot ---
(async function boot() {
  STATE = await api("/api/state");
  $("#mode").textContent = STATE.mode === "live" ? "Stripe sandbox" : "Simulator";
  if (STATE.mode === "sim") {
    $("#reset").hidden = false;
    $("#reset").onclick = e => busy(e.target, async () => { await api("/api/reset", { method: "POST" }); location.href = "/"; });
  }
  renderRun("naive"); renderRun("glidepath"); renderBill();
  if (new URLSearchParams(location.search).get("paid")) { show("charge"); toast("Platform fee paid"); } else {
    PREVIEW = await api("/api/preview");
    show(PREVIEW.points.some(p => p.stage !== "old") || PREVIEW.story.last_action ? "map" : "start"); // mid-demo reloads go back to the list
  }
  pollLog(); setInterval(pollLog, 1500);
})();
