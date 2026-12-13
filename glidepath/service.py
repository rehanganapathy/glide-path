"""Glidepath: preview, crash test, guardrail, rollout and canary on top of a Gateway."""
from __future__ import annotations

import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import engine as E
from . import features
from .gateway import Gateway
from .store import Store

RATES = {
    "usd": E.Rates("usd", old_seat=3000, new_seat=1000, usage_unit=50),
    "eur": E.Rates("eur", old_seat=2800, new_seat=900, usage_unit=45),
}
AI_EVENT = "gp_ai_resolved_ticket"
GP_EVENT = "gp_migrated_subscriber"
PLATFORM_FEE = 29900
PER_SUBSCRIBER = 50
DAY = 86400
CUT_LABEL = "Price-change limit"
TOKEN_PRICE = 500  # sample: what Supportly pays its AI provider, in US cents per million tokens


class Refused(Exception):
    """A guardrail or precondition stopped the action. Message is user-facing."""


def fmt_date(ts: int | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y")


class Glidepath:
    def __init__(self, gw: Gateway, store: Store, cap_pct: float = 15.0,
                 notice_days: int = 0, canary: E.CanaryConfig | None = None):
        self.gw = gw
        self.store = store
        self.cap_pct = cap_pct
        self.notice_days = notice_days
        self.canary = canary or E.CanaryConfig()
        self.store.data.setdefault("records", {})
        self.store.data.setdefault("clock_times", {})  # clock role -> its time, to save asking Stripe
        features.count(gw, self.store.data.setdefault("stripe_calls", {}))
        gw.on_event = self.handle_event
        if gw.mode == "live" and store["catalog"]:
            gw.metered_prices = {store["catalog"][k] for k in store["catalog"]
                                 if k.startswith("new_usage_") or k == "gp_subscriber"}

    # ===================================================== catalog + seed ===
    @property
    def cat(self) -> dict:
        return self.store["catalog"]

    def setup_catalog(self) -> dict:
        if self.cat:
            return self.cat
        gw, cat = self.gw, {}
        cat["meter_ai"] = gw.create_meter(AI_EVENT, "AI resolved tickets")
        cat["meter_gp"] = gw.create_meter(GP_EVENT, "Glidepath migrated subscribers")
        for cur, r in RATES.items():
            cat[f"old_seat_{cur}"] = gw.create_price(f"Seat (old plan, {cur.upper()})", r.old_seat, cur)
            cat[f"new_seat_{cur}"] = gw.create_price(f"Seat (new plan, {cur.upper()})", r.new_seat, cur)
            cat[f"new_usage_{cur}"] = gw.create_price(f"AI resolved ticket ({cur.upper()})", r.usage_unit,
                                                      cur, metered=True, meter=cat["meter_ai"])
        cat["gp_subscriber"] = gw.create_price("Glidepath migrated subscriber", PER_SUBSCRIBER, "usd",
                                               metered=True, meter=cat["meter_gp"])
        cat["coupon_20"] = gw.create_coupon(20, "Startup 20% off")
        self.store["catalog"] = cat
        self.store.save()
        return cat

    def _new_items(self, currency: str, seats: int) -> list[dict]:
        return [{"price": self.cat[f"new_seat_{currency}"], "quantity": seats},
                {"price": self.cat[f"new_usage_{currency}"]}]

    def _new_prices(self) -> set[str]:
        return {v for k, v in self.cat.items() if k.startswith(("new_seat_", "new_usage_"))}

    def _metered_prices(self) -> set[str]:
        return {v for k, v in self.cat.items() if k.startswith("new_usage_")}

    def add_customer(self, name: str, currency: str, seats: int, history: list[int],
                     clock_role: str | None = None, coupon: bool = False, role: str = "map",
                     key_account: bool = False) -> dict:
        clock = self.store["clocks"].get(clock_role) if clock_role else None
        cid = self.gw.create_customer(
            name, f"billing@{name.lower().replace(' ', '').replace('.', '')[:20]}.example",
            currency, clock=clock, metadata={"gp_usage": ",".join(map(str, history)), "gp_role": role})
        sub = self.gw.create_subscription(
            cid, [{"price": self.cat[f"old_seat_{currency}"], "quantity": seats}],
            coupon=self.cat["coupon_20"] if coupon else None)
        snap = {"id": cid, "name": name, "currency": currency, "seats": seats, "history": history,
                "sub_id": sub["id"], "pct_off": 20 if coupon else 0, "role": role,
                "key_account": key_account, "clock_role": clock_role, "clock": clock,
                "next_renewal": sub["current_period_end"]}
        return snap

    def _parallel(self, fn, items, workers: int | None = None) -> list:
        """fn over items, several at a time on live Stripe. Runs them all, then raises the first error."""
        with ThreadPoolExecutor(workers or self.gw.workers) as pool:
            jobs = [pool.submit(fn, i) for i in items]
        return [j.result() for j in jobs]

    def seed_demo(self, n_map: int = 46, seed: int = 7) -> None:
        """50 customers: 46 ordinary, 1 guardrail demo, 3 canary.

        All live on test clocks that start at the same moment, so the demo can skip to
        everyone's billing day together. Stripe allows 3 customers per clock.
        """
        self.setup_catalog()
        rng = random.Random(seed)
        st = self.store
        start = self.gw.now()
        for role in ["guardrail", "canary"] + [f"group{i}" for i in range(math.ceil(n_map / 3))]:
            if role not in st["clocks"]:
                st["clocks"][role] = self.gw.create_clock(f"Glidepath {role} demo", start)
                st["clock_times"][role] = start
        todo = []
        a = ["Acme", "Blue", "Cobalt", "Delta", "Echo", "Fable", "Granite", "Harbor", "Indigo",
             "Juniper", "Kestrel", "Lumen", "Maple", "Nimbus", "Orbit", "Pine", "Quill", "Rally",
             "Summit", "Tidal", "Umber", "Vector", "Willow", "Zephyr"]
        b = ["Labs", "Desk", "Cloud", "Works", "HQ", "Support", "Apps", "Logic", "Stack", "Systems"]
        names = rng.sample([f"{x} {y}" for x in a for y in b], n_map)
        for i, name in enumerate(names):
            cur = "eur" if i % 9 == 4 else "usd"
            seats = rng.choice([2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40])
            heavy = rng.random() < 0.08
            per_seat = rng.uniform(50, 75) if heavy else rng.lognormvariate(math.log(36), 0.35)
            hist = [max(0, int(seats * per_seat * rng.uniform(0.85, 1.15))) for _ in range(6)]
            if i % 17 == 3:
                hist = []  # seat-only customer, no usage in Stripe yet
            todo.append(dict(name=name, currency=cur, seats=seats, history=hist, coupon=(i % 11 == 6),
                             key_account=(i in (2, 13, 29)), clock_role=f"group{i // 3}"))
        todo.append(dict(name="Northwind Helpdesk", currency="usd", seats=10,
                         history=[700, 740, 780, 760, 790, 790], clock_role="guardrail", role="guardrail"))
        for name, hist in (("Brightline Support", [90, 110, 100]),
                           ("Juno Desk", [140, 120, 130]),
                           ("Mosaic Cards", [60, 70, 65])):
            todo.append(dict(name=name, currency="usd", seats=6, history=hist, clock_role="canary", role="canary"))
        for snap in self._parallel(lambda c: self.add_customer(**c), todo):
            st["customers"][snap["id"]] = snap
        self.gw.make_card_decline(snap["id"])  # the last canary customer's card will decline
        own = self.gw.create_customer("Supportly (Glidepath's customer)", "finance@supportly.example",
                                      "usd", metadata={"gp_role": "glidepath_customer"})
        st["glidepath_customer"] = own
        # without a subscription to the metered price, migrated subscribers would be counted but never billed
        st["glidepath_sub"] = self.gw.create_subscription(own, [{"price": self.cat["gp_subscriber"]}])["id"]
        st.log("setup", f"Seeded {len(st['customers'])} customers on the $30/seat plan")
        st.save()

    # ============================================================= preview ===
    def _projection(self, snap: dict) -> E.Projection:
        return E.project(RATES[snap["currency"]], snap["seats"], snap["history"],
                         self.cap_pct, snap["pct_off"])

    def _exclusion(self, snap: dict) -> str | None:
        rec = self._record_for_sub(snap["sub_id"])
        if rec and rec["group"] != "crash":
            return None
        if snap["key_account"]:
            return "Key account: excluded by Customer Success"
        if snap.get("has_custom_schedule"):
            return "Already has a schedule or custom price"
        return None

    def _phase(self, p: E.Projection) -> E.PhaseIn | None:
        if p.bucket != "breaks_guardrail":
            return None
        return E.phase_in(p.old_total, p.new_total, p.usage_part, self.cap_pct)

    def _status(self, snap: dict, p: E.Projection) -> str:
        """Where a customer stands, and so what can be done with them."""
        rec = self._record_for_sub(snap["sub_id"])
        if rec and rec["state"] != "released":
            failed = rec["bills"] and rec["bills"][-1]["status"] == "failed"
            return "failed" if failed else rec["state"]  # scheduled, switched, canceled
        if self._exclusion(snap):
            return "excluded"
        if not snap["history"]:
            return "no_usage"
        if p.bucket == "breaks_guardrail":
            return "phase_in" if self._phase(p) else "stuck"
        return "ready"

    def _stage(self, snap: dict) -> str:
        """One of four places a customer can be: old, scheduled, switched (seats billed), done (AI usage paid)."""
        rec = self._record_for_sub(snap["sub_id"])
        if not rec or rec["state"] in ("released", "canceled"):
            return "old"
        if rec["state"] == "scheduled":
            return "scheduled"
        return "done" if any(b["tickets"] and b["status"] == "paid" for b in rec["bills"]) else "switched"

    def story(self) -> dict:
        """What the last action did, in numbers, so the page can say it plainly."""
        day, mig = self.store.data.get("last_day"), self.store["migration"] or {}
        recs = [r for r in self.store["records"].values() if r["group"] != "crash"]
        billed = [(r, i, b) for r in recs for i, b in enumerate(r["bills"]) if b["date"] == day]
        paid = [x for x in billed if x[2]["status"] == "paid"]

        def total(rows, key):
            return {c: t for c in RATES if (t := sum(x[2][key] for x in rows if x[0]["currency"] == c))}
        usage = [x for x in paid if x[2]["tickets"]]
        finished = [r for r in recs if any(b["tickets"] and b["status"] == "paid" for b in r["bills"])]
        return {"last_action": self.store.data.get("last_action"), "day": day,
                "switched": [r["name"] for r, i, _ in billed if i == 0],
                "switch_paid": sum(1 for x in paid if x[1] == 0), "switch_total": total([x for x in paid if x[1] == 0], "due"),
                "failed": [r["name"] for r, _, b in billed if b["status"] == "failed"],
                "usage_paid": len(usage), "first_usage": sum(1 for x in usage if x[1] == 1),
                "tickets": sum(x[2]["tickets"] for x in usage), "usage_total": total(usage, "due"),
                "capped": sum(1 for x in billed if x[2]["cut"]), "cut_total": total(billed, "cut"),
                "credited": sum(1 for x in billed if x[2]["credit"]), "credit_total": total(billed, "credit"),
                "unchanged": len(self.store["customers"]) - len(billed),
                "paused_now": bool(day) and mig.get("paused_day") == day, "released": mig.get("released", 0),
                "over_limit": sum(1 for r in recs for b in r["bills"]
                                  if b["due"] > self.store["adjusted_invoices"].get(b["invoice"], {}).get("ceiling", math.inf)),
                "done": len(finished),
                "done_old": {c: t for c in RATES if (t := sum(r["baseline"] for r in finished if r["currency"] == c))},
                "done_new": {c: t for c in RATES if (t := sum([b for b in r["bills"] if b["status"] == "paid"][-1]["due"]
                                                             for r in finished if r["currency"] == c))}}

    def today(self) -> int:
        """The demo's date: the clock that's furthest behind."""
        return min(self.store["clock_times"].values(), default=self.gw.now())

    def next_billing_day(self) -> int:
        return min(s["next_renewal"] for s in self.store["customers"].values())

    @staticmethod
    def _ai_cost(snap: dict, tickets: float) -> tuple[int, int]:
        """Tokens behind these tickets, and what they cost Supportly in US cents. Sample data:
        each customer's tickets take a steady 40 to 80 thousand tokens."""
        per_ticket = random.Random("tokens " + snap["name"]).randrange(40, 81) * 1000
        tokens = round(tickets * per_ticket)
        return tokens, round(tokens * TOKEN_PRICE / 1e6)

    def setup(self) -> dict:
        """What Supportly shared with Glidepath, and why it wants to change its pricing."""
        snaps = list(self.store["customers"].values())
        avg = {s["id"]: self._projection(s).avg_usage for s in snaps}
        cost = {s["id"]: self._ai_cost(s, avg[s["id"]]) for s in snaps}
        counted = [s for s in snaps if s["history"] and s["currency"] == "usd"]
        curve = []
        for step in range(21):  # AI usage from today's level to three times it
            x = 1 + step / 10
            spend = sum(cost[s["id"]][1] for s in counted) * x
            curve.append({"x": x, "old": round(sum(self._projection(s).old_total for s in counted) - spend),
                          "new": round(sum(E.new_bill(RATES["usd"], s["seats"], avg[s["id"]] * x, s["pct_off"]).total
                                           for s in counted) - spend)})
        return {"customers": len(snaps), "seats": sum(s["seats"] for s in snaps),
                "revenue": {c: sum(self._projection(s).old_total for s in snaps if s["currency"] == c) for c in RATES},
                "tickets": round(sum(avg.values())), "tokens": sum(t for t, _ in cost.values()),
                "token_price": TOKEN_PRICE, "token_cost": sum(c for _, c in cost.values()),
                "counted": len(counted), "curve": curve, "cap_pct": self.cap_pct}

    def billing_days(self, n: int = 6) -> list[int]:
        first = {"current_period_end": self.next_billing_day()}
        return [self.gw.nth_renewal(first, i) for i in range(1, n + 1)]

    def schedule(self) -> list[dict]:
        """The coming billing days: who switches on each, and what everyone should be billed."""
        days = self.billing_days()
        out = [{"date": fmt_date(d), "switching": [], "usd": 0, "eur": 0, "old_usd": 0, "old_eur": 0} for d in days]
        for snap in self.store["customers"].values():
            p, cur, rec = self._projection(snap), snap["currency"], self._record_for_sub(snap["sub_id"])
            state = rec["state"] if rec else "released"
            if state == "canceled":
                continue
            bills = E.forecast(RATES[cur], snap["seats"], p.avg_usage, snap["pct_off"], self.cap_pct,
                               self._phase(p), months=24)
            since = len(rec["post_switch_invoices"]) if state == "switched" else 0
            for i, day in enumerate(days):
                due = p.old_total
                if state == "switched" or (state == "scheduled" and day >= rec["switch_at"] - DAY):
                    if state == "scheduled" and since == 0:
                        out[i]["switching"].append({"customer": snap["id"], "name": snap["name"], "currency": cur,
                                                    "old": p.old_total, "new": p.new_total,
                                                    "phased": bool(rec["phase_in"])})
                    due, since = bills[min(since, 23)]["due"], since + 1
                out[i][cur] += due
                out[i]["old_" + cur] += p.old_total
        return out

    def plan(self, ids: list[str], canary: bool = True, start: int = 1) -> dict:
        """Everything that follows from migrating these customers together."""
        rows, skipped = [], []
        for cid in ids:
            snap = self.store["customers"][cid]
            p = self._projection(snap)
            if self._status(snap, p) in ("ready", "phase_in"):
                phase = self._phase(p)
                rows.append((snap, p, phase, E.forecast(RATES[snap["currency"]], snap["seats"], p.avg_usage,
                                                        snap["pct_off"], self.cap_pct, phase)))
            else:
                skipped.append(snap["name"])
        money = []
        for cur in RATES:
            mine = [r for r in rows if r[0]["currency"] == cur]
            if mine:
                old, new = sum(r[1].old_total for r in mine), sum(r[1].new_total for r in mine)
                money.append({"currency": cur, "customers": len(mine), "old": old, "new": new,
                              "change_pct": round((new - old) / old * 100, 1),
                              "first_run": sum(r[3][0]["due"] for r in mine),
                              "second_run": sum(r[3][1]["due"] for r in mine),
                              "credits": sum(r[2].total_credit for r in mine if r[2])})
        worst = max(rows, key=lambda r: r[3][1]["due"] / r[1].old_total, default=None)
        going_first = self._cohort_size(len(rows)) if canary else len(rows)
        return {"customers": len(rows), "skipped": skipped, "money": money,
                "up": sum(r[1].new_total > r[1].old_total for r in rows),
                "down": sum(r[1].new_total < r[1].old_total for r in rows),
                "phased": sum(1 for r in rows if r[2]),
                "worst": {"name": worst[0]["name"], "pct": round(
                    (worst[3][1]["due"] / worst[1].old_total - 1) * 100, 1)} if worst else None,
                "ai_cost": sum(self._ai_cost(r[0], r[1].avg_usage)[1] for r in rows),
                "cap_pct": self.cap_pct, "going_first": going_first,
                "switch_date": fmt_date(self.billing_days(start)[-1]),
                "rest_date": fmt_date(self.billing_days(start + 2)[-1]),
                "fee": PLATFORM_FEE + PER_SUBSCRIBER * len(rows)}

    def preview(self) -> dict:
        points, totals = [], {"old": 0, "new": 0}
        counts = {b: 0 for b in E.BUCKETS}
        for snap in self.store["customers"].values():
            p = self._projection(snap)
            excl = self._exclusion(snap)
            rec = self._record_for_sub(snap["sub_id"])
            pt = {"customer": snap["id"], "name": snap["name"], "currency": snap["currency"],
                  "seats": snap["seats"], "role": snap["role"], "excluded": excl,
                  "no_usage_data": not snap["history"], "state": rec["state"] if rec else None,
                  "old_label": E.money(p.old_total, snap["currency"]),
                  "new_label": E.money(p.new_total, snap["currency"]), **p.as_dict(),
                  "tokens": self._ai_cost(snap, p.avg_usage)[0], "ai_cost": self._ai_cost(snap, p.avg_usage)[1],
                  "history": snap["history"], "pct_off": snap["pct_off"], "status": self._status(snap, p), "stage": self._stage(snap),
                  "released": bool(rec and rec["state"] == "released"),
                  "switch_date": fmt_date(rec["switch_at"]) if rec else None,
                  "bill": rec["bills"][-1] if rec and rec["bills"] else None}
            phase = self._phase(p)
            pt["phase"] = {"cycles": phase.cycles, "credit": phase.total_credit} if phase else None
            points.append(pt)
            counts[p.bucket] += 1
            if snap["currency"] == "usd":
                totals["old"] += p.old_total
                totals["new"] += p.new_total
        return {"cap_pct": self.cap_pct, "points": points, "counts": counts,
                "usd_mrr_old": totals["old"], "usd_mrr_new": totals["new"],
                "today": fmt_date(self.today()), "billing_days": [fmt_date(d) for d in self.billing_days()], "next_billing_day": fmt_date(self.next_billing_day()),
                "story": self.story(), "rollout": (self.store["migration"] or {}).get("status"),
                "rollout_reason": (self.store["migration"] or {}).get("reason")}

    def customer_detail(self, cid: str, verify: bool = True) -> dict:
        snap = self.store["customers"][cid]
        p = self._projection(snap)
        phase = self._phase(p)
        out = {"customer": snap, "status": self._status(snap, p),
               "forecast": E.forecast(RATES[snap["currency"]], snap["seats"], p.avg_usage, snap["pct_off"],
                                      self.cap_pct, phase) if snap["history"] else [], "projection": p.as_dict(),
               "phase_in": phase.as_dict() if phase else None,
               "can_schedule_as_is": p.bucket != "breaks_guardrail",
               "record": self._record_for_sub(snap["sub_id"])}
        if p.bucket == "breaks_guardrail":
            out["refusal"] = (f"Projected bill {E.money(p.new_total, snap['currency'])} is "
                              f"{p.change_pct:+.0f}% vs {E.money(p.old_total, snap['currency'])}, over "
                              f"the {self.cap_pct:g}% promise. "
                              + (f"Proposed: a {phase.cycles}-cycle phase-in with "
                                 f"{E.money(phase.total_credit, snap['currency'])} in usage credits."
                                 if phase else "No phase-in fits within 6 cycles: exclude."))
        if verify:
            try:
                out["stripe_seat_preview"] = self.gw.preview_switch(
                    snap["sub_id"], self._new_items(snap["currency"], snap["seats"]))
                out["engine_seat_part"] = p.seat_part
            except Exception as e:  # preview is a nice-to-have
                out["stripe_seat_preview_error"] = str(e)
        sub = self.gw.get_subscription(snap["sub_id"])
        out["notice"] = E.notice_text(snap["name"], snap["currency"], p,
                                      fmt_date(self._switch_time(snap, sub)), phase)
        return out

    # ============================================================ schedule ===
    def _record_for_sub(self, sub_id: str) -> dict | None:
        return self.store["records"].get(sub_id)

    def _customer_time(self, snap: dict) -> int:
        known = self.store["clock_times"].get(snap.get("clock_role"))
        return known or (self.gw.clock_time(snap["clock"]) if snap.get("clock") else self.gw.now())

    def _switch_time(self, snap: dict, sub: dict, not_before: int | None = None) -> int:
        earliest = self._customer_time(snap) + self.notice_days * DAY
        if not_before:
            earliest = max(earliest, not_before)
        n = 1
        while self.gw.nth_renewal(sub, n) < earliest:
            n += 1
        return self.gw.nth_renewal(sub, n)

    def schedule_customer(self, cid: str, accept_phase_in: bool = False, group: str = "pilot",
                          not_before: int | None = None) -> dict:
        snap = self.store["customers"][cid]
        rec = self._record_for_sub(snap["sub_id"])
        if rec and rec["state"] != "released":
            raise Refused(f"{snap['name']} is already scheduled")
        excl = self._exclusion(snap)
        if excl:
            raise Refused(f"{snap['name']}: {excl}")
        if not snap["history"]:
            raise Refused(f"{snap['name']} has no usage data, so there's nothing to price yet")
        p, phase = self._projection(snap), None
        if p.bucket == "breaks_guardrail":
            phase = self._phase(p)
            if not accept_phase_in or not phase:
                raise Refused(self.customer_detail(cid, verify=False).get("refusal"))
        return self._schedule(snap, p, phase, group, not_before)

    def _schedule(self, snap, p: E.Projection, phase: E.PhaseIn | None, group: str,
                  not_before: int | None = None, quiet: bool = False) -> dict:
        sub = self.gw.get_subscription(snap["sub_id"])
        if sub["schedule"]:
            snap["has_custom_schedule"] = True
            raise Refused(f"{snap['name']} already has a subscription schedule; excluded")
        switch_at = self._switch_time(snap, sub, not_before)
        sched_id = self.gw.schedule_switch(sub["id"], self._new_items(snap["currency"], snap["seats"]),
                                           switch_at, sub["coupons"])
        grants = []
        if phase and phase.total_credit:
            # one grant per cycle, live only while that cycle's usage invoice finalizes
            n0 = 1
            while self.gw.nth_renewal(sub, n0) < switch_at:
                n0 += 1
            for k, amt in enumerate(phase.per_cycle_credit, start=1):
                bill_at = self.gw.nth_renewal(sub, n0 + k)
                prev_at = self.gw.nth_renewal(sub, n0 + k - 1)
                grants.append({"cycle": k, "amount": amt, "id": self.gw.create_credit_grant(
                    snap["id"], amt, snap["currency"], effective_at=prev_at + DAY,
                    expires_at=bill_at + DAY, name=f"Glidepath phase-in, cycle {k}")})
        rec = {"sub_id": sub["id"], "customer": snap["id"], "name": snap["name"],
               "currency": snap["currency"], "seats": snap["seats"], "pct_off": snap["pct_off"],
               "baseline": p.old_total, "projected": p.new_total, "group": group,
               "state": "scheduled", "schedule_id": sched_id, "switch_at": switch_at,
               "phase_in": phase.as_dict() if phase else None, "grants": grants,
               "post_switch_invoices": [], "usage_invoices": [], "bills": [], "counted_cancel": False,
               "counted_failure": False,
               "notice": E.notice_text(snap["name"], snap["currency"], p, fmt_date(switch_at), phase)}
        with self.store.lock:
            self.store["records"][sub["id"]] = rec
        if not quiet:
            self.store.log("schedule", f"{snap['name']}: switch scheduled for {fmt_date(switch_at)}"
                           + (f" with {len(grants)} phase-in credit grants" if grants else ""),
                           customer=snap["id"])
        return rec

    # ============================================================= rollout ===
    def _cohort_size(self, eligible: int) -> int:
        # 5% of the whole subscriber base, drawn from the customers safe to move first
        return min(eligible, E.cohort_size(len(self.store["customers"]), self.canary.cohort_pct))

    def migrate(self, ids: list[str], canary: bool = True, start: int = 1) -> dict:
        """Schedule the chosen customers: phase-ins included, a few first if ``canary``.

        ``start`` picks the billing day: 1 is the next one.
        """
        begin = self.billing_days(start)[-1] - DAY
        snaps = [self.store["customers"][i] for i in ids]
        ready = [s for s in snaps if self._status(s, self._projection(s)) in ("ready", "phase_in")]
        if not ready:
            raise Refused("None of these customers can be migrated yet")
        self.store["last_action"] = "schedule"
        if canary and len(ready) > self._cohort_size(len(ready)):
            return self.start_rollout(ready, not_before=begin)

        def one(snap):
            try:
                self.schedule_customer(snap["id"], accept_phase_in=True, not_before=begin)
            except Exception as e:  # one bad customer mustn't stop the others
                self.store.log("error", f"{snap['name']} was not scheduled: {e}", customer=snap["id"])
                return snap["name"]
        return {"not_scheduled": [n for n in self._parallel(one, ready) if n]}

    def cancel_switch(self, cid: str) -> None:
        rec = self._record_for_sub(self.store["customers"][cid]["sub_id"])
        if not rec or rec["state"] != "scheduled":
            raise Refused("There's no pending switch to cancel")
        self._release(rec)
        self.store.log("schedule", f"{rec['name']}: switch cancelled, stays on the old price", customer=cid)

    def _release(self, rec: dict) -> None:
        self.gw.release_schedule(rec["schedule_id"])
        for g in rec["grants"]:  # otherwise the credits would outlive the switch they were for
            self.gw.void_credit_grant(g["id"])
        rec["grants"], rec["state"] = [], "released"

    def start_rollout(self, chosen: list[dict] | None = None, not_before: int | None = None) -> dict:
        """Canary rollout of the chosen customers, or of everyone who can move without a phase-in."""
        st = self.store
        if st["migration"] and st["migration"]["status"] == "running":
            raise Refused("A rollout is already running. Let its first customers finish, or turn off the canary.")
        snaps = chosen or [s for s in st["customers"].values()
                           if s["role"] in ("map", "canary")
                           and (self._record_for_sub(s["sub_id"]) or {"state": "released"})["state"] == "released"]
        eligible, skipped = [], []
        for s in snaps:
            p = self._projection(s)
            excl = self._exclusion(s)
            if excl:
                skipped.append({"name": s["name"], "reason": excl})
            elif p.bucket == "breaks_guardrail" and not chosen:
                skipped.append({"name": s["name"], "reason": "Breaks the guardrail: needs phase-in approval"})
            elif not s["history"]:
                skipped.append({"name": s["name"], "reason": "No usage data: import logs or shadow-meter first"})
            else:
                eligible.append((s, p))
        size = self._cohort_size(len(eligible))
        canary_role = [x for x in eligible if x[0]["role"] == "canary"]
        others = [x for x in eligible if x[0]["role"] != "canary"]
        others.sort(key=lambda x: x[1].change_pct)  # least risky first
        cohort = (canary_role + others)[:size]
        cohort_ids = {c[0]["id"] for c in cohort}
        rest = [x for x in eligible if x[0]["id"] not in cohort_ids]
        mig = {"status": "running", "cap_pct": self.cap_pct, "cohort": [], "rest": [],
               "cancellations": 0, "failures": 0, "reason": None, "released": 0,
               "skipped": skipped, "eligible": len(eligible)}
        st["migration"] = mig
        latest = 0
        for rec in self._parallel(lambda x: self._schedule(*x, self._phase(x[1]), "cohort", not_before, quiet=True), cohort):
            mig["cohort"].append(rec["sub_id"])
            latest = max(latest, rec["switch_at"])


        def follow(x):
            # 32 days skips the canary's next renewal: its first usage bill has to be paid before anyone else moves
            try:
                return self._schedule(*x, self._phase(x[1]), "rest", not_before=latest + 32 * DAY, quiet=True)
            except Exception as e:
                skipped.append({"name": x[0]["name"], "reason": str(e)})
        mig["rest"] = [r["sub_id"] for r in self._parallel(follow, rest) if r]
        st.log("rollout", f"Rollout started: canary of {len(mig['cohort'])} switching "
                          f"{fmt_date(latest)}, {len(mig['rest'])} more scheduled after it, "
                          f"{len(skipped)} held back")
        st.save()
        return self.rollout_status()

    def rollout_status(self) -> dict:
        mig = self.store["migration"]
        if not mig:
            return {"status": "not_started"}
        recs = self.store["records"]
        cohort = [recs[s] for s in mig["cohort"]]
        states = {}
        for s in mig["cohort"] + mig["rest"]:
            states[recs[s]["state"]] = states.get(recs[s]["state"], 0) + 1
        return {**mig, "cohort_detail": [{k: r[k] for k in ("name", "state", "switch_at", "counted_cancel",
                                                             "counted_failure", "sub_id")}
                                          for r in cohort],
                "states": states, "thresholds": self.canary.__dict__}

    def pause(self, reason: str) -> None:
        mig = self.store["migration"]
        if not mig or mig["status"] == "paused":
            return
        mig["status"] = "paused"
        mig["paused_day"] = fmt_date(self.next_billing_day())
        mig["reason"] = reason
        waiting = [r for r in self.store["records"].values()
                   if r["group"] in ("cohort", "rest") and r["state"] == "scheduled"]
        self._parallel(self._release, waiting)
        released = mig["released"] = len(waiting)
        self.store.log("pause", f"Rollout paused: {reason}. Released {released} schedules; "
                                "those customers stay on their old price.")
        self.store.save()

    def _check_canary(self) -> None:
        mig = self.store["migration"]
        if not mig or mig["status"] != "running":
            return
        verdict = E.canary_verdict(len(mig["cohort"]), mig["cancellations"], mig["failures"], self.canary)
        if verdict:
            self.pause(verdict)

    # ============================================================ webhooks ===
    def handle_event(self, raw: dict) -> None:
        ev = self.gw.normalize_event(raw)
        typ, obj = ev["type"], ev["object"]
        with self.store.lock:
            if typ == "invoice.created":
                self._on_invoice_created(obj)
            elif typ == "invoice.payment_failed":
                self._on_payment_failed(obj)
            elif typ == "invoice.paid":
                self._on_invoice_paid(obj)
            elif typ == "customer.subscription.updated":
                self._on_sub_updated(obj, ev["previous"])
            elif typ == "customer.subscription.deleted":
                self._on_sub_deleted(obj)
            elif typ in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
                # "completed" can arrive before a slow payment method has paid
                paid = obj.get("payment_status", "paid") != "unpaid"
                self.store.log("webhook", f"{typ}: Glidepath platform fee " + ("paid" if paid else "pending"))
            elif typ == "checkout.session.async_payment_failed":
                self.store.log("webhook", f"{typ}: Glidepath platform fee was not paid")

    def _on_invoice_created(self, inv: dict) -> None:
        rec = self._record_for_sub(inv.get("subscription") or "")
        if not rec or inv["status"] != "draft":
            return
        if inv["id"] in self.store["adjusted_invoices"]:
            return  # webhook retry
        new_prices = self._new_prices()
        if not any(ln["price"] in new_prices for ln in inv["lines"]):
            return  # still on the old plan
        if rec["state"] == "scheduled":
            self._mark_switched(rec)
        if inv["id"] not in rec["post_switch_invoices"]:
            rec["post_switch_invoices"].append(inv["id"])
        metered = self._metered_prices()
        metered_after = sum(ln["amount"] - ln["discount"] for ln in inv["lines"] if ln["price"] in metered)
        if metered_after > 0 and inv["id"] not in rec["usage_invoices"]:
            rec["usage_invoices"].append(inv["id"])
        k = max(1, len(rec["usage_invoices"]))
        ceil = E.ceiling(rec["baseline"], self.cap_pct, k)
        credits = self.gw.metered_credit_balance(rec["customer"], rec["currency"]) if metered_after else 0
        # a retry can find the cut already on the draft; size it from the total before the cut
        already = -sum(ln["amount"] for ln in inv["lines"] if (ln["description"] or "").startswith(CUT_LABEL))
        adj = E.guardrail_adjustment(inv["total"] + already, metered_after, credits, ceil)
        result = {**adj.as_dict(), "name": rec["name"], "currency": rec["currency"], "cycle": k,
                  "baseline": rec["baseline"], "invoice": inv["id"]}
        cur = rec["currency"]
        if adj.cut > 0:
            if not already:
                self.gw.add_invoice_item(
                    inv["id"], rec["customer"], -adj.cut, cur,
                    f"{CUT_LABEL}: this cycle is capped at {E.money(ceil, cur)} "
                    f"(+{self.cap_pct:g}% per cycle)", idempotency_key=f"glidepath-guardrail-{inv['id']}")
            self.store.log("guardrail", f"invoice.created for {rec['name']}: draft "
                           f"{E.money(adj.draft_total, cur)}, credits {E.money(adj.credits_applied, cur)}, "
                           f"cap {E.money(ceil, cur)} → added {E.money(-adj.cut, cur)}",
                           customer=rec["customer"], invoice=inv["id"])
        else:
            self.store.log("guardrail", f"invoice.created for {rec['name']}: "
                           f"{E.money(adj.expected_payable, cur)} is within the "
                           f"{E.money(ceil, cur)} cap, no change", customer=rec["customer"])
        # Last, on purpose: if anything above failed, the webhook errors, Stripe retries and
        # holds the draft, and the retry must run the whole check again.
        self.store["adjusted_invoices"][inv["id"]] = result
        self.store.save()

    def _mark_switched(self, rec: dict) -> None:
        rec["state"] = "switched"
        gp = self.store.data.get("glidepath_customer")
        if gp and rec["group"] != "crash":  # rehearsals aren't billable
            try:
                self.gw.report_usage(GP_EVENT, gp, 1, self.gw.now(), identifier=f"gp-migrated-{rec['sub_id']}")
            except Exception as e:
                self.store.log("error", f"could not meter migrated subscriber: {e}")
        self.store.log("switch", f"{rec['name']} switched to the new plan")

    def _record_bill(self, inv: dict, status: str) -> None:
        """Keep each bill after the switch, so the customer list can show what they really paid."""
        rec = self._record_for_sub(inv.get("subscription") or "")
        if not rec or inv["id"] not in rec["post_switch_invoices"]:
            return
        metered, cut = self._metered_prices(), (self.store["adjusted_invoices"].get(inv["id"]) or {}).get("cut", 0)
        bill = {"invoice": inv["id"], "date": fmt_date(inv["created"]), "status": status, "due": inv["amount_due"],
                "credit": inv["credits_applied"], "cut": cut,
                "tickets": sum(ln["quantity"] or 0 for ln in inv["lines"] if ln["price"] in metered)}
        at = next((i for i, b in enumerate(rec["bills"]) if b["invoice"] == inv["id"]), len(rec["bills"]))
        rec["bills"][at:at + 1] = [bill]  # Stripe can retry an old bill after newer ones exist
        if status == "paid" and rec["group"] != "crash":
            self.store.log("paid", f"{rec['name']} paid {E.money(bill['due'], rec['currency'])} "
                                   f"(old plan: {E.money(rec['baseline'], rec['currency'])})", customer=rec["customer"])

    def _on_payment_failed(self, inv: dict) -> None:
        self._record_bill(inv, "failed")
        rec = self._record_for_sub(inv.get("subscription") or "")
        mig = self.store["migration"]
        if not rec or not mig:
            return
        self.store.log("webhook", f"invoice.payment_failed for {rec['name']}", customer=rec["customer"])
        in_first_window = inv["id"] in rec["post_switch_invoices"][:2]
        if rec["sub_id"] in mig["cohort"] and in_first_window and not rec["counted_failure"]:
            rec["counted_failure"] = True
            mig["failures"] += 1
            self._check_canary()
        self.store.save()

    def _on_invoice_paid(self, inv: dict) -> None:
        self._record_bill(inv, "paid")
        mig = self.store["migration"]
        if not mig or mig["status"] != "running":
            return
        recs = [self.store["records"][s] for s in mig["cohort"]]
        if recs and all(len(r["usage_invoices"]) >= 1 and not r["counted_failure"] for r in recs):
            mig["status"] = "canary_passed"
            self.store.log("rollout", "Canary passed a full billing cycle; the rest proceed at renewal")
            self.store.save()

    def _on_sub_updated(self, sub: dict, previous: dict) -> None:
        rec = self._record_for_sub(sub["id"])
        mig = self.store["migration"]
        if not rec or not mig or rec["sub_id"] not in mig["cohort"]:
            return
        cancelling = sub["cancel_at_period_end"] and previous.get("cancel_at_period_end") is False
        seat_items = [i for i in sub["items"] if i["quantity"] is not None]
        downgraded = rec["state"] == "scheduled" and seat_items and seat_items[0]["quantity"] < rec["seats"]
        if (cancelling or downgraded) and rec["state"] == "scheduled" and not rec["counted_cancel"]:
            rec["counted_cancel"] = True
            mig["cancellations"] += 1
            what = "cancellation" if cancelling else "downgrade"
            self.store.log("webhook", f"customer.subscription.updated: {rec['name']} {what} "
                                      "in the notice window", customer=rec["customer"])
            self._check_canary()
            self.store.save()

    def _on_sub_deleted(self, sub: dict) -> None:
        rec = self._record_for_sub(sub["id"])
        mig = self.store["migration"]
        if not rec:
            return
        was = rec["state"]
        rec["state"] = "canceled"
        if mig and rec["sub_id"] in mig["cohort"] and was == "scheduled" and not rec["counted_cancel"]:
            rec["counted_cancel"] = True
            mig["cancellations"] += 1
            self.store.log("webhook", f"customer.subscription.deleted: {rec['name']} cancelled "
                                      "in the notice window", customer=rec["customer"])
            self._check_canary()
        self.store.save()

    # ====================================================== clock helpers ===
    def _subs_on_clock(self, clock_role: str) -> list[dict]:
        return [self.gw.get_subscription(s["sub_id"]) for s in self.store["customers"].values()
                if s.get("clock_role") == clock_role]

    def _drafts(self, subs: list[dict]) -> list[dict]:
        return [i for s in subs for i in self.gw.list_invoices(s["id"], status="draft")]

    def _await_guardrail(self, subs: list[dict], timeout: float = 60) -> None:
        """Wait until the webhook has checked every migrated draft. Never advance past one it hasn't."""
        new, deadline, handled = self._new_prices(), time.time() + timeout, -1
        while True:
            if len(self.store["adjusted_invoices"]) != handled:  # webhooks are landing, so keep waiting
                handled, deadline = len(self.store["adjusted_invoices"]), time.time() + timeout
            waiting = [i for i in self._drafts([s for s in subs if self._record_for_sub(s["id"])])
                       if i["id"] not in self.store["adjusted_invoices"]
                       and any(ln["price"] in new for ln in i["lines"])]
            if not waiting:
                return
            if time.time() > deadline:
                raise Refused(f"No invoice.created webhook for {len(waiting)} draft invoice(s), so the clock is "
                              "held and nobody is charged. Check that `stripe listen` is running, then try again.")
            self.gw.settle(2)

    def advance_to_next_renewal(self, clock_role: str | None = None, clock: str | None = None,
                                subs: list[dict] | None = None) -> int:
        """Advance a test clock just past the next renewal, let webhooks land, then
        past the one-hour draft window so invoices finalize and get charged."""
        clock = clock or self.store["clocks"][clock_role]
        subs = subs if subs is not None else self._subs_on_clock(clock_role)
        active = [s for s in subs if s["status"] == "active"]
        if not active:
            raise Refused("No active subscriptions on that clock")
        if self._drafts(active):  # an earlier run stopped here, waiting on webhooks: finish that one
            t = self.gw.clock_time(clock)
        elif clock_role and all(s["current_period_end"] > self.store["customers"][s["customer"]]["next_renewal"]
                                for s in active):
            # an earlier run gave up waiting but Stripe finished the renewal: catch up, don't skip a month
            t = max(self.gw.clock_time(clock) - 2 * 3600,
                    min(self.store["customers"][s["customer"]]["next_renewal"] for s in active))
        else:
            t = min(s["current_period_end"] for s in active)
            self.gw.advance_clock(clock, t + 300)
        self._await_guardrail(active)
        self.gw.advance_clock(clock, t + 2 * 3600)
        if clock_role:
            self.store["clock_times"][clock_role] = t + 2 * 3600
            for sub in self._subs_on_clock(clock_role):
                if sub["status"] == "active":
                    self.store["customers"][sub["customer"]]["next_renewal"] = sub["current_period_end"]
        self.gw.settle()
        return t

    def run_billing_day(self) -> dict:
        """Move everyone to the next billing day: a month of usage comes in, then invoices go out.

        Clocks already past that day (the Guardrail and Canary screens move their own) wait for the rest.
        """
        day = self.next_billing_day()
        due = [s for s in self.store["customers"].values() if s["next_renewal"] <= day + DAY]
        used = 0
        for s in due:
            rec = self._record_for_sub(s["sub_id"])
            if rec and rec["state"] == "switched":
                tickets = s["history"][len(rec["usage_invoices"]) % len(s["history"])]
                # the identifier makes a second try after an error count the month only once
                self.gw.report_usage(AI_EVENT, s["id"], tickets, self._customer_time(s) - 60,
                                     identifier=f"month-{s['sub_id']}-{s['next_renewal']}")
                used += tickets
        if used:
            self.store.log("month", f"Migrated customers resolved {used:,} tickets with AI this month")
            self.gw.settle(8)
        # advancing a clock is mostly waiting, so on live Stripe do them all at once
        roles = sorted({s["clock_role"] for s in due})
        self._parallel(self.advance_to_next_renewal, roles, workers=1 if self.gw.workers == 1 else len(roles))
        self.store["last_action"], self.store["last_day"] = "billing", fmt_date(day)
        self.store.log("month", f"Billing day {fmt_date(day)}: invoices are out")
        return self.preview()

    # =========================================================== demo beats ===
    def guardrail_snapshot(self) -> dict:
        snap = next(s for s in self.store["customers"].values() if s["role"] == "guardrail")
        rec = self._record_for_sub(snap["sub_id"])
        invs = self.gw.list_invoices(snap["sub_id"])
        return {"customer": snap["id"], "name": snap["name"], "record": rec,
                "clock_time": self.gw.clock_time(snap["clock"]),
                "invoices": [self._invoice_view(i) for i in invs]}

    def _invoice_view(self, inv: dict) -> dict:
        cur = inv["currency"]
        return {"id": inv["id"], "date": fmt_date(inv["created"]), "status": inv["status"],
                "reason": inv["billing_reason"], "total": inv["total"],
                "credits_applied": inv.get("credits_applied", 0),
                "amount_due": inv.get("amount_due", inv["total"]),
                "total_label": E.money(inv["total"], cur),
                "due_label": E.money(inv.get("amount_due", inv["total"]), cur),
                "lines": [{"description": ln["description"], "amount": E.money(ln["amount"] - ln["discount"], cur)}
                          for ln in inv["lines"]],
                "guardrail": self.store["adjusted_invoices"].get(inv["id"])}

    def guardrail_advance(self) -> dict:
        self.advance_to_next_renewal("guardrail")
        return self.guardrail_snapshot()

    def spike_usage(self, customer_role: str = "guardrail", tickets: int = 1200) -> dict:
        snap = next(s for s in self.store["customers"].values() if s["role"] == customer_role)
        ts = self.gw.clock_time(snap["clock"]) - 60
        self.gw.report_usage(AI_EVENT, snap["id"], tickets, ts)
        self.gw.settle(4)
        self.store.log("usage", f"{snap['name']}: reported {tickets} AI-resolved tickets (usage spike)")
        return self.guardrail_snapshot()

    def canary_advance(self) -> dict:
        self.advance_to_next_renewal("canary")
        return self.rollout_status()

    def canary_cancel_two(self) -> dict:
        mig = self.store["migration"]
        if not mig:
            raise Refused("Start the rollout first")
        for sub_id in mig["cohort"][:2]:
            self.gw.set_cancel_at_period_end(sub_id)
        self.gw.settle(4)
        return self.rollout_status()

    def checkout(self, base_url: str) -> dict:
        gp = self.store.data.get("glidepath_customer")
        switched = sum(1 for r in self.store["records"].values()
                       if r["state"] == "switched" and r["group"] != "crash")
        url = self.gw.create_checkout(gp, PLATFORM_FEE, "usd", "Glidepath migration platform fee",
                                      f"{base_url}/?paid=1", f"{base_url}/")
        self.store.log("checkout", f"Checkout session created for the $299 platform fee; "
                                   f"{switched} migrated subscribers metered at $0.50")
        return {"url": url, "migrated_subscribers": switched,
                "metered_label": E.money(switched * PER_SUBSCRIBER, "usd")}

    # ========================================================== crash test ===
    CRASH_CASES = [
        # name, currency, seats, coupon, usage per post-switch cycle
        ("Coupon Co", "usd", 10, True, [300, 320]),
        ("Euro GmbH", "eur", 4, False, [80, 90]),
        ("Heavy AI Inc", "usd", 10, False, [900, 1000]),
    ]

    def expected_invoices(self, currency: str, seats: int, pct_off: float,
                          usage: list[int]) -> list[int]:
        """Engine's expectation for the 3 post-switch invoices, guardrail included."""
        r = RATES[currency]
        baseline = E.old_bill(r, seats, pct_off)
        out = [E.new_bill(r, seats, 0, pct_off).total]  # switch: seats in advance, no usage yet
        for k, u in enumerate(usage, start=1):
            out.append(min(E.new_bill(r, seats, u, pct_off).total, E.ceiling(baseline, self.cap_pct, k)))
        return out

    def run_crash_test(self, mode: str = "glidepath") -> dict:
        if mode == "naive":
            return self._crash_naive()
        clock = self.gw.create_clock("Glidepath crash test")
        cases = []
        for name, cur, seats, coupon, usage in self.CRASH_CASES:
            cid = self.gw.create_customer(name, f"crash@{name.split()[0].lower()}.example", cur, clock=clock)
            sub = self.gw.create_subscription(cid, [{"price": self.cat[f"old_seat_{cur}"], "quantity": seats}],
                                              coupon=self.cat["coupon_20"] if coupon else None)
            snap = {"id": cid, "name": name, "currency": cur, "seats": seats, "history": usage,
                    "sub_id": sub["id"], "pct_off": 20 if coupon else 0, "role": "crash",
                    "key_account": False, "clock": clock, "clock_role": None}
            p = self._projection(snap)
            self._schedule(snap, p, None, "crash")
            cases.append((snap, usage))
        subs = lambda: [self.gw.get_subscription(c[0]["sub_id"]) for c in cases]  # noqa: E731
        self.advance_to_next_renewal(clock=clock, subs=subs())          # R1: the switch
        for cycle in range(2):                                           # R2, R3
            t = self.gw.clock_time(clock)
            for snap, usage in cases:
                self.gw.report_usage(AI_EVENT, snap["id"], usage[cycle], t - 60)
            self.gw.settle(8)  # meter events aggregate asynchronously in Stripe
            self.advance_to_next_renewal(clock=clock, subs=subs())
        results = []
        for snap, usage in cases:
            invs = [i for i in self.gw.list_invoices(snap["sub_id"]) if i["billing_reason"] != "subscription_create"]
            exp = self.expected_invoices(snap["currency"], snap["seats"], snap["pct_off"], usage)
            rows = []
            for k, e in enumerate(exp):
                inv = invs[k] if k < len(invs) else None
                actual = inv["amount_due"] if inv else None
                seat_q = next((ln["quantity"] for ln in (inv["lines"] if inv else [])
                               if ln["price"] == self.cat[f"new_seat_{snap['currency']}"]), None)
                ok = actual is not None and abs(actual - e) <= 1 and seat_q == snap["seats"]
                rows.append({"cycle": k + 1, "expected": E.money(e, snap["currency"]),
                             "actual": E.money(actual, snap["currency"]) if actual is not None else "missing",
                             "seats_billed": seat_q, "pass": ok,
                             "guardrail": (self.store["adjusted_invoices"].get(inv["id"]) or {}).get("cut")
                             if inv else None})
            results.append({"name": snap["name"], "currency": snap["currency"], "seats": snap["seats"],
                            "coupon": bool(snap["pct_off"]), "rows": rows,
                            "pass": all(r["pass"] for r in rows)})
        report = {"mode": "glidepath", "pass": all(r["pass"] for r in results), "customers": results}
        self.store["crash_tests"].append(report)
        self.store.log("crash", "Crash test (Glidepath): " + ("all invoices match" if report["pass"]
                                                              else "MISMATCH, see report"))
        return report

    def _crash_naive(self) -> dict:
        clock = self.gw.create_clock("Naive script crash test")
        name, cur, seats = "Coupon Co (naive)", "usd", 10
        cid = self.gw.create_customer(name, "naive@coupon.example", cur, clock=clock)
        sub = self.gw.create_subscription(cid, [{"price": self.cat[f"old_seat_{cur}"], "quantity": seats}],
                                          coupon=self.cat["coupon_20"])
        self.gw.naive_switch(sub["id"], [self.cat[f"new_seat_{cur}"], self.cat[f"new_usage_{cur}"]])
        self.advance_to_next_renewal(clock=clock, subs=[self.gw.get_subscription(sub["id"])])
        inv = [i for i in self.gw.list_invoices(sub["id"]) if i["billing_reason"] != "subscription_create"][0]
        exp = self.expected_invoices(cur, seats, 20, [])[0]
        seat_q = next((ln["quantity"] for ln in inv["lines"]
                       if ln["price"] == self.cat[f"new_seat_{cur}"]), None)
        report = {"mode": "naive", "pass": False if seat_q != seats or inv["amount_due"] != exp else True,
                  "customers": [{"name": name, "currency": cur, "seats": seats, "coupon": True,
                                 "pass": seat_q == seats and inv["amount_due"] == exp,
                                 "rows": [{"cycle": 1, "expected": E.money(exp, cur),
                                           "actual": E.money(inv["amount_due"], cur),
                                           "seats_billed": seat_q,
                                           "pass": seat_q == seats and inv["amount_due"] == exp}]}]}
        self.store["crash_tests"].append(report)
        self.store.log("crash", f"Crash test (naive script): 10-seat customer billed for {seat_q} seat(s)")
        return report
