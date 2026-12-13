"""The live adapter and webhook path, offline: canned Stripe responses, no network."""
import hashlib
import hmac
import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl

import pytest
import stripe

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_live  # noqa: E402
from glidepath import app as A  # noqa: E402
from glidepath.live import LiveStripe  # noqa: E402
from glidepath.service import AI_EVENT, GP_EVENT, Glidepath, Refused  # noqa: E402
from glidepath.sim import SimStripe  # noqa: E402
from glidepath.store import Store  # noqa: E402


# ------------------------------------------------------------ SDK shapes ---
class FakeStripe(stripe.HTTPClient):
    """Answers by (method, path) and records the form fields it was sent."""
    name = "fake"

    def __init__(self, routes):
        super().__init__()
        self.routes, self.sent = routes, []

    def request(self, method, url, headers, post_data=None):
        path = url.split("api.stripe.com")[1].split("?")[0]
        self.sent.append((method, path, dict(parse_qsl(post_data or "", keep_blank_values=True)), headers))
        body = self.routes[(method, path)]
        if isinstance(body, Exception):
            raise body
        return json.dumps(body), 200, {}

    def close(self):
        pass


SCHED = {"id": "sub_sched_1", "object": "subscription_schedule", "status": "active", "phases": [
    {"start_date": 100, "end_date": 200, "items": [{"price": "price_old", "quantity": 10}]}]}
S = "/v1/subscription_schedules"


def live(routes):
    http = FakeStripe(routes)
    gw = LiveStripe("rk_test_123", http_client=http)
    gw.metered_prices = {"price_usage"}
    return gw, http


def test_schedule_switch_restates_current_phase_and_keeps_coupon():
    gw, http = live({("post", S): SCHED, ("post", S + "/sub_sched_1"): SCHED})
    new = [{"price": "price_new", "quantity": 10}, {"price": "price_usage"}]
    assert gw.schedule_switch("sub_1", new, 200, ["co_20"]) == "sub_sched_1"
    f = http.sent[1][2]
    assert f["phases[0][start_date]"] == "100" and f["phases[0][end_date]"] == "200"
    assert f["phases[0][items][0][price]"] == "price_old" and f["phases[0][items][0][quantity]"] == "10"
    assert f["phases[1][items][0][quantity]"] == "10"
    assert "phases[1][items][1][quantity]" not in f  # metered prices take no quantity
    assert f["phases[0][discounts][0][coupon]"] == f["phases[1][discounts][0][coupon]"] == "co_20"


def test_failed_schedule_update_releases_the_schedule():
    gw, http = live({("post", S): SCHED, ("post", S + "/sub_sched_1"): ValueError("boom"),
                     ("post", S + "/sub_sched_1/release"): SCHED})
    with pytest.raises(Exception):
        gw.schedule_switch("sub_1", [{"price": "price_new", "quantity": 1}], 200, [])
    assert http.sent[-1][1].endswith("/release")


def test_subscription_and_invoice_shapes():
    sub = {"id": "sub_1", "object": "subscription", "customer": "cus_1", "status": "active",
           "schedule": None, "cancel_at_period_end": False,
           "discounts": [{"id": "di_1", "object": "discount", "source": {"type": "coupon", "coupon": "co_20"}}],
           "items": {"object": "list", "data": [
               {"id": "si_1", "object": "subscription_item", "price": {"id": "price_old", "object": "price"},
                "quantity": 10, "current_period_start": 100, "current_period_end": 200}]}}
    inv = {"id": "in_1", "object": "invoice", "customer": "cus_1", "status": "paid", "total": 34500,
           "amount_due": 34500, "currency": "usd", "billing_reason": "subscription_cycle", "created": 5,
           "parent": {"subscription_details": {"subscription": "sub_1"}},
           "total_pretax_credit_amounts": [{"amount": 13500, "type": "credit_balance_transaction"},
                                           {"amount": 2000, "type": "discount"}]}
    lines = {"object": "list", "has_more": False, "url": "/v1/invoices/in_1/lines", "data": [
        {"id": "il_1", "object": "line_item", "amount": 10000, "quantity": 10, "description": "seats",
         "discount_amounts": [{"amount": 2000, "discount": "di_1"}],
         "pricing": {"type": "price_details", "price_details": {"price": "price_new"}}}]}
    gw, _ = live({("get", "/v1/subscriptions/sub_1"): sub, ("get", "/v1/invoices/in_1"): inv,
                  ("get", "/v1/invoices/in_1/lines"): lines})
    s = gw.get_subscription("sub_1")
    assert s["coupons"] == ["co_20"] and s["current_period_end"] == 200 and s["items"][0]["quantity"] == 10
    i = gw.get_invoice("in_1")
    assert i["credits_applied"] == 13500  # the coupon in the same list isn't a credit
    assert i["total"] == 48000  # before credits; Stripe's own total is after them
    assert i["subscription"] == "sub_1" and i["lines"][0]["price"] == "price_new" and i["lines"][0]["discount"] == 2000


def test_invoice_item_sends_idempotency_key():
    gw, http = live({("post", "/v1/invoiceitems"): {"id": "ii_1", "object": "invoiceitem"}})
    gw.add_invoice_item("in_1", "cus_1", -22000, "usd", "cut", "key-1")
    _, _, fields, headers = http.sent[0]
    assert fields["amount"] == "-22000" and fields["invoice"] == "in_1"
    assert headers["Idempotency-Key"] == "key-1"


