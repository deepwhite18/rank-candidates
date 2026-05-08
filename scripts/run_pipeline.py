#!/usr/bin/env python3
"""End-to-end ranking pipeline: score every CV, then inject the result into each
candidate's markdown CV. Both phases are idempotent and re-runnable.

Usage:
    python3 run_pipeline.py [--data-dir DIR] [--limit N] [--llm]
                            [--score-only | --inject-only] [--llm-model MODEL]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="./cv_data",
                    help="dir containing cvs/, cache_openalex/, master_classifications.tsv")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--llm", action="store_true", help="use Anthropic API for Q_top3 rubric")
    ap.add_argument("--llm-model", default="claude-haiku-4-5")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--score-only", action="store_true", help="skip inject phase")
    g.add_argument("--inject-only", action="store_true", help="skip score phase, just inject existing scores.tsv")
    args = ap.parse_args()

    if not args.inject_only:
        cmd = [
            sys.executable, str(SCRIPT_DIR / "score_candidates.py"),
            "--data-dir", args.data_dir,
        ]
        if args.limit:
            cmd += ["--limit", str(args.limit)]
        if args.llm:
            cmd += ["--llm", "--llm-model", args.llm_model]
        rc = subprocess.call(cmd)
        if rc != 0:
            return rc

    if not args.score_only:
        cmd = [
            sys.executable, str(SCRIPT_DIR / "inject_scores.py"),
            "--data-dir", args.data_dir,
        ]
        rc = subprocess.call(cmd)
        if rc != 0:
            return rc

    return 0


if __name__ == "__main__":
    sys.exit(main())
