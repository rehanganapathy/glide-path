"""Real Stripe backend (sandbox only), via the official stripe SDK.

Written against API version 2026-11-18 (stripe-python 17.x). SDK objects are not
dicts, so every response goes through ``_d`` before any code reads fields from it.
"""
from __future__ import annotations

import calendar
import json
import time
import uuid
from datetime import datetime, timezone

import stripe

from .gateway import Gateway

CHECKOUT_TAG = "glidepath_fee_qmzrtwkp"  # shows up in the Dashboard's Checkout reports

# Stripe accounts in India must have a name and address on foreign-currency charges
# (https://stripe.com/docs/india-exports). Harmless elsewhere. Demo customers are fictional.
DEMO_ADDRESS = {"line1": "1 Example Street", "city": "San Francisco", "state": "CA",
                "postal_code": "94103", "country": "US"}


def _d(obj) -> dict:
    """Plain nested dicts from an SDK object (or a dict, or None)."""
    if obj is None:
        return {}
    return obj if isinstance(obj, dict) else obj.to_dict()


def _get(d: dict, *path, default=None):
    cur = d
    for p in path:
        if not isinstance(cur, dict) or cur.get(p) is None:
            return default
        cur = cur[p]
    return cur


def _ref(x) -> str | None:
    """The id of a field that is either an id or an expanded object."""
    return x.get("id") if isinstance(x, dict) else x


