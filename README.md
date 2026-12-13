# Glidepath

Change your pricing without breaking a single customer's bill.

Glidepath moves existing Stripe Billing subscribers from seat pricing to seats plus metered AI usage. It previews every customer's new bill, crash-tests the change on test clocks, enforces "no bill rises more than 15% per cycle" on the real draft invoice, and rolls out behind a canary that pauses itself.

## Run it in 30 seconds (simulator, no Stripe account)

```bash
pip install -r requirements.txt
uvicorn glidepath.app:app --port 8000
# open http://localhost:8000
```

Simulator mode models the parts of Stripe Billing the demo uses, including the sharp edges: quantity resets to 1 when a price changes without it, a schedule phase without discounts drops the coupon, seats bill in advance and usage in arrears, drafts wait an hour after `invoice.created`, and credit grants touch only metered lines at finalization. Use it to rehearse. **Reset demo** in the header starts over.

## Run it against your Stripe sandbox

You need a Stripe sandbox and the [Stripe CLI](https://docs.stripe.com/cli/install).

1. `cp .env.example .env` and set `STRIPE_SECRET_KEY` to a sandbox key. Prefer a restricted key (`rk_test_...`); `sk_test_...` also works and live keys are refused.
2. `python scripts/check_live.py` runs one customer through the guardrail path on a test clock and prints PASS or FAIL for each Stripe behaviour the demo relies on. Fix any FAIL before going on.
3. `python scripts/seed_live.py` takes about a minute and writes `state.json`.
4. `stripe listen --forward-to localhost:8000/webhooks/stripe`, left running. Put the `whsec_...` it prints in `.env` as `STRIPE_WEBHOOK_SECRET`.
5. `GLIDEPATH_MODE=live uvicorn glidepath.app:app --port 8000`

The app reads `.env` itself; variables set in the shell win. With `GLIDEPATH_MODE=live` in `.env`, use `GLIDEPATH_MODE=sim` on the command line to rehearse.

**Stripe accounts in India** need a customer name and address on foreign-currency charges, and cards get a 3D Secure prompt unless the charge is marked off-session. The adapter does both, so seeding works there too.

**If webhooks stop arriving**, the app will not advance the clock past a draft it hasn't checked. The step stops with a message, nobody is charged, and the same button picks up where it left off once `stripe listen` is back.

The seed creates 2 meters, 7 prices, a 20% coupon, 18 test clocks and 50 customers on $30/seat: 46 ordinary, three to a clock, Northwind Helpdesk (guardrail demo) on its own clock, and 3 canary customers on another. All clocks start at the same moment, so they share billing days. The third canary customer's card is swapped to `pm_card_chargeCustomerFail` (4000 0000 0000 0341) after subscribing, so it declines on the switch invoice. Seat customers have no usage in Stripe yet, so the seed stores 6 months of usage in customer metadata, standing in for "import from your product logs".

To reseed, delete `state.json` and run the seed again (old sandbox objects stay; clean them in the Dashboard if you like).

## The customer list

You play **Supportly**, a support desk with 50 paying teams. The first screen lists all of them with seats, six months of AI tickets, today's bill, the new bill and the change.

1. **Migrate** (or **Phase in**) one team from its row, or tick several. The panel works out the whole move: revenue before and after, the seats-only dip in the first month, credits given, the biggest rise anyone sees, and Glidepath's fee.
2. **Send 3 first** is on by default. The rest wait until those three have paid their first usage bill.
3. **Skip to billing day** brings in a month of each migrated team's own usage, then sends the invoices. Rows update as Stripe confirms each one.

In the demo data one of the first three has a card that declines, so the rollout pauses and everyone waiting is released. Select them again and migrate: the second run goes through.

**Built on Stripe** lists the 12 Stripe features in use, with a count of the calls made.

## The 3-minute demo

| Beat | Click | What judges see |
|---|---|---|
| 1. Customers | Filter "Needs a phase-in" and click Northwind | Old bill vs projected, Stripe's invoice preview matching the engine, the refusal, and a 3-cycle phase-in with credit grants |
| 2. Guardrail | The four steps in order | `invoice.created` webhook: draft $700, credits −$135, negative invoice item −$220, customer pays $345 = exactly +15% |
| 3. Crash test | Naive script, then Glidepath | Naive: 10-seat customer billed for 1 seat. Glidepath: 9 invoices across 3 customers (coupon, EUR, heavy AI user) all match |
| 4. Canary | Start rollout, then Advance canary clock | Cohort of 3 switches, `invoice.payment_failed` fires, rollout pauses and releases 34 schedules |
| 5. The charge | Pay the platform fee | Checkout for $299; migrated subscribers counted on Glidepath's own meter |

The right-hand feed shows every webhook and action as it happens. "Cancel two canary subs" is the alternative trip: cancellations in the notice window.

**Pre-record beats 2 and 4 in live mode.** Test clock advances are asynchronous and each advance here waits for the clock plus a few seconds for webhooks, so a step usually takes 10 to 30 seconds. A month that includes metered usage has taken over 2 minutes.

## How it maps to the pitch

* `glidepath/engine.py`: pure pricing logic. Projection and buckets, per-cycle ceiling (`baseline × 1.15^k`), phase-in plan, guardrail sizing that counts metered credits before cutting, canary verdict, customer notice with the seats-to-usage timing line.
* `glidepath/service.py`: preview, scheduling (Subscription Schedule at the next renewal, quantity passed, coupon carried into the new phase, never cancel and recreate), per-cycle credit grants, rollout with a 5% cohort and the rest scheduled one full cycle later, the webhook handlers, crash test, checkout.
* `glidepath/live.py`: the stripe-python adapter (API 2026-11-18). `glidepath/sim.py`: the simulator. Both implement `glidepath/gateway.py`.
* `glidepath/app.py`: FastAPI API, `/webhooks/stripe` (signature verified, responds only after editing the draft), static UI in `static/`.

Settings: `GLIDEPATH_CAP_PCT` (default 15), `GLIDEPATH_NOTICE_DAYS` (default 0 for the demo; set 60 for the real promise).

## Tests

```bash
python -m pytest -q
```

Engine unit tests, an end-to-end run of all five beats in the simulator, and offline tests of the live adapter: canned Stripe responses through the real SDK, guardrail retries after a failed edit, missing webhooks, and signed webhooks over HTTP while a demo step is running. None of them contact Stripe.

## Known gaps

* The live adapter passes its offline tests but has **not yet run against a real sandbox**. `scripts/check_live.py` covers the open questions, chiefly whether meter events and credit grants follow a test clock's time, which Stripe's docs don't say.
* The ceiling compounds from the original bill (`baseline × 1.15^k`), so after several quiet cycles one spike can raise a bill by much more than 15% over the previous one.
* Annual plans are left out of the crash test: a test clock advances at most two billing periods of the shortest subscription, so monthly and annual can't share a clock cheaply.
* Shadow metering and Stripe App packaging are pitch items, not built.
* The simulator uses 30-day months and no tax.
