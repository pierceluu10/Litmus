# Litmus

Turn the claims you highlighted in research papers into real experiments, run them with parallel agents, and steer
the research at every step.

Live Demo: https://tryoutlitmus.vercel.app/

## What it does

Papers are full of claims, and checking whether one holds in your own setup means training, rerunning on more seeds and
comparing numbers by hand. Litmus does that loop for the claims you already marked.

1. **Connect your library.** Litmus reads your highlights and notes from Papiers and keeps the
   ones about what you are researching. Your notes count most: they are your doubts.
2. **Pick a claim.** Litmus, the lead researcher, drafts the first experiment and dispatches an agent.
3. **Agents run real experiments.** Each one trains on CIFAR-10 on an NVIDIA A100, five paired seeds, against its parent
   re-run at the same settings. A locked statistics module grades it: confirmed, refuted or inconclusive, with a
   confidence interval.
4. **You steer.** When a result comes back refuted, the agent searches your library for why and asks you what to do.
   Each agent suggests its own next experiments; you choose which run, up to four in parallel.
5. **Ask Litmus.** Chat about one agent or the whole research. **Explore this topic further** searches arXiv for related
   papers you have not read yet, so the next step can start with reading.
6. **Write it up.** Litmus writes an abstract in which every sentence cites the experiment and the highlight behind it.
7. **Back to Papiers.** Once you approve, each claim an agent tested gets a highlight in Papiers tinted by its verdict,
   with the results in its note, and any paper autoresearch found can be added to your library in one click.

The research grows as a map around Litmus: each node is a training run that actually happened, each line one change,
traced to the highlight, note or decision it came from.

## How it works

```
Papiers CLI ──▶ library (highlights, notes)          Modal (A100): airbench94, 5 seeds, epochs streamed live
                    │                                        ▲
                    ▼                                        │
React + three.js ◀──WebSocket── FastAPI ◀── LangGraph engine ┴──▶ grader (paired t-intervals, locked)
   (you steer)  ──REST────────▶          (one branch per agent:  run → grade → reflect → suggest)
```

- **Engine.** A LangGraph graph with one parallel branch per agent. A question pauses only its own branch, and SQLite
  checkpoints let a restarted server resume every session exactly where it was.
- **Fair comparisons.** Every child is graded against its parent re-run on the same seeds, and training length is fixed
  for every experiment, so results compare directly. Borderline results get five more seeds automatically.
- **Grounded reasoning.** Structured outputs from Claude or OpenAI power Litmus's chat, each agent's next steps, the suggested
  questions and the abstract. Citations to anything the model was not given are stripped.
- **Cheap reruns.** Results are cached by configuration and seed, so a repeated run costs nothing.

## Tech stack

| Area | Technologies |
|---|---|
| Frontend | React 19, TypeScript, Vite, Tailwind CSS v4, three.js (react-three-fiber, drei), Motion, zustand, d3 |
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic, LangGraph with SQLite checkpoints, SQLite |
| AI | Claude API or OpenAI API (structured outputs) |
| Compute | Modal (A100), PyTorch, [airbench94](https://github.com/KellerJordan/cifar10-airbench) on CIFAR-10 |
| Research data | Papiers CLI, arXiv API |
| Statistics | SciPy |

## Getting started

### Prerequisites

- Node.js 22+ and npm
- Python 3.12 with [uv](https://docs.astral.sh/uv/)
- For live runs: an Anthropic or OpenAI API key, a [Modal](https://modal.com) account (`uv run modal setup`), and the Papiers CLI
  (`npm install -g papiers`, then `papiers auth login`)

### Run

```bash
cp .env.example backend/.env   # add your API key (and PAPIERS_TOKEN if you have not logged in)
./dev.sh                       # backend on :8000, frontend on http://localhost:5173
```

Litmus works with either Claude or OpenAI. It uses Claude by default; set `LLM_PROVIDER=openai` and `OPENAI_API_KEY`
to use OpenAI instead.

The first live run needs the trainer deployed once: `cd backend && uv run modal deploy litmus/modal_app.py`.

```bash
cd frontend && npm install && npm run dev
```

### Tests

```bash
cd backend && uv run pytest     # engine, API contract, grader (CPU only)
cd frontend && npm test         # reducer, layout, simulator, grader port
```

### Claim benchmark

`backend/benchmark/claims.json` holds 40 claims from the papers behind airbench94's tricks, each labeled with the
verdict published evidence implies at ~10 epochs (and whether that evidence was measured on airbench94 itself). The
benchmark runs each claim through the real agent path (Litmus drafts the experiment, Modal trains it, the grader
decides) and scores how often Litmus reaches the published verdict on the claim's own knob.

```bash
cd backend && uv run litmus benchmark   # needs an API key and Modal; writes benchmark-report.json
```

GitHub Actions runs it on every PR and on demand (`.github/workflows/benchmark.yml`), and fails the check below 33 of
40 claims matching. It needs repo secrets `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET` and `ANTHROPIC_API_KEY` (or
`OPENAI_API_KEY` with the repo variable `LLM_PROVIDER=openai`).

### Paper review

A paper review turns every claim of one benchmark paper into its own experiment and agent, all in the first wave of
the LangGraph engine, with at most 20 in flight at once (LangGraph `max_concurrency`, `--parallel`), one Modal A100
each. Modal's plan limit also applies: on the Starter plan 10 GPUs train at once and the rest queue.

```bash
cd backend && uv run litmus review --paper airbench --fresh   # prints the wall-clock and peak experiments in flight
```

## Project structure

```
backend/    FastAPI app, LangGraph engine, grader, Papiers and arXiv clients, Modal trainer
frontend/   React app: workspace, 3D scene, in-browser demo backend
```
