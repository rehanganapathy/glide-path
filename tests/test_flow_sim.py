"""End-to-end demo flow against the simulator: every beat of the 3-minute arc."""
import pytest

from glidepath.service import Glidepath, Refused
from glidepath.sim import SimStripe
from glidepath.store import Store


@pytest.fixture
def gp():
    g = Glidepath(SimStripe(), Store())
    g.seed_demo()
    return g


def guardrail_customer(gp):
    return next(s for s in gp.store["customers"].values() if s["role"] == "guardrail")


def test_seed_and_map(gp):
    pv = gp.preview()
    assert len(pv["points"]) == 50
    assert pv["counts"]["breaks_guardrail"] >= 2
    assert pv["counts"]["pays_less"] > pv["counts"]["breaks_guardrail"]
    assert any(p["no_usage_data"] for p in pv["points"])
    assert sum(1 for p in pv["points"] if p["excluded"]) == 3


def test_guardrail_beat(gp):
    snap = guardrail_customer(gp)
    detail = gp.customer_detail(snap["id"])
    assert not detail["can_schedule_as_is"]
    assert detail["phase_in"]["cycles"] == 3
    assert detail["stripe_seat_preview"] == detail["engine_seat_part"] == 10000
    with pytest.raises(Refused):
        gp.schedule_customer(snap["id"])
    rec = gp.schedule_customer(snap["id"], accept_phase_in=True)
    assert len(rec["grants"]) == 3

    s1 = gp.guardrail_advance()  # switch renewal: seats in advance, no usage yet
    sw = s1["invoices"][-1]
    assert sw["amount_due"] == 10000 and s1["record"]["state"] == "switched"

    gp.spike_usage(tickets=1200)
    s2 = gp.guardrail_advance()  # usage invoice: 100 + 600 = 700 dollars before guardrail
    inv = s2["invoices"][-1]
    g = inv["guardrail"]
    assert g["draft_total"] == 70000
    assert g["credits_applied"] == 13500       # cycle-1 phase-in grant
    assert g["cut"] == 70000 - 13500 - 34500
    assert inv["amount_due"] == 34500           # exactly +15% on the old $300
    assert inv["credits_applied"] == 13500


def test_crash_test_naive_fails_glidepath_passes(gp):
    naive = gp.run_crash_test("naive")
    assert not naive["pass"]
    assert naive["customers"][0]["rows"][0]["seats_billed"] == 1
    good = gp.run_crash_test("glidepath")
    assert good["pass"], good
    heavy = next(c for c in good["customers"] if c["name"] == "Heavy AI Inc")
    assert heavy["rows"][1]["guardrail"] > 0 and heavy["rows"][2]["guardrail"] > 0
    coupon = next(c for c in good["customers"] if c["name"] == "Coupon Co")
    assert coupon["rows"][0]["expected"] == "$80.00"  # the 20% coupon survived the schedule


def test_canary_pauses_on_payment_failure(gp):
    st = gp.start_rollout()
    assert len(st["cohort"]) == 3
    assert {c["name"] for c in st["cohort_detail"]} == {"Canary Support Co", "Canary Desk Ltd",
                                                        "Canary Cards Inc"}
    assert len(st["rest"]) > 30
    st = gp.canary_advance()
    assert st["status"] == "paused"
    assert "failed payments" in st["reason"]
    assert st["released"] == len(st["rest"])
    rest_states = {gp.store["records"][s]["state"] for s in st["rest"]}
    assert rest_states == {"released"}
    assert all(gp.gw.schedules[gp.store["records"][s]["schedule_id"]]["status"] == "released"
               for s in st["rest"])


def test_canary_pauses_on_cancellations(gp):
    gp.start_rollout()
    st = gp.canary_cancel_two()
    assert st["status"] == "paused" and "cancellations" in st["reason"]


def test_checkout_counts_switched(gp):
    snap = guardrail_customer(gp)
    gp.schedule_customer(snap["id"], accept_phase_in=True)
    gp.guardrail_advance()
    out = gp.checkout("http://localhost:8000")
    assert out["migrated_subscribers"] == 1 and out["url"].startswith("/sim/checkout/")
