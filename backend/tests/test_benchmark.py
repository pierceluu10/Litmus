"""Benchmark tests: the real propose validation, trainer cache, grader and scoring, with a fake LLM and trainer."""

import json

import pytest

from litmus import benchmark, grader, store
from litmus.engine import agent
from litmus.experiments import service
from litmus.experiments.knobs import BASELINE_KNOBS, DEFAULT_SEEDS, EXTRA_SEEDS
from litmus.llm import LLMError

# Accuracy effect (fraction) of each changed knob in the fake trainer.
EFFECTS = {"tta_level": -0.007, "cutout": -0.012, "translate": 0.001}
TRAINED: list[tuple[str, int]] = []


async def fake_stream_runs(knobs, seeds):
    changed = [k for k in knobs if knobs[k] != BASELINE_KNOBS[k]]
    for seed in seeds:
        TRAINED.append((",".join(changed) or "baseline", seed))
        acc = 0.94 + sum(EFFECTS[k] for k in changed) + 0.0003 * (seed % 3)  # shared per-seed noise: pairs cancel it
        if "translate" in changed:
            acc += 0.002 if seed % 2 else -0.002  # a small effect buried in noise: inconclusive on every seed count
        yield {"type": "run", "seed": seed, "val_acc": acc, "tta_val_acc": acc, "time_seconds": 4.2}


# claim id -> (predicted, knob changes) Litmus drafts for it
DRAFTS = {
    "tta": ("improves", {"tta_level": 0}),  # wrong framing: an ablation of a helpful feature predicts "hurts"
    "tta_ablation": ("hurts", {"tta_level": 0}),
    "cutout": ("improves", {"cutout": 16}),
    "wrong_knob": ("improves", {"tta_level": 1}),
    "translate": ("improves", {"translate": 4}),
}


async def fake_structured(prompt_name, schema, **values):
    assert prompt_name == "propose"
    claim_id = values["claims"][0]["id"]
    if claim_id == "llm_down":
        raise LLMError("propose: Anthropic API error: 503")
    predicted, changes = DRAFTS[claim_id]
    return agent.ProposalSet(thinking="", proposals=[agent.ProposalDraft(
        title=claim_id, hypothesis=claim_id, predicted=predicted, parent_star_id="S0",
        knob_changes=agent.KnobChanges(**changes), condition_notes="", claim_ids=[claim_id], agenda_ids=[])])


def claim(claim_id, knob, expected, direct=True):
    return benchmark.BenchmarkClaim(id=claim_id, paper="paper", text=claim_id, knob=knob, expected=expected,
                                    evidence="test", direct=direct)


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "litmus.sqlite")
    monkeypatch.setattr(store, "_db", None)
    monkeypatch.setattr(service, "stream_runs", fake_stream_runs)
    monkeypatch.setattr(agent, "structured", fake_structured)
    TRAINED.clear()


async def test_scores_verdicts_against_expected_and_checks_the_knob(fakes):
    report = await benchmark.run([
        claim("tta_ablation", "tta_level", "confirmed"),
        claim("tta", "tta_level", "confirmed"),  # Litmus framed it wrong: the grader refutes, so no match
        claim("cutout", "cutout", "refuted", direct=False),
        claim("wrong_knob", "cutout", "refuted"),
        claim("llm_down", "cutout", "refuted"),
    ])
    rows = {r["id"]: r for r in report["results"]}
    print(json.dumps(report, indent=1))

    assert (rows["tta_ablation"]["verdict"], rows["tta_ablation"]["match"]) == ("confirmed", True)
    assert rows["tta_ablation"]["delta"] == pytest.approx(EFFECTS["tta_level"])
    assert (rows["tta"]["verdict"], rows["tta"]["match"]) == ("refuted", False)
    assert (rows["cutout"]["verdict"], rows["cutout"]["match"]) == ("refuted", True)
    assert rows["wrong_knob"]["knob_match"] is False
    assert rows["llm_down"]["verdict"] == "error" and not rows["llm_down"]["match"] and "503" in rows["llm_down"]["error"]

    s = report["summary"]
    assert (s["claims"], s["errors"]) == (5, 1)
    assert s["match_rate"] == pytest.approx(2 / 5)
    assert s["direct_match_rate"] == pytest.approx(1 / 4) and s["indirect_match_rate"] == 1.0
    assert (s["matches"], s["min_matches"], s["passed"]) == (2, 5, False)  # 33/40 of 5 claims rounds up to 5


def test_gate_is_33_of_40():
    rows = [{"match": i < 33, "knob_match": True, "direct": True, "verdict": "confirmed"} for i in range(40)]
    assert benchmark.summarize(rows)["passed"] is True
    rows[0]["match"] = False
    summary = benchmark.summarize(rows)
    print(summary)
    assert (summary["matches"], summary["min_matches"], summary["passed"]) == (32, 33, False)


async def test_baseline_trains_once_and_shared_configs_hit_the_cache(fakes):
    await benchmark.run([claim("tta_ablation", "tta_level", "confirmed"), claim("tta", "tta_level", "confirmed")])
    assert TRAINED.count(("baseline", 0)) == 1
    assert TRAINED.count(("tta_level", 0)) == 1


async def test_inconclusive_effect_past_the_practical_threshold_gets_extra_seeds(fakes):
    report = await benchmark.run([claim("translate", "translate", "confirmed")])
    row = report["results"][0]
    assert abs(row["delta"]) >= grader.PRACTICAL_THRESHOLD
    assert (row["verdict"], row["n"]) == ("inconclusive", len(DEFAULT_SEEDS) + len(EXTRA_SEEDS))


def test_markdown_lists_every_claim_and_the_threshold():
    rows = [{"id": "a", "knob": "cutout", "expected": "refuted", "direct": True, "verdict": "refuted", "match": True,
             "knob_match": True, "knob_changes": {"cutout": 16}, "predicted": "improves", "delta": -0.012,
             "ci_low": -0.013, "ci_high": -0.011, "n": 5},
            {"id": "b", "knob": "cutout", "expected": "refuted", "direct": False, "verdict": "error", "match": False,
             "knob_match": False, "error": "boom"}]
    text = benchmark.markdown({"summary": benchmark.summarize(rows), "results": rows})
    print(text)
    assert "**1/2** claims match" in text and "threshold 2/2: FAIL" in text
    assert "| ✅ a | refuted | refuted | -1.20 | [-1.30, -1.10] | 5 |" in text
    assert "| ❌ b | refuted | error |" in text


def test_benchmark_claims_are_well_formed():
    claims = benchmark.load_claims()
    print(f"{len(claims)} claims, {sum(c.direct for c in claims)} with direct evidence")
    assert len(claims) == 40
    assert len({c.id for c in claims}) == len(claims)
    assert all(c.knob in agent.KNOB_SCHEMA for c in claims)
    assert all(c.evidence.strip() for c in claims)
