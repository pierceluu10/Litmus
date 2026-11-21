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
SHARED_DIR = REPO_DIR / "shared"

load_dotenv(BACKEND_DIR / ".env")
load_dotenv(REPO_DIR / ".env")

DEFAULT_BUDGET_GPU_SECONDS = 1800.0
DEFAULT_MODEL = "claude-opus-5-5"


def llm_model() -> str:
    return os.environ.get("ANTHROPIC_MODEL") or DEFAULT_MODEL


def budget_gpu_seconds() -> float:
    return float(os.environ.get("LITMUS_BUDGET_GPU_SECONDS", DEFAULT_BUDGET_GPU_SECONDS))
