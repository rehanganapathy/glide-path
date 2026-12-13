"""Which Stripe features Glidepath uses, what for, and how often in this run.

``count`` wraps the gateway's methods, so the numbers are calls that happened, not claims.
"""
from __future__ import annotations

import functools
import threading

# name, what it does here, gateway methods that use it
FEATURES = [
    ("Subscription Schedules", "Switch each customer's price at their renewal, never mid-month",
     ("schedule_switch", "release_schedule")),
    ("Billing Meters", "Count AI-resolved tickets, and the subscribers Glidepath bills for",
     ("create_meter", "report_usage")),
    ("Credit Grants", "Phase in customers whose bill would jump past the limit",
     ("create_credit_grant", "void_credit_grant", "metered_credit_balance")),
    ("Draft invoices and invoice items", "Cut a bill down to the limit before Stripe charges it",
     ("add_invoice_item", "get_invoice", "list_invoices")),
    ("Webhooks", "Trigger the limit check, spot failed payments and cancellations, pause a rollout",
     ("normalize_event",)),
    ("Test Clocks", "Run future invoices before any customer sees one", ("create_clock", "advance_clock")),
    ("Invoice Previews", "Check our arithmetic against Stripe's own", ("preview_switch",)),
    ("Checkout", "Take Glidepath's platform fee", ("create_checkout",)),
    ("Subscriptions", "Hold each customer's plan, seats and renewal date",
     ("create_subscription", "get_subscription", "set_cancel_at_period_end")),
    ("Products and Prices", "The old seat price, the new seat price and the per-ticket price", ("create_price",)),
    ("Coupons", "Carry every existing discount into the new plan", ("create_coupon",)),
    ("Customers and payment methods", "The 50 teams on the list, each with a card on file",
     ("create_customer", "make_card_decline")),
]


_lock = threading.Lock()


def count(gw, tally: dict) -> None:
    for name, _, methods in FEATURES:
        for m in methods:
            setattr(gw, m, _counted(getattr(gw, m), tally, name))


def _counted(fn, tally, name):
    @functools.wraps(fn)
    def call(*a, **k):
        out = fn(*a, **k)
        with _lock:
            tally[name] = tally.get(name, 0) + 1  # only calls that worked
        return out
    return call


def report(tally: dict) -> list[dict]:
    return [{"name": n, "use": use, "count": tally.get(n, 0)} for n, use, _ in FEATURES]
