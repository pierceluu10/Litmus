"""Claim benchmark: does Litmus reach the verdict that published evidence reaches?

Each benchmark claim goes through the same path as a claim in a session: Litmus drafts the experiment with the
propose prompt (validated, repaired once), the trainer runs it and the baseline on the same seeds, and the locked
grader decides, with 5 more paired seeds when a non-negligible effect is still inconclusive. A claim matches when
the experiment changed the claim's knob and the verdict equals the expected one in benchmark/claims.json, which
records the published evidence behind it.
"""

import asyncio
import json
import os
from typing import Literal

from pydantic import BaseModel

from litmus import grader
from litmus.config import BACKEND_DIR
from litmus.engine import agent, ops
from litmus.engine.graph import MAX_PARALLEL_EXPERIMENTS
from litmus.experiments.knobs import BASELINE_KNOBS, DEFAULT_SEEDS, EXTRA_SEEDS
from litmus.experiments.service import ExperimentError, run_config
from litmus.llm import LLMError
from litmus.models import Claim, Provenance, RunResult, SessionState, Star, apply_changes

CLAIMS_PATH = BACKEND_DIR / "benchmark" / "claims.json"
CONCURRENCY = MAX_PARALLEL_EXPERIMENTS  # claims in flight at once: each holds one LLM call or one Modal container
MIN_MATCHES, OF_CLAIMS = 33, 40  # CI fails below 33 of the 40 claims agreeing with the published verdict
GOAL = "Test whether this claim from the literature holds on our testbed."
INSTRUCTION = "Propose exactly one experiment: the most direct test of the claim, as the paper states it."


class BenchmarkClaim(BaseModel):
    id: str
    paper: str
    text: str
    note: str | None = None  # the human's doubt, as a highlight's annotation would carry it
    knob: str  # the knob a direct test of this claim must change
    expected: Literal["confirmed", "refuted"]
    evidence: str  # the published result the expected verdict comes from
    direct: bool  # True if that result was measured on airbench94 at ~10 epochs, not inferred from another setting


def load_claims(path=CLAIMS_PATH) -> list[BenchmarkClaim]:
    return [BenchmarkClaim(**c) for c in json.loads(path.read_text())]


def session_claim(claim: BenchmarkClaim) -> Claim:
    highlight = Provenance(kind="highlight", id=claim.id, doc_id=claim.paper, doc_title=claim.paper, text=claim.text)
    return Claim(id=claim.id, text=claim.text, doc_id=claim.paper, doc_title=claim.paper, annotation=claim.note,
                 weight=1, rank=1, provenance=[highlight])


async def _runs(knobs: dict, seeds: list[int]) -> list[RunResult]:
    return [RunResult(**r) for r in await run_config(knobs, seeds, lambda event: None)]


async def _baseline() -> Star:
    runs = await _runs(BASELINE_KNOBS, DEFAULT_SEEDS)
    return Star(id="S0", parent_id=None, depth=0, title="Baseline (airbench94)",
                hypothesis="airbench94's published configuration reaches about 94% on CIFAR-10.", knobs=BASELINE_KNOBS,
                knob_changes={}, provenance=[], chosen_by="agent", status="done", runs=runs,
                grade=grader.baseline_grade(ops._accuracies(runs), ops.METRIC))


