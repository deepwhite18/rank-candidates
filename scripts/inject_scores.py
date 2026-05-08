#!/usr/bin/env python3
"""Inject ranking scores into each candidate's CV markdown.

Reads `<data-dir>/scores.tsv` produced by `score_candidates.py` and inserts a
`## Ranking` section right after the identity block in each CV.

Idempotent: an existing `## Ranking` section is replaced.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

RANKING_BLOCK_RE = re.compile(
    r"\n## Ranking\n.*?(?=\n## |\Z)",
    re.DOTALL,
)
FIRST_H2_RE = re.compile(r"^## ", re.MULTILINE)


def render_block(row: dict) -> str:
    flags = (row.get("flags") or "").strip()
    flag_md = f"\n- **Flags**: {flags}" if flags else ""
    return (
        "\n## Ranking\n\n"
        f"- **Tier**: **{row['tier']}**  "
        f"(within bucket `{row['bucket']}`)\n"
        f"- **Composite score** S = {row['S']}\n"
        "  - Formula: S = 0.525 Q + 0.25 F + 0.075 C + 0.05 T + 0.05 R + 0.03 P + 0.02 E\n"
        "  - **Q** = Research quality — weighted top-3 paper score (0.70·top + 0.20·#2 + 0.10·#3); missing slots count as 0\n"
        "  - **F** = Field-normalised citation impact — median FWCI percentile across verified pubs\n"
        "  - **C** = Collaboration network — distinct coauthor institutions / countries / share-with-external\n"
        "  - **T** = Trajectory — slope of FWCI percentile vs publication year\n"
        "  - **R** = Coherence (two-mode) — specialist concentration OR coherent bridger across two fields\n"
        "  - **P** = Prestige — PhD institution rank percentile (defaults to 50 when missing)\n"
        "  - **E** = External recognition — manual override slot for awards / fellowships (defaults to 50)\n"
        "  - All components are within-bucket percentiles before weighting.\n"
        f"- **Within-bucket percentiles**: "
        f"Q={row['Q_norm']}, F={row['F_norm']}, C={row['C_norm']}, "
        f"T={row['T_norm']}, R={row['R_norm']}\n"
        f"- **Raw sub-scores**: "
        f"Q_top3={row['Q_top3_raw']}, Q_venue={row['Q_venue_raw']}, "
        f"Q_selectivity={row['Q_selectivity_raw']}, F={row['F_raw']}, "
        f"C_inst={row['C_inst_raw']}, C_country={row['C_country_raw']}, "
        f"C_external={row['C_external_raw']}\n"
        f"- **Pubs used**: {row['n_works']} verified  "
        f"(missing from cache: {row['missing_works']})\n"
        f"- **Top-3 DOIs (used for Q_top3)**: {row['top3_dois']}"
        f"{flag_md}\n"
    )


def inject_into(text: str, block: str) -> str:
    cleaned = RANKING_BLOCK_RE.sub("", text)
    m = FIRST_H2_RE.search(cleaned)
    if m:
        return cleaned[: m.start()] + block.lstrip("\n") + "\n" + cleaned[m.start():]
    return cleaned.rstrip() + "\n" + block


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="./cv_data",
                    help="dir containing cvs/ and scores.tsv")
    args = ap.parse_args()

    data_dir = Path(args.data_dir).resolve()
    scores_tsv = data_dir / "scores.tsv"
    cv_dir = data_dir / "cvs"

    if not scores_tsv.exists():
        print(f"ERROR: {scores_tsv} not found. Run score_candidates.py first.",
              file=sys.stderr)
        return 2
    if not cv_dir.exists():
        print(f"ERROR: {cv_dir} not found.", file=sys.stderr)
        return 2

    with scores_tsv.open() as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    print(f"Loaded {len(rows)} score rows from {scores_tsv}")

    written = 0
    missing_cv = 0
    for row in rows:
        cv_path = cv_dir / f"{row['id']}.md"
        if not cv_path.exists():
            missing_cv += 1
            continue
        text = cv_path.read_text(encoding="utf-8")
        block = render_block(row)
        new = inject_into(text, block)
        if new != text:
            cv_path.write_text(new, encoding="utf-8")
            written += 1
    print(f"Updated {written} CVs ({missing_cv} score rows had no CV file)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
