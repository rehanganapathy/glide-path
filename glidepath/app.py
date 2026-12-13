"""HTTP API + demo UI.

Run:  uvicorn glidepath.app:app --reload
Mode: GLIDEPATH_MODE=sim (default, no network) or live (Stripe sandbox).
"""
from __future__ import annotations

import os
import threading
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import engine as E
from . import features
from .config import load_env, require
from .service import Glidepath, Refused
from .store import Store

STATIC = Path(__file__).resolve().parent.parent / "static"
load_env()
MODE = os.environ.get("GLIDEPATH_MODE", "sim")
NOTICE_DAYS = int(os.environ.get("GLIDEPATH_NOTICE_DAYS", "0"))
CAP_PCT = float(os.environ.get("GLIDEPATH_CAP_PCT", "15"))

_lock = threading.RLock()
_gp: Glidepath | None = None


def build() -> Glidepath:
    if MODE == "live":
        from .live import LiveStripe
        key, _ = require("STRIPE_SECRET_KEY"), require("STRIPE_WEBHOOK_SECRET")
        store = Store(os.environ.get("GLIDEPATH_STATE", "state.json"))
        gp = Glidepath(LiveStripe(key), store,
                       cap_pct=CAP_PCT, notice_days=NOTICE_DAYS)
        if not store["catalog"]:
            raise SystemExit("No catalog in state.json. Run: python scripts/seed_live.py")
        return gp
    from .sim import SimStripe
    gp = Glidepath(SimStripe(), Store(), cap_pct=CAP_PCT, notice_days=NOTICE_DAYS)
    gp.seed_demo()
    return gp


def gp() -> Glidepath:
    """The app's one Glidepath. Takes the lock only to build it: a demo button holds that lock
    for as long as it waits on Stripe, and webhooks must get through meanwhile."""
    global _gp
    if _gp is None:
        with _lock:
            if _gp is None:
                _gp = build()
    return _gp


@asynccontextmanager
async def lifespan(_: FastAPI):
    if MODE == "live":
        await run_in_threadpool(gp)  # fail at startup, not on the first webhook
    yield


app = FastAPI(title="Glidepath", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.exception_handler(Refused)
async def refused(_: Request, exc: Refused):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(Exception)
async def crashed(_: Request, exc: Exception):
    traceback.print_exc()
    return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)


def run(fn, *a, **kw):
    """Demo actions mutate shared state; run them one at a time."""
    with _lock:
        return fn(*a, **kw)


def known(body: dict) -> list[str]:
    ids, have = body.get("customers") or [], gp().store["customers"]
    if not isinstance(ids, list) or any(i not in have for i in ids):
        raise HTTPException(404, "unknown customer")
    return list(dict.fromkeys(ids))


@app.get("/healthz")
def healthz():
    return {"ok": True, "mode": MODE}


def start_day(body: dict) -> int:
    n = body.get("start", 1)
    if not isinstance(n, int) or not 1 <= n <= 4:
        raise HTTPException(400, "start must be one of the next 4 billing days")
    return n


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/state")
def state():
    g = gp()
    return {"mode": g.gw.mode, "cap_pct": g.cap_pct, "notice_days": g.notice_days,
            "rollout": g.rollout_status(), "customers": len(g.store["customers"]),
            "canary": g.canary.__dict__}


@app.get("/api/setup")
def setup():
    return gp().setup()


@app.get("/api/preview")
def preview():
    return gp().preview()


@app.get("/api/customers/{cid}")
def customer(cid: str):
    g = gp()
    if cid not in g.store["customers"]:
        raise HTTPException(404, "unknown customer")
    d = g.customer_detail(cid)
    cur = d["customer"]["currency"]
    if "stripe_seat_preview" in d:
        d["stripe_seat_preview_label"] = E.money(d["stripe_seat_preview"], cur)
    if d.get("phase_in"):
        d["phase_in"]["credit_labels"] = [E.money(c, cur) for c in d["phase_in"]["per_cycle_credit"]]
        d["phase_in"]["total_label"] = E.money(d["phase_in"]["total_credit"], cur)
    return d


@app.post("/api/customers/{cid}/schedule")
def schedule(cid: str, body: dict | None = Body(None)):
    body = body or {}
    return run(gp().schedule_customer, cid, accept_phase_in=bool(body.get("accept_phase_in")))


