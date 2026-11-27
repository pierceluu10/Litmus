"""Environment config. Reads the repo-root .env (and backend/.env if present)."""

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
# Vercel's filesystem is read-only outside /tmp (and /tmp does not outlive the instance)
RUNTIME_DIR = Path("/tmp/litmus") if os.environ.get("VERCEL") else BACKEND_DIR
DATA_DIR = RUNTIME_DIR / "data"
EXPORTS_DIR = RUNTIME_DIR / "exports"

load_dotenv(BACKEND_DIR / ".env")
load_dotenv(REPO_DIR / ".env")

DEFAULT_BUDGET_GPU_SECONDS = 1800.0
DEFAULT_MODELS = {"claude": "claude-opus-5-5", "openai": "gpt-5.6-luna"}


def llm_provider() -> str:
    provider = os.environ.get("LLM_PROVIDER", "claude").lower()
    if provider not in DEFAULT_MODELS:
        raise RuntimeError(f"LLM_PROVIDER must be one of {sorted(DEFAULT_MODELS)}, got {provider!r}")
    return provider


def llm_model() -> str:
    return os.environ.get("LLM_MODEL") or DEFAULT_MODELS[llm_provider()]


def budget_gpu_seconds() -> float:
    return float(os.environ.get("LITMUS_BUDGET_GPU_SECONDS", DEFAULT_BUDGET_GPU_SECONDS))
