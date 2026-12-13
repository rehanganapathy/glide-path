"""Check, in your sandbox, the Stripe behaviours the demo relies on and the docs don't spell out.

    python scripts/check_live.py      # 1 to 5 minutes, needs STRIPE_SECRET_KEY only

Runs one customer through the guardrail path on its own test clock, editing the draft directly
in place of the webhook, then deletes the clock. Leaves a few prices and a meter behind.
Run it before seed_live.py: if a step fails, the demo would fail in the same place.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from glidepath.config import load_env, require  # noqa: E402
from glidepath.live import LiveStripe  # noqa: E402
from glidepath.service import AI_EVENT, DAY  # noqa: E402


def main(gw) -> bool:
    ok = True

    def check(name, passed, detail=""):
        nonlocal ok
        ok &= bool(passed)
        print(("PASS  " if passed else "FAIL  ") + name + (f"  ({detail})" if detail else ""))

    clock = gw.create_clock("Glidepath check")
    try:
        meter = gw.create_meter(AI_EVENT, "AI resolved tickets")
        old = gw.create_price("Check: old seat", 3000, "usd")
        seat = gw.create_price("Check: new seat", 1000, "usd")
        usage = gw.create_price("Check: AI ticket", 50, "usd", metered=True, meter=meter)
        coupon = gw.create_coupon(20, "Check 20% off")
        cus = gw.create_customer("Glidepath check", "check@glidepath.example", "usd", clock=clock)
        sub = gw.create_subscription(cus, [{"price": old, "quantity": 10}], coupon=coupon)
        check("subscription keeps its coupon id", sub["coupons"] == [coupon], sub["coupons"])
        new = [{"price": seat, "quantity": 10}, {"price": usage}]
        total = gw.preview_switch(sub["id"], new)
        check("invoice preview prices the switch", total == 8000, f"{total}, expected 8000")

        r1, r2 = gw.nth_renewal(sub, 1), gw.nth_renewal(sub, 2)
        gw.schedule_switch(sub["id"], new, r1, sub["coupons"])
        gw.create_credit_grant(cus, 1000, "usd", r1 + DAY, r2 + DAY, "Check credit")
        check("future credit grant is not live yet", gw.metered_credit_balance(cus, "usd") == 0)

        gw.advance_clock(clock, r1 + 300)
        inv = gw.list_invoices(sub["id"])[-1]
        check("renewal invoice waits in draft", inv["status"] == "draft", inv["status"])
        check("switch keeps 10 seats and the coupon", inv["total"] == 8000, f"{inv['total']}, expected 8000")
        check("switch invoice reason", inv["billing_reason"] == "subscription_cycle", inv["billing_reason"])
        gw.advance_clock(clock, r1 + 2 * 3600)
        check("draft finalizes and is paid", gw.get_invoice(inv["id"])["status"] == "paid")

        gw.report_usage(AI_EVENT, cus, 100, gw.clock_time(clock) - 60)  # stamped in clock time
        gw.settle(15)
        gw.advance_clock(clock, r2 + 300)
        inv = gw.list_invoices(sub["id"])[-1]
        metered = sum(ln["amount"] for ln in inv["lines"] if ln["price"] == usage)
        check("usage sent in clock time is billed", metered == 5000, f"{metered}, expected 5000")
        balance = gw.metered_credit_balance(cus, "usd")
        check("credit grant goes live in clock time", balance == 1000, f"{balance}, expected 1000")
        check("draft total is read before credits", inv["total"] == 12000, f"{inv['total']}, expected 12000")
        gw.add_invoice_item(inv["id"], cus, -700, "usd", "Check cut", f"check-{inv['id']}")
        cut = gw.get_invoice(inv["id"])["total"]
        check("negative item lowers the draft", cut == inv["total"] - 700, f"{inv['total']} to {cut}")
        gw.advance_clock(clock, r2 + 2 * 3600)
        done = gw.get_invoice(inv["id"])
        check("customer pays the total minus the cut and the credit", done["amount_due"] == inv["total"] - 700 - 1000,
              f"due {done['amount_due']}, credits {done['credits_applied']}")
    except Exception as e:  # report the Stripe error, then still clean up
        check("ran to the end", False, f"{type(e).__name__}: {e}")
    finally:
        gw.delete_clock(clock)
    return ok


if __name__ == "__main__":
    load_env()
    t = time.time()
    passed = main(LiveStripe(require("STRIPE_SECRET_KEY")))
    print(f"{'All good' if passed else 'Some checks failed'} in {time.time() - t:.0f}s")
    sys.exit(0 if passed else 1)
