"""In-memory model of the slice of Stripe Billing that Glidepath uses.

It mirrors the behaviours the pitch depends on, including the sharp edges:

* changing an item's price without passing quantity resets quantity to 1
* a schedule phase with no discounts drops the subscription's coupon
* seats bill in advance, metered usage bills in arrears
* renewal invoices sit in draft for an hour after ``invoice.created``
* credit grants apply only to metered lines, only at finalization
* test clocks advance in time order and fire webhooks synchronously

Simplifications: a month is 30 days, no tax, no proration.
"""
from __future__ import annotations

import copy
import itertools
import math

from .gateway import Gateway

MONTH = 30 * 86400
HOUR = 3600
T0 = 1796083200  # 2026-12-01 00:00 UTC


def _r(x: float) -> int:
    return int(math.floor(x + 0.5))


class SimError(Exception):
    pass


class SimStripe(Gateway):
    mode = "sim"

    def __init__(self, start: int = T0):
        self.start = start
        self._seq = itertools.count(1)
        self.prices: dict[str, dict] = {}
        self.meters: dict[str, dict] = {}
        self.coupons: dict[str, dict] = {}
        self.clocks: dict[str, dict] = {}
        self.customers: dict[str, dict] = {}
        self.subs: dict[str, dict] = {}
        self.schedules: dict[str, dict] = {}
        self.invoices: dict[str, dict] = {}
        self.usage: list[tuple[str, str, int, int]] = []
        self.grants: list[dict] = []
        self.checkouts: dict[str, dict] = {}
        self.events: list[dict] = []
        self._idem: set[str] = set()
        self.on_event = None

    # ------------------------------------------------------------ helpers ---
    def _id(self, prefix: str) -> str:
        return f"{prefix}_sim{next(self._seq):05d}"

    def _emit(self, type_: str, obj: dict, previous: dict | None = None) -> None:
        ev = {"id": self._id("evt"), "type": type_,
              "data": {"object": copy.deepcopy(obj), "previous_attributes": previous or {}}}
        self.events.append(ev)
        if self.on_event:
            self.on_event(ev)

    def _ctime(self, customer: str) -> int:
        clock = self.customers[customer]["clock"]
        return self.clocks[clock]["time"] if clock else self.start

    def _pct(self, coupons: list[str]) -> float:
        return sum(self.coupons[c]["percent_off"] for c in coupons)

    # ------------------------------------------------------------ catalog ---
    def create_meter(self, event_name, display_name):
        mid = self._id("mtr")
        self.meters[mid] = {"id": mid, "event_name": event_name, "name": display_name}
        return mid

    def create_price(self, name, unit_amount, currency, metered=False, meter=None, one_time=False):
        pid = self._id("price")
        self.prices[pid] = {"id": pid, "name": name, "unit_amount": unit_amount,
                            "currency": currency, "metered": metered, "meter": meter,
                            "one_time": one_time}
        return pid

    def create_coupon(self, percent_off, name):
        cid = self._id("coupon")
        self.coupons[cid] = {"id": cid, "percent_off": percent_off, "name": name}
        return cid

    # ------------------------------------------------------------- clocks ---
    def create_clock(self, name, frozen_time=None):
        cid = self._id("clock")
        self.clocks[cid] = {"id": cid, "name": name, "time": frozen_time or self.start}
        return cid

    def delete_clock(self, clock_id):
        self.clocks.pop(clock_id)

    def clock_time(self, clock_id):
        return self.clocks[clock_id]["time"]

    def now(self):
        return self.start

    def advance_clock(self, clock_id, to_time):
        clock = self.clocks[clock_id]
        if to_time < clock["time"]:
            raise SimError("test clocks only move forward")
        on_clock = {c for c, v in self.customers.items() if v["clock"] == clock_id}
        while True:
            due = []
            for s in self.subs.values():
                if s["customer"] in on_clock and s["status"] == "active" \
                        and s["current_period_end"] <= to_time:
                    due.append((s["current_period_end"], 0, "renew", s["id"]))
            for inv in self.invoices.values():
                if inv["customer"] in on_clock and inv["status"] == "draft" \
                        and inv.get("finalize_at") is not None and inv["finalize_at"] <= to_time:
                    due.append((inv["finalize_at"], 1, "finalize", inv["id"]))
            if not due:
                break
            t, _, kind, oid = min(due)
            clock["time"] = t
            if kind == "renew":
                self._renew(self.subs[oid], t)
            else:
                self._finalize(self.invoices[oid], t)
        clock["time"] = to_time

    # --------------------------------------------------------- customers ---
    def create_customer(self, name, email, currency, clock=None, metadata=None):
        cid = self._id("cus")
        self.customers[cid] = {"id": cid, "name": name, "email": email, "currency": currency,
                               "clock": clock, "metadata": dict(metadata or {}), "card": "ok"}
        return cid

    def make_card_decline(self, customer):
        self.customers[customer]["card"] = "decline"

    def create_subscription(self, customer, items, coupon=None):
        t = self._ctime(customer)
        sid = self._id("sub")
        sub = {"id": sid, "customer": customer, "status": "active",
               "items": [self._item(i) for i in items],
               "coupons": [coupon] if coupon else [],
               "current_period_start": t, "current_period_end": t + MONTH,
               "schedule": None, "cancel_at_period_end": False}
        self.subs[sid] = sub
        lines = [self._advance_line(it) for it in sub["items"] if not self._metered(it)]
        inv = self._make_invoice(sub, lines, "subscription_create", t)
        self._finalize(inv, t)  # first invoice is charged immediately
        self._emit("customer.subscription.created", sub)
        return copy.deepcopy(sub)

    def _item(self, spec: dict) -> dict:
        price = self.prices[spec["price"]]
        qty = None if price["metered"] else spec.get("quantity", 1)  # Stripe's default is 1
        return {"id": self._id("si"), "price": spec["price"], "quantity": qty}

    def _metered(self, item: dict) -> bool:
        return self.prices[item["price"]]["metered"]

    def get_subscription(self, sub_id):
        return copy.deepcopy(self.subs[sub_id])

    def naive_switch(self, sub_id, new_prices):
        sub = self.subs[sub_id]
        prev = copy.deepcopy(sub["items"])
        licensed = [p for p in new_prices if not self.prices[p]["metered"]]
        metered = [p for p in new_prices if self.prices[p]["metered"]]
        seat = next(it for it in sub["items"] if not self._metered(it))
        seat["price"] = licensed[0]
        seat["quantity"] = 1  # price changed, quantity not passed -> reset to 1
        for p in metered:
            sub["items"].append(self._item({"price": p}))
        self._emit("customer.subscription.updated", sub, {"items": prev})
        return copy.deepcopy(sub)

    def set_cancel_at_period_end(self, sub_id):
        sub = self.subs[sub_id]
        sub["cancel_at_period_end"] = True
        self._emit("customer.subscription.updated", sub, {"cancel_at_period_end": False})

    def cancel_subscription(self, sub_id):
        sub = self.subs[sub_id]
        sub["status"] = "canceled"
        self._emit("customer.subscription.deleted", sub)

    # ----------------------------------------------------------- schedules ---
    def schedule_switch(self, sub_id, new_items, switch_at, coupons):
        sub = self.subs[sub_id]
        if sub["schedule"]:
            raise SimError(f"{sub_id} is already attached to a schedule")
        if (switch_at - sub["current_period_end"]) % MONTH or switch_at < sub["current_period_end"]:
            raise SimError("switch must land on a renewal date")
        sch = {"id": self._id("sub_sched"), "subscription": sub_id, "status": "active",
               "phases": [
                   {"start": sub["current_period_start"], "end": switch_at,
                    "items": copy.deepcopy(sub["items"]), "coupons": list(sub["coupons"])},
                   {"start": switch_at, "end": None,
                    "items": [dict(i) for i in new_items], "coupons": list(coupons)},
               ]}
        self.schedules[sch["id"]] = sch
        sub["schedule"] = sch["id"]
        return sch["id"]

    def release_schedule(self, schedule_id):
        sch = self.schedules[schedule_id]
        if sch["status"] != "active":
            return
        sch["status"] = "released"
        self.subs[sch["subscription"]]["schedule"] = None

    # ----------------------------------------------------------- billing ---
    def _advance_line(self, it: dict) -> dict:
        p = self.prices[it["price"]]
        return {"price": it["price"], "quantity": it["quantity"],
                "amount": p["unit_amount"] * it["quantity"],
                "description": f"{it['quantity']} × {p['name']}", "discountable": True}

    def _make_invoice(self, sub, lines, reason, t):
        cur = self.customers[sub["customer"]]["currency"]
        inv = {"id": self._id("in"), "customer": sub["customer"], "subscription": sub["id"],
               "status": "draft", "currency": cur, "billing_reason": reason, "created": t,
               "coupons": list(sub["coupons"]), "lines": lines, "finalize_at": None,
               "credits_applied": 0, "amount_due": 0, "total": 0}
        self._recalc(inv)
        self.invoices[inv["id"]] = inv
        return inv

    def _recalc(self, inv):
        pct = self._pct(inv["coupons"])
        for ln in inv["lines"]:
            ln["discount"] = _r(ln["amount"] * pct / 100) if ln["discountable"] else 0
        inv["total"] = sum(ln["amount"] - ln["discount"] for ln in inv["lines"])

    def _renew(self, sub, t):
        old_items = copy.deepcopy(sub["items"])
        prev_start = sub["current_period_start"]
        if sub["cancel_at_period_end"]:
            sub["status"] = "canceled"
            self._emit("customer.subscription.deleted", sub)
            return
        if sub["schedule"]:
            sch = self.schedules[sub["schedule"]]
            for i, ph in enumerate(sch["phases"][1:], start=1):
                if ph["start"] == t:
                    prev = copy.deepcopy(sub["items"])
                    sub["items"] = [self._item(spec) for spec in ph["items"]]
                    sub["coupons"] = list(ph["coupons"])  # no discounts in phase -> coupon gone
                    if i == len(sch["phases"]) - 1:
                        sch["status"] = "released"
                        sub["schedule"] = None
                    self._emit("customer.subscription.updated", sub, {"items": prev})
        sub["current_period_start"] = t
        sub["current_period_end"] = t + MONTH
        lines = []
        for it in old_items:  # arrears: usage for the period that just ended
            if not self._metered(it):
                continue
            p = self.prices[it["price"]]
            ev_name = self.meters[p["meter"]]["event_name"]
            used = sum(v for (e, c, v, ts) in self.usage
                       if e == ev_name and c == sub["customer"] and prev_start <= ts < t)
            lines.append({"price": it["price"], "quantity": used, "amount": _r(used * p["unit_amount"]),
                          "description": f"{used} × {p['name']} (usage)", "discountable": True})
        for it in sub["items"]:  # advance: seats for the period that starts now
            if not self._metered(it):
                lines.append(self._advance_line(it))
        inv = self._make_invoice(sub, lines, "subscription_cycle", t)
        inv["finalize_at"] = t + HOUR
        self._emit("invoice.created", inv)

    def _finalize(self, inv, t):
        inv = self.invoices[inv["id"]]
        metered_after = sum(ln["amount"] - ln["discount"] for ln in inv["lines"]
                            if self.prices.get(ln["price"] or "", {}).get("metered"))
        room = max(0, min(metered_after, inv["total"]))
        applied = 0
        for g in self.grants:
            if room <= 0:
                break
            if g["customer"] == inv["customer"] and g["currency"] == inv["currency"] \
                    and self._grant_live(g, t) and g["remaining"] > 0:
                take = min(g["remaining"], room)
                g["remaining"] -= take
                room -= take
                applied += take
        inv["credits_applied"] = applied
        inv["amount_due"] = max(0, inv["total"] - applied)
        inv["status"] = "open"
        inv["finalize_at"] = None
        self._emit("invoice.finalized", inv)
        if inv["amount_due"] > 0 and self.customers[inv["customer"]]["card"] == "decline":
            self._emit("invoice.payment_failed", inv)
        else:
            inv["status"] = "paid"
            self._emit("invoice.paid", inv)

    @staticmethod
    def _grant_live(g, t):
        return (g["effective_at"] is None or g["effective_at"] <= t) and \
               (g["expires_at"] is None or t < g["expires_at"])

    # ------------------------------------------------- usage and credits ---
    def report_usage(self, event_name, customer, value, timestamp, identifier=None):
        if identifier:
            if identifier in self._idem:
                return
            self._idem.add(identifier)
        self.usage.append((event_name, customer, int(value), timestamp))

    def create_credit_grant(self, customer, amount, currency, effective_at, expires_at, name):
        gid = self._id("credgr")
        self.grants.append({"id": gid, "customer": customer, "currency": currency,
                            "remaining": amount, "effective_at": effective_at,
                            "expires_at": expires_at, "name": name})
        return gid

    def void_credit_grant(self, grant_id):
        self.grants = [g for g in self.grants if g["id"] != grant_id]

    def metered_credit_balance(self, customer, currency):
        t = self._ctime(customer)
        return sum(g["remaining"] for g in self.grants if g["customer"] == customer
                   and g["currency"] == currency and self._grant_live(g, t))

    def add_invoice_item(self, invoice_id, customer, amount, currency, description, idempotency_key):
        if idempotency_key in self._idem:
            return
        inv = self.invoices[invoice_id]
        if inv["status"] != "draft":
            raise SimError("invoice is no longer a draft")
        self._idem.add(idempotency_key)
        inv["lines"].append({"price": None, "quantity": 1, "amount": amount,
                             "description": description, "discountable": False})
        self._recalc(inv)

    def get_invoice(self, invoice_id):
        return copy.deepcopy(self.invoices[invoice_id])

    def list_invoices(self, subscription, status=None):
        return sorted((copy.deepcopy(i) for i in self.invoices.values()
                       if i["subscription"] == subscription and status in (None, i["status"])), key=lambda i: (i["created"], i["id"]))

    def preview_switch(self, sub_id, new_items):
        sub = self.subs[sub_id]
        pct = self._pct(sub["coupons"])
        total = 0
        for spec in new_items:
            p = self.prices[spec["price"]]
            if not p["metered"]:
                amt = p["unit_amount"] * spec.get("quantity", 1)
                total += amt - _r(amt * pct / 100)
        return total

    def nth_renewal(self, sub, n):
        return sub["current_period_end"] + (n - 1) * MONTH

    # ------------------------------------------------------------ checkout ---
    def create_checkout(self, customer, amount, currency, description, success_url, cancel_url):
        sid = self._id("cs")
        self.checkouts[sid] = {"id": sid, "customer": customer, "amount": amount,
                               "currency": currency, "description": description,
                               "status": "open", "success_url": success_url}
        return f"/sim/checkout/{sid}"

    def complete_checkout(self, session_id):
        cs = self.checkouts[session_id]
        cs["status"] = "complete"
        self._emit("checkout.session.completed", cs)
        return cs
