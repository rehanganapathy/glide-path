from glidepath import engine as E

USD = E.Rates("usd", 3000, 1000, 50)


def test_project_buckets():
    light = E.project(USD, 10, [50] * 6, 15)
    assert light.old_total == 30000 and light.new_total == 12500
    assert light.bucket == "pays_less"
    heavy = E.project(USD, 10, [760] * 6, 15)
    assert heavy.new_total == 48000 and heavy.bucket == "breaks_guardrail"
    same = E.project(USD, 10, [400] * 3, 15)
    assert same.bucket == "about_same"


def test_coupon_applies_to_both_parts():
    p = E.project(USD, 10, [300], 15, pct_off=20)
    assert p.old_total == 24000
    assert p.seat_part == 8000 and p.usage_part == 12000


def test_ceiling_compounds_per_cycle():
    assert E.ceiling(30000, 15, 1) == 34500
    assert E.ceiling(30000, 15, 2) == 39675
    assert E.ceiling(30000, 15, 3, compound=False) == 34500


def test_phase_in_three_cycles():
    ph = E.phase_in(30000, 48000, 38000, 15)
    assert ph.cycles == 3
    assert ph.per_cycle_credit == [13500, 8325, 2374]


def test_phase_in_impossible_when_overage_is_seats():
    # all of the overage sits on licensed seats; credits can't touch it
    assert E.phase_in(10000, 30000, 0, 15) is None


def test_guardrail_counts_credits_first():
    adj = E.guardrail_adjustment(draft_total=70000, metered_after_discount=60000,
                                 credits_available=13500, ceiling_amount=34500)
    assert adj.credits_applied == 13500
    assert adj.cut == 70000 - 13500 - 34500
    none = E.guardrail_adjustment(30000, 10000, 0, 34500)
    assert none.cut == 0


def test_canary_thresholds():
    cfg = E.CanaryConfig()
    assert E.cohort_size(47, 5) == 3
    assert E.canary_verdict(3, 0, 0, cfg) is None
    assert "failed payments" in E.canary_verdict(3, 0, 1, cfg)
    assert "cancellations" in E.canary_verdict(3, 2, 0, cfg)