class LiveStripe(Gateway):
    mode = "live"
    workers = 6  # stays well under the sandbox rate limit

    def __init__(self, api_key: str, http_client=None):
        if not (api_key or "").startswith(("rk_test_", "sk_test_")) or api_key.endswith("..."):
            raise ValueError("LiveStripe only runs against a sandbox: set STRIPE_SECRET_KEY to an "
                             "rk_test_ or sk_test_ key")
        self.api = stripe.StripeClient(api_key, max_network_retries=3, http_client=http_client).v1
        self.metered_prices: set[str] = set()

    # ------------------------------------------------------------ catalog ---
    def create_meter(self, event_name, display_name):
        # An event name can belong to one active meter only, so reuse it when reseeding.
        for m in self.api.billing.meters.list({"status": "active", "limit": 100}).auto_paging_iter():
            if m.event_name == event_name:
                return m.id
        return self.api.billing.meters.create({
            "display_name": display_name, "event_name": event_name,
            "default_aggregation": {"formula": "sum"},
            "customer_mapping": {"type": "by_id", "event_payload_key": "stripe_customer_id"},
            "value_settings": {"event_payload_key": "value"}}).id

    def create_price(self, name, unit_amount, currency, metered=False, meter=None, one_time=False):
        params = {"currency": currency, "unit_amount": unit_amount,
                  "product_data": {"name": name}, "nickname": name}
        if not one_time:
            params["recurring"] = {"interval": "month"}
            if metered:
                params["recurring"].update(usage_type="metered", meter=meter)
        p = self.api.prices.create(params)
        if metered:
            self.metered_prices.add(p.id)
        return p.id

    def create_coupon(self, percent_off, name):
        return self.api.coupons.create({"percent_off": percent_off, "duration": "forever", "name": name}).id

    # ------------------------------------------------------------- clocks ---
    def create_clock(self, name, frozen_time=None):
        return self.api.test_helpers.test_clocks.create(
            {"frozen_time": frozen_time or int(time.time()), "name": name}).id

    def clock_time(self, clock_id):
        return self.api.test_helpers.test_clocks.retrieve(clock_id).frozen_time

    def advance_clock(self, clock_id, to_time, timeout=600):
        # Usually ~10s, but a month with metered usage has taken over 2 minutes.
        self.api.test_helpers.test_clocks.advance(clock_id, {"frozen_time": to_time})
        self._wait_clock(clock_id, timeout)

    def _wait_clock(self, clock_id, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = self.api.test_helpers.test_clocks.retrieve(clock_id).status
            if status == "ready":
                return
            if status == "internal_failure":
                raise RuntimeError(f"test clock {clock_id} failed to advance")
            time.sleep(3)
        raise TimeoutError(f"test clock {clock_id} still advancing after {timeout}s")

    def delete_clock(self, clock_id):
        """Deletes the clock and every customer on it."""
        self._wait_clock(clock_id, 600)  # Stripe refuses while it's advancing
        self.api.test_helpers.test_clocks.delete(clock_id)

    def now(self):
        return int(time.time())

    # --------------------------------------------------------- customers ---
    def create_customer(self, name, email, currency, clock=None, metadata=None):
        params = {"name": name, "email": email, "address": DEMO_ADDRESS, "payment_method": "pm_card_visa",
                  "invoice_settings": {"default_payment_method": "pm_card_visa"},
                  "metadata": {**(metadata or {}), "gp_currency": currency}}
        if clock:
            params["test_clock"] = clock
        return self.api.customers.create(params).id

    def make_card_decline(self, customer):
        # 4000 0000 0000 0341: attaches fine, declines when charged
        pm = self.api.payment_methods.attach("pm_card_chargeCustomerFail", {"customer": customer})
        self.api.customers.update(customer, {"invoice_settings": {"default_payment_method": pm.id}})

    def create_subscription(self, customer, items, coupon=None):
        params = {"customer": customer, "items": [self._item_param(i) for i in items],
                  "proration_behavior": "none", "expand": ["discounts"],
                  "off_session": True}  # nobody is present to answer a 3D Secure prompt
        if coupon:
            params["discounts"] = [{"coupon": coupon}]
        sub = self._norm_sub(_d(self.api.subscriptions.create(params)))
        if sub["status"] != "active":
            raise RuntimeError(f"{sub['id']} is {sub['status']}: its first payment did not go through")
        return sub

    def _item_param(self, spec):
        out = {"price": spec["price"]}
        if spec["price"] not in self.metered_prices and spec.get("quantity") is not None:
            out["quantity"] = spec["quantity"]
        return out

    def _raw_sub(self, sub_id) -> dict:
        return _d(self.api.subscriptions.retrieve(sub_id, {"expand": ["discounts"]}))

    def get_subscription(self, sub_id):
        return self._norm_sub(self._raw_sub(sub_id))

    def _seat_item(self, sub_id) -> str:
        return next(i["id"] for i in self._raw_sub(sub_id)["items"]["data"]
                    if _ref(i["price"]) not in self.metered_prices)

    def naive_switch(self, sub_id, new_prices):
        seat = self._seat_item(sub_id)
        items = [{"price": p} if p in self.metered_prices else {"id": seat, "price": p}  # quantity "forgotten"
                 for p in new_prices]
        self.api.subscriptions.update(sub_id, {"items": items, "proration_behavior": "none"})
        return self.get_subscription(sub_id)

    def set_cancel_at_period_end(self, sub_id):
        self.api.subscriptions.update(sub_id, {"cancel_at_period_end": True})

    def cancel_subscription(self, sub_id):
        self.api.subscriptions.cancel(sub_id)

    def _norm_sub(self, s: dict) -> dict:
        items = _get(s, "items", "data", default=[])
        coupons = []
        for disc in s.get("discounts") or []:
            cid = _ref(_get(disc, "source", "coupon") or _get(disc, "coupon"))  # None when unexpanded
            if cid:
                coupons.append(cid)
        first = items[0] if items else {}
        return {
            "id": s["id"], "customer": _ref(s["customer"]), "status": s["status"],
            "items": [{"id": i["id"], "price": _ref(i["price"]),
                       "quantity": None if _ref(i["price"]) in self.metered_prices
                       else i.get("quantity")} for i in items],
            "coupons": coupons,
            "current_period_start": first.get("current_period_start") or s.get("current_period_start"),
            "current_period_end": first.get("current_period_end") or s.get("current_period_end"),
            "schedule": _ref(s.get("schedule")),
            "cancel_at_period_end": bool(s.get("cancel_at_period_end")),
        }

    # ----------------------------------------------------------- schedules ---
    def schedule_switch(self, sub_id, new_items, switch_at, coupons):
        sched = _d(self.api.subscription_schedules.create({"from_subscription": sub_id}))
        cur = sched["phases"][0]
        # An update unsets whatever it leaves out, so restate the current phase in full.
        current_items = [self._item_param({"price": _ref(i["price"]), "quantity": i.get("quantity")})
                         for i in cur["items"]]
        shared = {"proration_behavior": "none"}
        if coupons:
            shared["discounts"] = [{"coupon": c} for c in coupons]
        try:
            self.api.subscription_schedules.update(sched["id"], {
                "end_behavior": "release",
                "proration_behavior": "none",
                "phases": [
                    {"start_date": cur["start_date"], "end_date": switch_at, "items": current_items, **shared},
                    {"items": [self._item_param(i) for i in new_items],
                     "duration": {"interval": "month", "interval_count": 1}, **shared},
                ]})
        except Exception:
            self.api.subscription_schedules.release(sched["id"])  # don't leave a half-made schedule attached
            raise
        return sched["id"]

    def release_schedule(self, schedule_id):
        if self.api.subscription_schedules.retrieve(schedule_id).status in ("not_started", "active"):
            self.api.subscription_schedules.release(schedule_id)

    # ------------------------------------------------- usage and credits ---
    def report_usage(self, event_name, customer, value, timestamp, identifier=None):
        self.api.billing.meter_events.create({
            "event_name": event_name, "timestamp": timestamp, "identifier": identifier or str(uuid.uuid4()),
            "payload": {"stripe_customer_id": customer, "value": str(int(value))}})

    def create_credit_grant(self, customer, amount, currency, effective_at, expires_at, name):
        params = {"customer": customer, "name": name, "category": "promotional",
                  "amount": {"type": "monetary", "monetary": {"currency": currency, "value": amount}},
                  "applicability_config": {"scope": {"price_type": "metered"}}}
        if effective_at:
            params["effective_at"] = effective_at
        if expires_at:
            params["expires_at"] = expires_at
        return self.api.billing.credit_grants.create(params).id

    def void_credit_grant(self, grant_id):
        self.api.billing.credit_grants.void_grant(grant_id)

    def metered_credit_balance(self, customer, currency):
        s = _d(self.api.billing.credit_balance_summary.retrieve({
            "customer": customer,
            "filter": {"type": "applicability_scope", "applicability_scope": {"price_type": "metered"}}}))
        monetary = [_get(b, "available_balance", "monetary", default={}) for b in s.get("balances") or []]
        return sum(int(m.get("value") or 0) for m in monetary if m.get("currency") == currency)

    # ------------------------------------------------------------ invoices ---
    def add_invoice_item(self, invoice_id, customer, amount, currency, description, idempotency_key):
        self.api.invoice_items.create(
            {"customer": customer, "invoice": invoice_id, "amount": amount, "currency": currency,
             "description": description, "discountable": False},
            {"idempotency_key": idempotency_key})

    def get_invoice(self, invoice_id):
        d = _d(self.api.invoices.retrieve(invoice_id))
        d["lines"] = {"data": [_d(x) for x in self.api.invoices.line_items.list(
            invoice_id, {"limit": 100}).auto_paging_iter()]}
        return self._norm_invoice(d)

    def list_invoices(self, subscription, status=None):
        params = {"subscription": subscription, "limit": 100}
        if status:
            params["status"] = status
        out = [self.get_invoice(i.id) for i in self.api.invoices.list(params).auto_paging_iter()]
        return sorted(out, key=lambda i: (i["created"], i["id"]))

    def _norm_invoice(self, d: dict) -> dict:
        lines = []
        for ln in _get(d, "lines", "data", default=[]):
            lines.append({"price": _ref(_get(ln, "pricing", "price_details", "price") or ln.get("price")),
                          "amount": ln.get("amount", 0),
                          "discount": sum(int(x.get("amount") or 0) for x in ln.get("discount_amounts") or []),
                          "quantity": ln.get("quantity"), "description": ln.get("description"),
                          "discountable": ln.get("discountable", True)})
        # this list mixes coupons and billing credits; only the credits are ours
        credits = sum(int(x.get("amount") or 0) for x in d.get("total_pretax_credit_amounts") or []
                      if x.get("type") == "credit_balance_transaction")
        return {"id": d["id"], "customer": _ref(d["customer"]),
                "subscription": _ref(_get(d, "parent", "subscription_details", "subscription")
                                     or d.get("subscription")),
                "status": d["status"],
                # Stripe's total, even on a draft, is already net of billing credits. The engine
                # works from the total before credits, so put them back or they'd count twice.
                "total": d.get("total", 0) + credits, "currency": d["currency"],
                "billing_reason": d.get("billing_reason"), "created": d.get("created"),
                "lines": lines, "credits_applied": credits, "amount_due": d.get("amount_due", 0)}

    def preview_switch(self, sub_id, new_items):
        items = [{"id": self._seat_item(sub_id), "deleted": True}]
        items += [self._item_param(i) for i in new_items]
        return self.api.invoices.create_preview({
            "subscription": sub_id,
            "subscription_details": {"items": items, "proration_behavior": "none"}}).total

    def nth_renewal(self, sub, n):
        """Monthly renewals keep the anchor's day of month, clamped to month end."""
        start = datetime.fromtimestamp(sub["current_period_end"], tz=timezone.utc)
        m = start.month - 1 + (n - 1)
        y, m = start.year + m // 12, m % 12 + 1
        day = min(start.day, calendar.monthrange(y, m)[1])
        return int(start.replace(year=y, month=m, day=day).timestamp())

    def settle(self, seconds: float = 6) -> None:
        time.sleep(seconds)

    # ------------------------------------------------------------ checkout ---
    def create_checkout(self, customer, amount, currency, description, success_url, cancel_url):
        return self.api.checkout.sessions.create({
            "mode": "payment", "customer": customer, "success_url": success_url, "cancel_url": cancel_url,
            "integration_identifier": CHECKOUT_TAG,
            "line_items": [{"quantity": 1, "price_data": {
                "currency": currency, "unit_amount": amount, "product_data": {"name": description}}}]}).url

    # ------------------------------------------------------------ webhooks ---
    def normalize_event(self, event: dict) -> dict:
        obj, typ = event["data"]["object"], event["type"]
        if typ.startswith("invoice."):
            # Payloads carry only the first page of lines. If this refetch fails, let it raise:
            # Stripe then retries the event and keeps the invoice in draft, so nobody is overcharged.
            obj = self.get_invoice(obj["id"])
        elif typ.startswith("customer.subscription."):
            obj = self._norm_sub(obj)
        return {"type": typ, "object": obj,
                "previous": event["data"].get("previous_attributes") or {}}

    @staticmethod
    def parse_webhook(payload: bytes, sig: str, secret: str) -> dict:
        stripe.Webhook.construct_event(payload, sig, secret)  # raises on a bad signature
        return json.loads(payload)
