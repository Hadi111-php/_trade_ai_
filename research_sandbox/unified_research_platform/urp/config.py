"""Project definitions, roots, and protected paths. Single source of truth for isolation."""
from __future__ import annotations

from pathlib import Path

PLATFORM_ROOT = Path(__file__).resolve().parents[1]      # .../unified_research_platform
REPO_ROOT = Path(__file__).resolve().parents[3]          # repository root
RUNTIME_ROOT = PLATFORM_ROOT / "runtime"                 # the ONLY place the platform writes

PAL_ROOT = REPO_ROOT / "my_project" / "apps" / "pal"
OFFLINE_DATA_ROOT = REPO_ROOT / "data" / "bitunix_bybit_1m"  # tracked offline CSVs (Bitunix, Bybit)
HF_SNAPSHOT = (REPO_ROOT / "research_sandbox" / "data" / "imported"
               / "phone_hyperflow_desk" / "20261226T091908Z")
HF_LIVE_ROOT = Path.home() / "scalp-live" / "hyperflow-desk"        # absent in sandbox; protected anyway
PAL_ORIGINAL_HOME = Path.home() / "futures-scalp-lab-v2-2-"         # original project checkout; protected

PROJECTS = {
    "pal": {
        "name": "PAL Algorithm Research Lab",
        "venues": ["bybit", "bitunix"],
        "color": "#1d4ed8",
        "description": "Algorithm discovery, ratio/formula lab, registry. Bybit + Bitunix only.",
    },
    "hyperflow": {
        "name": "HyperFlow Brain Research Lab",
        "venues": ["hyperliquid", "bitunix"],
        "color": "#047857",
        "description": "Four-brain architecture observation (read-only). Brains keep their own state.",
    },
    "cross": {
        "name": "Cross-Market Research Engine",
        "venues": ["hyperliquid", "bitunix", "bybit"],
        "color": "#7c3aed",
        "description": "Independent historical cross-market experiments. Writes only to its own registry.",
    },
}

# Writes are refused under these roots, even if a path is otherwise inside the runtime.
PROTECTED_ROOTS = [
    PAL_ROOT / "data",
    PAL_ROOT / "docs" / "repro",
    PAL_ROOT / "algorithms" / "registry",
    PAL_ROOT / "manifests",
    HF_SNAPSHOT,
    HF_LIVE_ROOT,
    PAL_ORIGINAL_HOME,
    REPO_ROOT / "data",
]

# Dataset time windows (UTC, epoch seconds). Dev is used to choose parameters; test is touched once per spec.
DEV_WINDOW = ("2026-08-01T00:00:00Z", "2026-11-01T00:00:00Z")
TEST_WINDOW = ("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")