@pytest.mark.parametrize("key", ["", "sk_live_abc", "rk_live_abc", "rk_test_..."])
def test_refuses_anything_but_a_sandbox_key(key):
    with pytest.raises(ValueError):
        LiveStripe(key)


def test_check_script_passes_against_the_simulator():
    assert check_live.main(SimStripe())


# ------------------------------------------------------ guardrail safety ---
def northwind(gw=None):
    g = Glidepath(gw or SimStripe(), Store())
    g.seed_demo()
    snap = next(s for s in g.store["customers"].values() if s["role"] == "guardrail")
    g.schedule_customer(snap["id"], accept_phase_in=True)
    return g


@pytest.mark.parametrize("fails", ["before", "after"])
def test_cap_holds_when_the_edit_errors_and_stripe_retries(fails):
    g = northwind()
    g.guardrail_advance()
    g.spike_usage(tickets=1200)
    real, calls = g.gw.add_invoice_item, []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            if fails == "after":  # the item was created but the response got lost
                real(*a, **k)
            raise ConnectionError("blip")
        return real(*a, **k)

    def deliver(ev):  # Stripe resends an event until it gets a 2xx, with fresh invoice data
        for _ in range(3):
            try:
                if ev["type"].startswith("invoice."):
                    ev = {**ev, "data": {**ev["data"], "object": g.gw.get_invoice(ev["data"]["object"]["id"])}}
                return g.handle_event(ev)
            except ConnectionError:
                continue

    g.gw.add_invoice_item, g.gw.on_event = flaky, deliver
    out = g.guardrail_advance()
    inv = out["invoices"][-1]
    assert inv["amount_due"] == 34500 and inv["guardrail"]["cut"] == 22000
    assert inv["guardrail"]["cycle"] == 1 and len(out["record"]["usage_invoices"]) == 1


def test_clock_is_held_while_webhooks_are_missing(monkeypatch):
    g = northwind()
    g.gw.on_event = None  # `stripe listen` isn't running
    now = [0.0]
    monkeypatch.setattr("glidepath.service.time.time", lambda: now[0])
    g.gw.settle = lambda s=0: now.__setitem__(0, now[0] + s)
    with pytest.raises(Refused, match="stripe listen"):
        g.guardrail_advance()
    draft = g.guardrail_snapshot()["invoices"][-1]
    assert draft["status"] == "draft"
    # webhooks come back: the same button finishes the same renewal
    g.gw.on_event = g.handle_event
    g.handle_event({"type": "invoice.created", "data": {"object": g.gw.get_invoice(draft["id"])}})
    after = g.guardrail_advance()["invoices"]
    assert after[-1]["id"] == draft["id"] and after[-1]["status"] == "paid"


def test_own_meter_bills_real_migrations_only():
    g = northwind()
    g.run_crash_test("glidepath")
    metered = lambda: sum(v for e, _, v, _ in g.gw.usage if e == GP_EVENT)  # noqa: E731
    assert metered() == 0
    g.guardrail_advance()
    assert metered() == 1
    assert g.gw.get_subscription(g.store["glidepath_sub"])["items"][0]["price"] == g.cat["gp_subscriber"]


# --------------------------------------------------------- over real HTTP ---
def test_webhook_gets_through_while_a_button_waits(monkeypatch):
    """Signed webhooks over HTTP must edit the draft while the demo button is still running."""
    import urllib.request
    import uvicorn

    class HttpSim(SimStripe):
        parse_webhook = staticmethod(LiveStripe.parse_webhook)

        def settle(self, seconds=0):
            time.sleep(0.05)

    g = northwind(HttpSim())
    g.gw.mode = "live"
    monkeypatch.setattr(A, "_gp", g)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    server = uvicorn.Server(uvicorn.Config(A.app, port=8124, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)

    def post(path, body=b"{}", headers=None):
        req = urllib.request.Request("http://127.0.0.1:8124" + path, data=body,
                                     headers={"content-type": "application/json", **(headers or {})})
        return json.loads(urllib.request.urlopen(req, timeout=20).read())

    def send(ev):
        body, t = json.dumps({**ev, "object": "event"}).encode(), int(time.time())
        sig = hmac.new(b"whsec_test", f"{t}.".encode() + body, hashlib.sha256).hexdigest()
        threading.Thread(target=post, args=("/webhooks/stripe", body, {"stripe-signature": f"t={t},v1={sig}"}),
                         daemon=True).start()

    g.gw.on_event = send
    try:
        post("/api/guardrail/advance")
        g.gw.report_usage(AI_EVENT, g.guardrail_snapshot()["customer"], 1200,
                          g.guardrail_snapshot()["clock_time"] - 60)
        inv = post("/api/guardrail/advance")["invoices"][-1]
        assert inv["amount_due"] == 34500
        with pytest.raises(urllib.error.HTTPError) as bad:
            post("/webhooks/stripe", b'{"object":"event"}', {"stripe-signature": "t=1,v1=00"})
        assert bad.value.code == 400
    finally:
        server.should_exit = True
