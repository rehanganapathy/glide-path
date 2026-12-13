"""The customer list: plan figures, bulk migration, and skipping to billing days."""
import pytest

from glidepath import engine as E
from glidepath.service import Glidepath, Refused
from glidepath.sim import SimStripe
from glidepath.store import Store


@pytest.fixture
def gp():
    g = Glidepath(SimStripe(), Store())
    g.seed_demo()
    return g


def pts(gp, *statuses):
    return [p for p in gp.preview()["points"] if p["status"] in statuses]


def ids(points):
    return [p["customer"] for p in points]


def test_forecast_starts_with_seats_then_applies_credit():
    r = E.Rates("usd", 3000, 1000, 50)
    phase = E.phase_in(30000, 48000, 38000, 15)
    f = E.forecast(r, 10, 760, 0, 15, phase)
    assert [b["due"] for b in f] == [10000, 34500, 39675, 45626]
    assert all(b["cut"] == 0 and b["due"] <= b["ceiling"] for b in f)


def test_plan_matches_what_customers_then_pay(gp):
    chosen = ids(pts(gp, "ready", "phase_in"))
    plan = gp.plan(chosen, canary=False)
    assert plan["customers"] == len(chosen) and plan["worst"]["pct"] <= 15
    gp.migrate(chosen, canary=False)
    gp.run_billing_day()
    recs = [gp._record_for_sub(gp.store["customers"][c]["sub_id"]) for c in chosen]
    assert all(r["state"] == "switched" for r in recs)
    for m in plan["money"]:
        assert m["first_run"] == sum(r["bills"][0]["due"] for r in recs if r["currency"] == m["currency"])
    gp.run_billing_day()
    for r in recs:  # real monthly usage differs from the average, but never breaks the limit
        assert r["bills"][1]["due"] <= E.ceiling(r["baseline"], 15, 1)
        assert r["bills"][1]["tickets"] > 0


def test_customers_left_alone_keep_their_bill(gp):
    one = pts(gp, "ready")[0]
    gp.migrate([one["customer"]])
    gp.run_billing_day()
    for s in gp.store["customers"].values():
        last = gp.gw.list_invoices(s["sub_id"])[-1]
        if s["id"] != one["customer"]:
            assert last["total"] == E.old_bill(E.Rates("", 3000 if s["currency"] == "usd" else 2800, 0, 0),
                                               s["seats"], s["pct_off"])


def test_bulk_goes_canary_first_and_released_customers_can_go_again(gp):
    chosen = ids(pts(gp, "ready", "phase_in"))
    assert gp.migrate(chosen)["status"] == "running"
    pv = gp.run_billing_day()  # one canary card declines
    assert pv["rollout"] == "paused" and len(pts(gp, "failed")) == 1
    again = [p for p in pts(gp, "ready", "phase_in") if p["released"]]
    assert len(again) == len(chosen) - 3
    assert not gp.gw.grants  # phase-in credits went with the switches they were for
    gp.migrate(ids(again))
    for _ in range(3):
        pv = gp.run_billing_day()
    assert pv["rollout"] == "canary_passed"
    assert len(pts(gp, "switched")) == len(chosen) - 1


def test_cancel_and_refusals(gp):
    c = pts(gp, "phase_in")[0]["customer"]
    gp.migrate([c])
    assert pts(gp, "scheduled") and gp.gw.grants
    gp.cancel_switch(c)
    assert not pts(gp, "scheduled") and not gp.gw.grants
    with pytest.raises(Refused):
        gp.migrate(ids(pts(gp, "no_usage", "excluded")))
    with pytest.raises(Refused):
        gp.schedule_customer(pts(gp, "no_usage")[0]["customer"])


def test_billing_day_waits_for_a_clock_that_ran_ahead(gp):
    gp.start_rollout()
    gp.canary_advance()  # the Canary screen moves only its own clock
    assert gp.preview()["today"] == "01 Dec 2026"
    gp.run_billing_day()
    assert len(set(gp.store["clock_times"].values())) == 1


def test_feature_counts_are_calls_that_happened(gp):
    calls = gp.store["stripe_calls"]
    assert calls["Customers and payment methods"] == 52  # 50 teams, Glidepath's own customer, one card swap
    assert "Subscription Schedules" not in calls
    gp.migrate(ids(pts(gp, "ready"))[:2])
    assert calls["Subscription Schedules"] == 2
