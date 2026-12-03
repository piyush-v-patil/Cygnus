"""Fill next N fills N where the postings allow it: when fewer pass, more are fetched and
scored, up to limits.look_further × N scored in the run; and the batch line says where the
rest went."""
import pytest

from autoapply import pipeline
from autoapply.pipeline import RunStats, look_further
from autoapply.review.server import batch_note, why_fewer


def _fake(monkeypatch, pool: int, pass_every: int):
    """`pool` postings left to look at; every `pass_every`-th scored one passes the cutoff."""
    st = {"left": pool, "scored": 0, "passed": 0, "rounds": []}

    def enrich(ctx, stats, limit):
        take = min(limit, st["left"])
        st["left"] -= take
        st["fetched"] = take
        stats["enriched"] += take

    def score(ctx, stats, limit):
        take = min(limit, st.pop("fetched", 0))
        st["rounds"].append(take)
        for _ in range(take):
            st["scored"] += 1
            stats["scored"] += 1
            if st["scored"] % pass_every == 0:
                st["passed"] += 1
            else:
                stats["held"] += 1

    def fill_candidates(ctx, limit, stats=None):
        return [f"k{i}" for i in range(min(st["passed"], limit or st["passed"]))]
    monkeypatch.setattr(pipeline, "enrich", enrich)
    monkeypatch.setattr(pipeline, "score", score)
    monkeypatch.setattr(pipeline, "fill_candidates", fill_candidates)
    return st


def _first_round(st, stats, ctx, limit):
    pipeline.enrich(ctx, stats, limit)
    pipeline.score(ctx, stats, limit)


def test_scores_more_until_the_number_asked_can_be_filled(make_ctx, monkeypatch):
    ctx = make_ctx()
    st = _fake(monkeypatch, pool=100, pass_every=2)          # half pass
    stats = RunStats()
    _first_round(st, stats, ctx, 10)                        # 10 looked at: 5 pass
    look_further(ctx, stats, 10)
    assert st["passed"] >= 10 and len(pipeline.fill_candidates(ctx, 10)) == 10
    assert stats["scored"] <= 30 and not stats.get("look_capped")
    assert st["rounds"][1] == 5                             # only as many more as were missing


def test_stops_at_three_times_the_number(make_ctx, monkeypatch):
    ctx = make_ctx()
    st = _fake(monkeypatch, pool=1000, pass_every=10)       # 1 in 10 passes
    stats = RunStats()
    _first_round(st, stats, ctx, 10)
    look_further(ctx, stats, 10)
    assert stats["scored"] == 30 and stats["look_capped"] == 1
    assert len(pipeline.fill_candidates(ctx, 10)) == 3


def test_stops_when_nothing_is_left_to_look_at(make_ctx, monkeypatch):
    ctx = make_ctx()
    st = _fake(monkeypatch, pool=12, pass_every=3)
    stats = RunStats()
    _first_round(st, stats, ctx, 10)
    look_further(ctx, stats, 10)
    assert st["left"] == 0 and stats["scored"] == 12 and not stats.get("look_capped")


@pytest.mark.parametrize("setting", [1])
def test_off_looks_at_only_the_number_asked(make_ctx, monkeypatch, setting):
    ctx = make_ctx()
    ctx.profile.limits.look_further = setting
    st = _fake(monkeypatch, pool=100, pass_every=2)
    stats = RunStats()
    _first_round(st, stats, ctx, 10)
    look_further(ctx, stats, 10)
    assert stats["scored"] == 10 and st["rounds"] == [10]


def test_a_stopped_run_looks_no_further(make_ctx, monkeypatch):
    ctx = make_ctx()
    st = _fake(monkeypatch, pool=100, pass_every=2)
    stats = RunStats()
    _first_round(st, stats, ctx, 10)
    stats["stopped"] = "budget reached"
    look_further(ctx, stats, 10)
    assert st["rounds"] == [10]


def test_run_calls_it_only_with_a_number(make_ctx, monkeypatch):
    calls = []
    monkeypatch.setattr(pipeline, "look_further", lambda ctx, stats, limit: calls.append(limit))
    for name in ("sync", "release_low_fit", "enrich", "score", "retry_stuck"):
        monkeypatch.setattr(pipeline, name, lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "fill_candidates", lambda *a, **k: [])
    ctx = make_ctx()
    pipeline.run(ctx, limit=7)
    pipeline.run(ctx)
    pipeline.run(ctx, limit=7, no_fill=True)
    assert calls == [7]


# ---- the batch line ------------------------------------------------------------------

def test_batch_line_says_where_the_rest_went():
    counts = {"ready": 2, "needs_input": 1, "scored": 12, "held": 5, "closed": 1, "company_run_cap": 1,
              "skipped_by_reason": {"no_sponsorship": 2, "low_fit": 1}}
    assert why_fewer(counts) == ("6 below your fit cutoff, 2 no visa sponsorship, 1 removed job(s), "
                                 "1 over the per-company limit for one batch")
    assert batch_note(counts, 10) == (
        "Batch done: filled 3 of 10 (2 ready, 1 need your answers, 0 stuck). The rest: 6 below your fit "
        "cutoff, 2 no visa sponsorship, 1 removed job(s), 1 over the per-company limit for one batch.")
    assert batch_note({**counts, "look_capped": 1}, 10).endswith(
        "Cygnus looked at as many as Settings → Run & company limits → Look further when few pass allows.")
    assert batch_note({"ready": 10}, 10) == "Batch done: filled 10 (10 ready, 0 need your answers, 0 stuck)."
    assert batch_note({"ready": 2}, 10).endswith("The rest: No more postings were waiting to be filled.") is False
    assert batch_note({"ready": 2}, 10).endswith("No more postings were waiting to be filled.")
    assert batch_note({"scored": 4, "held": 4}, 5) == (
        "Nothing filled in this batch: 4 below your fit cutoff. Fill next looks at the next ones.")
