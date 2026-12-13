"""Pure pricing logic for Glidepath.

Everything here is deterministic and free of Stripe calls, so it can be unit
tested and reused by both the simulator and the live Stripe gateway.
All money is integer minor units (cents).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import mean


@dataclass(frozen=True)
class Rates:
    """Unit prices for one currency."""
    currency: str
    old_seat: int      # old plan: per seat per month, billed in advance
    new_seat: int      # new plan: per seat per month, billed in advance
    usage_unit: int    # new plan: per AI-resolved ticket, billed in arrears


def _round(x: float) -> int:
    return int(math.floor(x + 0.5))


def discounted(amount: int, pct_off: float) -> int:
    return amount - _round(amount * pct_off / 100.0)


def old_bill(r: Rates, seats: int, pct_off: float = 0) -> int:
    return discounted(seats * r.old_seat, pct_off)


@dataclass
class NewBill:
    seat_part: int
    usage_part: int

    @property
    def total(self) -> int:
        return self.seat_part + self.usage_part


def new_bill(r: Rates, seats: int, usage: float, pct_off: float = 0) -> NewBill:
    return NewBill(
        seat_part=discounted(seats * r.new_seat, pct_off),
        usage_part=discounted(_round(usage * r.usage_unit), pct_off),
    )


# ---------------------------------------------------------------- preview ---

BUCKETS = ("pays_less", "about_same", "pays_more", "breaks_guardrail")


@dataclass
class Projection:
    old_total: int
    new_total: int
    seat_part: int
    usage_part: int
    avg_usage: float
    change_pct: float
    bucket: str

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def classify(change_pct: float, cap_pct: float, band_pct: float = 5.0) -> str:
    if change_pct > cap_pct:
        return "breaks_guardrail"
    if change_pct > band_pct:
        return "pays_more"
    if change_pct >= -band_pct:
        return "about_same"
    return "pays_less"


def project(r: Rates, seats: int, usage_history: list[float], cap_pct: float,
            pct_off: float = 0) -> Projection:
    """Price a customer's recent months on the new plan.

    Uses the mean of the last 3 to 6 months of usage. An empty history prices
    usage at zero, and callers should flag it (no data to price).
    """
    hist = usage_history[-6:]
    avg = mean(hist) if hist else 0.0
    old = old_bill(r, seats, pct_off)
    nb = new_bill(r, seats, avg, pct_off)
    change = 0.0 if old == 0 else (nb.total - old) / old * 100.0
    return Projection(old, nb.total, nb.seat_part, nb.usage_part, avg,
                      round(change, 1), classify(change, cap_pct))


# -------------------------------------------------------------- guardrail ---

def ceiling(baseline: int, cap_pct: float, k: int, compound: bool = True) -> int:
    """Highest bill allowed on the k-th usage-bearing invoice after the switch.

    "No bill rises more than cap% per cycle": with compounding the ceiling
    steps up cap% each cycle (a phase-in); without, it is a flat cap forever.
    """
    k = max(1, k)
    factor = (1 + cap_pct / 100.0) ** (k if compound else 1)
    return _round(baseline * factor)


@dataclass
class PhaseIn:
    cycles: int                 # cycles until the full new price fits under the ceiling
    per_cycle_credit: list[int]  # metered credit needed in each cycle
    total_credit: int
    ceilings: list[int]

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def phase_in(baseline: int, projected_total: int, projected_usage_part: int,
             cap_pct: float, max_cycles: int = 6) -> PhaseIn | None:
    """Plan a phase-in funded by a metered credit grant.

    Returns None when the gap can't be closed within max_cycles, or when the
    overage is bigger than the metered part (credit grants only touch metered
    prices, so a seat-only overage can't be phased in with credits).
    """
    credits, ceils = [], []
    for k in range(1, max_cycles + 1):
        c = ceiling(baseline, cap_pct, k)
        ceils.append(c)
        gap = max(0, projected_total - c)
        if gap > projected_usage_part:
            return None
        if gap == 0:
            return PhaseIn(len(credits), credits, sum(credits), ceils)
        credits.append(gap)
    return None


def forecast(r: Rates, seats: int, usage: float, pct_off: float, cap_pct: float,
             phase: PhaseIn | None = None, months: int = 4) -> list[dict]:
    """The first bills after the switch, if usage stays at ``usage``.

    Bill 0 is the switch itself: seats only, because usage is billed a month
    later. Every later bill carries usage, then any phase-in credit, then the cap.
    """
    baseline, nb = old_bill(r, seats, pct_off), new_bill(r, seats, usage, pct_off)
    bills = [{"gross": nb.seat_part, "usage": 0, "credit": 0, "cut": 0, "due": nb.seat_part,
              "ceiling": ceiling(baseline, cap_pct, 1)}]
    for k in range(1, months):
        credit = phase.per_cycle_credit[k - 1] if phase and k <= phase.cycles else 0
        top = ceiling(baseline, cap_pct, k)
        cut = max(0, nb.total - credit - top)
        bills.append({"gross": nb.total, "usage": nb.usage_part, "credit": credit, "cut": cut,
                      "due": nb.total - credit - cut, "ceiling": top})
    return bills


@dataclass
class Adjustment:
    draft_total: int
    credits_applied: int
    expected_payable: int
    ceiling: int
    cut: int  # positive number; added to the draft as a negative invoice item

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def guardrail_adjustment(draft_total: int, metered_after_discount: int,
                         credits_available: int, ceiling_amount: int) -> Adjustment:
    """Size the negative invoice item for a draft invoice.

    Credit grants apply only to metered lines and only at finalization, so we
    count what they will cover before deciding how much to cut.
    """
    applied = max(0, min(credits_available, metered_after_discount))
    payable = draft_total - applied
    cut = max(0, payable - ceiling_amount)
    return Adjustment(draft_total, applied, payable, ceiling_amount, cut)


# ----------------------------------------------------------------- canary ---

@dataclass
class CanaryConfig:
    cohort_pct: float = 5.0
    max_cancel_rate: float = 10.0    # % of cohort cancelling/downgrading in notice window
    max_failure_rate: float = 10.0   # % of cohort with failed payment in first billing window


def cohort_size(n: int, pct: float) -> int:
    return 0 if n == 0 else max(1, math.ceil(n * pct / 100.0))


def canary_verdict(size: int, cancellations: int, failures: int,
                   cfg: CanaryConfig) -> str | None:
    if size == 0:
        return None
    if cancellations / size * 100.0 > cfg.max_cancel_rate:
        return (f"cancellations/downgrades {cancellations}/{size} in the notice window "
                f"exceed {cfg.max_cancel_rate:g}%")
    if failures / size * 100.0 > cfg.max_failure_rate:
        return (f"failed payments {failures}/{size} in the first billing window "
                f"exceed {cfg.max_failure_rate:g}%")
    return None


# ----------------------------------------------------------------- notice ---

SYMBOL = {"usd": "$", "eur": "€", "gbp": "£"}


def money(cents: int, currency: str) -> str:
    sym = SYMBOL.get(currency.lower(), currency.upper() + " ")
    sign = "-" if cents < 0 else ""
    return f"{sign}{sym}{abs(cents) / 100:,.2f}"


def notice_text(name: str, currency: str, proj: Projection, switch_date: str,
                phase: PhaseIn | None = None) -> str:
    lines = [
        f"Hi {name},",
        f"From {switch_date} your plan moves from per-seat pricing to seats plus AI usage.",
        f"Your current bill: {money(proj.old_total, currency)} a month.",
        f"Estimated new bill: {money(proj.new_total, currency)} a month, based on your last months of usage.",
        "Your bill moves from the start of the month to the end: the first invoice after "
        "the switch covers seats only, and usage is billed a month later.",
    ]
    if phase and phase.total_credit:
        lines.append(
            f"We're phasing this in over {phase.cycles} cycles with "
            f"{money(phase.total_credit, currency)} in usage credits, so no bill rises "
            "more than the promised limit in a single cycle.")
    return "\n".join(lines)