async def evaluate(claim: BenchmarkClaim, baseline: Star) -> dict:
    """One claim's result row. Failures are rows with verdict "error", which never match."""
    row = {"id": claim.id, "knob": claim.knob, "expected": claim.expected, "direct": claim.direct}
    state = SessionState(id=f"bench_{claim.id}", goal=GOAL, budget_total=float("inf"), stars=[baseline])
    try:
        proposals, _ = await agent.propose(state, [session_claim(claim)], INSTRUCTION, max_waves=1, slots=1)
        proposal = proposals[0]
        knobs = apply_changes(BASELINE_KNOBS, proposal.knob_changes)
        runs, parent = await _runs(knobs, DEFAULT_SEEDS), baseline.runs
        grade = grader.grade(ops._accuracies(parent), ops._accuracies(runs), proposal.predicted, ops.METRIC)
        if grade["verdict"] == "inconclusive" and abs(grade["delta"]) >= grader.PRACTICAL_THRESHOLD:
            # The session's deterministic rule: an effect past the practical threshold that still straddles zero
            # gets 5 more paired seeds.
            runs = runs + await _runs(knobs, EXTRA_SEEDS)
            parent = parent + await _runs(BASELINE_KNOBS, EXTRA_SEEDS)
            grade = grader.grade(ops._accuracies(parent), ops._accuracies(runs), proposal.predicted, ops.METRIC)
    except (agent.ProposalError, LLMError, ExperimentError) as error:
        return {**row, "verdict": "error", "match": False, "knob_match": False, "error": str(error)}
    knob_match = claim.knob in proposal.knob_changes
    # A verdict on an experiment that never touched the claim's knob is not a verdict on the claim.
    return {**row, "verdict": grade["verdict"], "match": knob_match and grade["verdict"] == claim.expected,
            "knob_match": knob_match, "knob_changes": proposal.knob_changes,
            "predicted": proposal.predicted, "delta": grade["delta"], "ci_low": grade["ci_low"],
            "ci_high": grade["ci_high"], "n": grade["n"]}


def summarize(rows: list[dict]) -> dict:
    def rate(subset: list[dict], key: str) -> float | None:
        return sum(r[key] for r in subset) / len(subset) if subset else None

    matches = sum(r["match"] for r in rows)
    min_matches = -(-MIN_MATCHES * len(rows) // OF_CLAIMS)  # integer ceiling: 33/40 of 40 is exactly 33
    direct = [r for r in rows if r["direct"]]
    indirect = [r for r in rows if not r["direct"]]
    return {"claims": len(rows), "matches": matches, "match_rate": rate(rows, "match"), "knob_match_rate": rate(rows, "knob_match"),
            "direct_claims": len(direct), "direct_match_rate": rate(direct, "match"),
            "indirect_claims": len(indirect), "indirect_match_rate": rate(indirect, "match"),
            "errors": sum(r["verdict"] == "error" for r in rows), "grader_version": grader.GRADER_VERSION,
            "min_matches": min_matches, "passed": matches >= min_matches}


async def run(claims: list[BenchmarkClaim]) -> dict:
    baseline = await _baseline()
    limit = asyncio.Semaphore(CONCURRENCY)

    async def bounded(claim: BenchmarkClaim) -> dict:
        async with limit:
            return await evaluate(claim, baseline)

    rows = await asyncio.gather(*(bounded(c) for c in claims))
    return {"summary": summarize(rows), "results": rows}


def _percent(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def markdown(report: dict) -> str:
    s = report["summary"]
    lines = [
        "## Litmus claim benchmark",
        "",
        f"**{s['matches']}/{s['claims']}** claims match the published verdict "
        f"(threshold {s['min_matches']}/{s['claims']}: {'pass' if s['passed'] else 'FAIL'}).",
        "",
        f"- Direct evidence (airbench94, ~10 epochs): {_percent(s['direct_match_rate'])} of {s['direct_claims']}",
        f"- Indirect evidence (other settings): {_percent(s['indirect_match_rate'])} of {s['indirect_claims']}",
        f"- Experiment changed the claim's knob: {_percent(s['knob_match_rate'])}",
        f"- Errors: {s['errors']}, grader {s['grader_version']}",
        "",
        "| claim | expected | verdict | delta (pts) | CI95 (pts) | n | change |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        mark = "✅" if r["match"] else "❌"
        if r["verdict"] == "error":
            lines.append(f"| {mark} {r['id']} | {r['expected']} | error | | | | {r['error'][:80]} |")
            continue
        lines.append(f"| {mark} {r['id']} | {r['expected']} | {r['verdict']} | {r['delta'] * 100:+.2f} | "
                     f"[{r['ci_low'] * 100:+.2f}, {r['ci_high'] * 100:+.2f}] | {r['n']} | "
                     f"{json.dumps(r['knob_changes'])}{'' if r['knob_match'] else ' (wrong knob)'} |")
    return "\n".join(lines) + "\n"


async def main(out_path) -> bool:
    """Run the benchmark, write the JSON report, print (and in GitHub Actions, publish) the table. True if passed."""
    report = await run(load_claims())
    out_path.write_text(json.dumps(report, indent=1))
    table = markdown(report)
    print(table)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_path, "a") as f:
            f.write(table)
    return report["summary"]["passed"]
