"""Register a Stripe Sandbox webhook endpoint for a deployed Glidepath URL.

    python scripts/setup_webhook.py https://your-app.up.railway.app

Uses STRIPE_SECRET_KEY from the environment (or .env) and prints the
STRIPE_WEBHOOK_SECRET (whsec_...) to set in Railway or Render.
"""
from __future__ import annotations

import os
import sys

import stripe

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from glidepath.config import load_env, require  # noqa: E402

EVENTS = [
    "invoice.created",
    "invoice.payment_failed",
    "invoice.paid",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
]


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        sys.exit("Usage: python scripts/setup_webhook.py https://<your-deployed-host>")
    base = sys.argv[1].rstrip("/")
    url = base if base.endswith("/webhooks/stripe") else f"{base}/webhooks/stripe"

    load_env()
    key = require("STRIPE_SECRET_KEY")
    if not key.startswith(("sk_test_", "rk_test_")):
        sys.exit("Refusing non-sandbox key: STRIPE_SECRET_KEY must start with sk_test_ or rk_test_")

    client = stripe.StripeClient(key).v1
    existing = [
        ep for ep in client.webhook_endpoints.list({"limit": 100}).auto_paging_iter()
        if ep.url == url
    ]
    if existing:
        print(f"Webhook endpoint already exists for {url} (id: {existing[0].id}).")
        print("Stripe only shows the signing secret at creation time.")
        print("Copy it from Developers -> Webhooks in your Stripe Sandbox Dashboard,")
        print("or delete the existing endpoint and re-run this script.")
        return

    ep = client.webhook_endpoints.create({"url": url, "enabled_events": EVENTS})
    print(f"Created Stripe Sandbox webhook endpoint: {ep.id}")
    print(f"URL: {ep.url}")
    print(f"Events: {', '.join(EVENTS)}")
    print()
    print("Add this environment variable in Railway / Render:")
    print(f"STRIPE_WEBHOOK_SECRET={ep.secret}")


if __name__ == "__main__":
    main()
