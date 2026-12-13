"""Create the demo world in your Stripe sandbox and record the ids in state.json.

    # put STRIPE_SECRET_KEY in .env first (see .env.example)
    python scripts/seed_live.py            # about a minute, ~270 API calls

Creates: 2 meters, 7 prices, 1 coupon, 18 test clocks, 50 customers each with a
$30/seat subscription (46 ordinary, 1 guardrail demo, 3 canary;
the third canary customer gets the 4000 0000 0000 0341 card that declines on
charge), and Glidepath's own customer for the Checkout beat.
Re-running with an existing state.json refuses; delete it to start over.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from glidepath.config import load_env, require  # noqa: E402
from glidepath.live import LiveStripe  # noqa: E402
from glidepath.service import Glidepath  # noqa: E402
from glidepath.store import Store  # noqa: E402


def main():
    load_env()
    path = os.environ.get("GLIDEPATH_STATE", "state.json")
    if os.path.exists(path):
        sys.exit(f"{path} exists. Delete it (and optionally clean the sandbox) to reseed.")
    t = time.time()
    # Seed into a side file, so a run that dies halfway never looks finished.
    partial = path + ".partial"
    if os.path.exists(partial):
        os.remove(partial)
    gp = Glidepath(LiveStripe(require("STRIPE_SECRET_KEY")), Store(partial))
    gp.seed_demo()
    os.replace(partial, path)
    print(f"Seeded {len(gp.store['customers'])} customers in {time.time() - t:.0f}s -> {path}")
    print("Next: stripe listen --forward-to localhost:8000/webhooks/stripe")
    print("      put the whsec_... it prints in .env as STRIPE_WEBHOOK_SECRET")
    print("      GLIDEPATH_MODE=live uvicorn glidepath.app:app --port 8000")


if __name__ == "__main__":
    main()