@app.post("/api/customers/{cid}/cancel")
def cancel_switch(cid: str):
    run(gp().cancel_switch, cid)
    return {"ok": True}


@app.post("/api/plan")
def plan(body: dict = Body(...)):
    return gp().plan(known(body), canary=bool(body.get("canary", True)), start=start_day(body))


@app.post("/api/migrate")
def migrate(body: dict = Body(...)):
    return run(gp().migrate, known(body), canary=bool(body.get("canary", True)), start=start_day(body))


@app.get("/api/schedule")
def schedule_view():
    return gp().schedule()


@app.post("/api/billing-day")
def billing_day():
    return run(gp().run_billing_day)


@app.get("/api/stripe")
def stripe_features():
    return features.report(gp().store["stripe_calls"])


@app.get("/api/guardrail")
def guardrail():
    return gp().guardrail_snapshot()


@app.post("/api/guardrail/advance")
def guardrail_advance():
    return run(gp().guardrail_advance)


@app.post("/api/guardrail/spike")
def guardrail_spike(body: dict | None = Body(None)):
    body = body or {}
    return run(gp().spike_usage, tickets=int(body.get("tickets", 1200)))


@app.post("/api/crash-test/{mode}")
def crash_test(mode: str):
    if mode not in ("naive", "glidepath"):
        raise HTTPException(404)
    return run(gp().run_crash_test, mode)


@app.get("/api/rollout")
def rollout():
    return gp().rollout_status()


@app.post("/api/rollout/start")
def rollout_start():
    return run(gp().start_rollout)


@app.post("/api/rollout/advance")
def rollout_advance():
    return run(gp().canary_advance)


@app.post("/api/rollout/cancel-two")
def rollout_cancel_two():
    return run(gp().canary_cancel_two)


@app.post("/api/checkout")
def checkout(request: Request):
    base = str(request.base_url).rstrip("/")
    return run(gp().checkout, base)


@app.get("/api/log")
def log(after: int = 0):
    return [e for e in gp().store["log"] if e["seq"] > after]


@app.post("/api/reset")
def reset():
    global _gp
    if MODE != "sim":
        raise HTTPException(400, "Reset only exists in sim mode; re-run scripts/seed_live.py for live")
    with _lock:
        _gp = build()
    return {"ok": True}


# ------------------------------------------------------------------ webhooks ---
@app.post("/webhooks/stripe")
async def stripe_webhook(request: Request):
    g = await run_in_threadpool(gp)
    if g.gw.mode != "live":
        raise HTTPException(400, "webhooks are delivered in-process in sim mode")
    payload = await request.body()
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    try:
        event = g.gw.parse_webhook(payload, request.headers.get("stripe-signature", ""), secret)
    except Exception as e:
        raise HTTPException(400, f"bad signature: {e}")
    # Respond only after the guardrail has edited the draft, so Stripe's finalization
    # waits on us (and holds for up to 72h if we fail).
    await run_in_threadpool(g.handle_event, event)
    return {"received": True}


# ---------------------------------------------------------- sim checkout page ---
@app.get("/sim/checkout/{sid}", response_class=HTMLResponse)
def sim_checkout(sid: str):
    g = gp()
    cs = getattr(g.gw, "checkouts", {}).get(sid)
    if not cs:
        raise HTTPException(404)
    return f"""<!doctype html><html><head><title>Checkout (simulated)</title>
<link rel="stylesheet" href="/static/style.css"></head><body class="checkout">
<div class="card checkout-card"><div class="eyebrow">Simulated Stripe Checkout</div>
<h2>{cs['description']}</h2><div class="big">{E.money(cs['amount'], cs['currency'])}</div>
<p class="muted">Card 4242 4242 4242 4242 · any future date · any CVC</p>
<form method="post" action="/sim/checkout/{sid}/pay"><button class="btn primary">Pay</button></form>
</div></body></html>"""


@app.post("/sim/checkout/{sid}/pay")
def sim_checkout_pay(sid: str):
    g = gp()
    with _lock:
        cs = g.gw.complete_checkout(sid)
    return RedirectResponse(cs["success_url"], status_code=303)
