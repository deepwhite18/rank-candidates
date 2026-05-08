---
name: rank-candidates
description: Score and tier early-career-researcher candidates from CVs produced by `wos-author-cvs`. Applies a transparent, configurable ranking model (research quality, field-normalised impact, collaboration network, trajectory, two-mode coherence, prestige, recognition) using cached OpenAlex data and a per-bucket venue-tier list. Performs within-bucket percentile normalisation so candidates compete only against same-bucket peers, then assigns A/B/C/D tiers. Writes a flat ranking TSV plus a `## Ranking` block injected into every candidate's CV markdown. Use this skill when the user wants to rank, score, tier, prioritise, or assign quality scores to recruiting candidates from an existing CV pipeline. Typical follow-up to `wos-author-cvs`.
argument-hint: "[--data-dir DIR] [--limit N] [--llm] [--score-only] [--inject-only]"
---

# Rank early-career-researcher candidates

For every candidate CV under `<data-dir>/cvs/`, this skill computes a composite
score `S` and an A/B/C/D tier within the candidate's research bucket, and
inserts the result back into the CV markdown as a `## Ranking` section.

The scoring model is documented in `ranking_model.md` next to this file. Short
version:

\[
S \;=\; 0.35\,Q + 0.25\,F + 0.15\,C + 0.10\,T + 0.10\,R + 0.03\,P + 0.02\,E
\]

| Symbol | Meaning |
|---|---|
| `Q` | Research quality (top-3 paper rubric + venue tier + top-tier paper share) |
| `F` | Field-normalised citation impact (median FWCI percentile over verified pubs) |
| `C` | Collaboration network (distinct coauthor institutions / countries / share with external coauthors) |
| `T` | Trajectory (slope of FWCI percentile vs publication year) |
| `R` | Coherence — **two-mode**: max of specialist concentration (low topic entropy) and coherent-bridger (exactly two OpenAlex fields each ≥25%, third ≤20%) |
| `P` | Prestige (PhD institution rank percentile; defaults to neutral 50 when missing) |
| `E` | External recognition (manual override slot; defaults to 50) |

Each raw component is converted to a **within-bucket percentile** before
weights are applied, so a Photonics-IC candidate competes only against other
Photonics-IC candidates on every axis. Final tier cutoffs are top 5% / 5–20% /
20–50% / bottom 50% within each bucket. Candidates with no resolvable verified
pubs in the OpenAlex cache, or whose WoS anchor paper isn't in their verified
list, are auto-D'd.

Conflation-flagged pubs ("Likely conflation — drop unless review" appendix in
the CV) are intentionally **ignored** — neither credited nor penalised.

## Arguments

`$ARGUMENTS` — flags only; no positional arguments.

1. `--data-dir DIR` — root containing `cvs/`, `cache_openalex/`, and
   `master_classifications.tsv`. Default: `./cv_data` in the current working
   directory. Same convention as `wos-author-cvs`.
2. `--limit N` — score only the first N CVs. Default: all CVs in `cvs/`.
3. `--llm` — use the Anthropic API to score the top 3 papers per candidate
   against a 4-axis rubric (novelty / depth / evidence / impact, each 0–25)
   instead of the cheap default proxy. Requires `ANTHROPIC_API_KEY` in the
   environment and `pip install anthropic`. Per-DOI rubric scores cache to
   `<data-dir>/llm_rubric_cache.json` so re-runs only call the API for new
   papers.
4. `--llm-model MODEL` — override the LLM model. Default: `claude-haiku-4-5`.
5. `--score-only` — skip the CV-injection phase.
6. `--inject-only` — skip the scoring phase; just re-inject from an existing
   `scores.tsv`. Use this after editing the score file by hand.

## Prerequisites

| Path | Created by | Required |
|---|---|---|
| `<data-dir>/cvs/*.md` | `wos-author-cvs` | yes |
| `<data-dir>/cache_openalex/*.json` | `wos-author-cvs` | yes |
| `<data-dir>/master_classifications.tsv` | the bucket-classification step | yes |
| `<data-dir>/venue_tiers.tsv` | this skill (auto-copied from default on first run) | yes |

The skill's default `venue_tiers.tsv` covers all 32 buckets used by the
classification rubric. On the first run the file is copied into `<data-dir>/`
so you have an editable per-project copy. Edit the local copy to retune
rankings; the skill's default is left untouched.

## How to run

```bash
python3 "$CLAUDE_SKILL_DIR/scripts/run_pipeline.py" [options]
```

Or invoke either phase individually:

```bash
python3 "$CLAUDE_SKILL_DIR/scripts/score_candidates.py" --data-dir ./cv_data
python3 "$CLAUDE_SKILL_DIR/scripts/inject_scores.py"   --data-dir ./cv_data
```

Example invocations:

```bash
# Default: score every CV in ./cv_data and inject results into the markdown
/rank-candidates

# Custom data dir
/rank-candidates --data-dir ./recruiting_2026

# Smoke test on 50 CVs
/rank-candidates --limit 50

# LLM-graded Q_top3 (requires Anthropic API)
/rank-candidates --llm

# Re-score only (don't touch the CVs)
/rank-candidates --score-only

# Re-inject from an edited scores.tsv (don't re-score)
/rank-candidates --inject-only
```

After the script finishes, briefly summarise to the user:

- the tier distribution (counts of A/B/C/D),
- where the outputs live (`scores.tsv`, `scores_detail.json`, and the per-CV
  `## Ranking` blocks),
- and any standout issues (e.g., bucket name mismatches, large `missing_works`
  counts, or auto-D candidates).

## Outputs

```
<data-dir>/
├── scores.tsv               # flat ranking, one row per candidate
├── scores_detail.json       # full per-candidate breakdown (raw + normalised)
├── venue_tiers.tsv          # editable per-project copy of the tier list
├── llm_rubric_cache.json    # only when --llm was used
└── cvs/<id>.md              # each CV gets a `## Ranking` section after the identity block
```

### `scores.tsv` columns

| Column | Meaning |
|---|---|
| `id` | candidate id (matches `cvs/<id>.md`) |
| `bucket` | bucket slug |
| `tier` | A / B / C / D (within bucket) |
| `S` | composite score 0–100 |
| `Q_norm`, `F_norm`, `C_norm`, `T_norm`, `R_norm` | within-bucket percentile per component |
| `Q_raw`, `F_raw`, `C_inst_raw`, `C_country_raw`, `C_external_raw` | raw sub-scores |
| `Q_top3_raw`, `Q_venue_raw`, `Q_selectivity_raw` | the three Q sub-components |
| `n_works` | verified pubs successfully resolved against the OpenAlex cache |
| `missing_works` | verified DOIs not found in cache |
| `flags` | `;`-separated red flags (`no_verified_pubs_with_cache`, `anchor_not_in_verified`) |
| `top3_dois` | DOIs of the three papers used for Q_top3 |

### Quick filters on the output

```bash
# Top tier-A in a specific bucket, sorted by S
awk -F'\t' '$2=="compute_in_memory_ai_accelerator_chip_design" && $3=="A"' \
    cv_data/scores.tsv | sort -t$'\t' -k4nr

# Per-bucket top-5
sort -t$'\t' -k2,2 -k4,4nr cv_data/scores.tsv \
  | awk -F'\t' 'NR>1 {if(++c[$2]<=5) print}'

# Per-bucket tier-A counts
awk -F'\t' '$3=="A"{print $2}' cv_data/scores.tsv | sort | uniq -c | sort -rn
```

## Editing the venue tier list

`<data-dir>/venue_tiers.tsv` is a plain TSV: `bucket<TAB>venue<TAB>tier`. Lines
starting with `#` are ignored.

- Bucket `*` applies to every bucket; bucket-specific entries override `*`.
- Venue strings match case-insensitively against the OpenAlex
  `primary_location.source.display_name`. If that's missing (common for
  conference papers in the paginated cache), the matcher falls back to the
  journal name parsed from the CV markdown's verified-pubs table.
- Substring fallback (longest match wins) handles
  conference-proceedings names like *2024 ACM/IEEE 61st Design Automation
  Conference* matching the canonical *Design Automation Conference* entry.

After editing, re-run with `--inject-only` is **not** enough — re-score first:

```bash
/rank-candidates                   # full re-score + re-inject
# or, equivalently:
/rank-candidates --score-only      # re-score, leave CVs untouched
/rank-candidates --inject-only     # update CVs from the new scores.tsv
```

## Cost & runtime

| Mode | 4,313 CVs |
|---|---|
| Default (no LLM) | ~95 seconds, free |
| `--llm` (Haiku rubric, 3 papers each) | ~13K LLM calls; cached after first run |

Cache: every per-DOI LLM rubric is persisted in
`<data-dir>/llm_rubric_cache.json`, so re-runs with `--llm` only call the API
for newly-added candidates.

## Pipeline architecture

```
<data-dir>/cvs/<id>.md  +  cache_openalex/  +  master_classifications.tsv
   │
   ▼  parse_cv()              verified DOIs, anchor DOIs, OpenAlex id, primary
   │                          institution, per-DOI venue from md table
   │
   ▼  per-paper feature extraction
   │   ├── load_work / load_author_works   prefer per-DOI cache, fall back to
   │   │                                   per-author paginated cache
   │   ├── venue_tier_of                   exact match -> longest-substring
   │   ├── fwci_percentile                 citation_normalized_percentile or
   │   │                                   cited_by_percentile_year midpoint
   │   ├── coauthor_features               distinct insts/countries/external share
   │   └── topic_distribution              OpenAlex primary topic + field shares
   │
   ▼  per-candidate raw components Q/F/C/T/R/P/E
   │
   ▼  within-bucket percentile normalisation
   │
   ▼  weighted sum -> S, then tier cutoffs (5/15/30/50) within bucket,
   │                  with auto-D for no-pubs / anchor-mismatch
   │
   ▼  scores.tsv + scores_detail.json
   │
   ▼  inject_scores.py     `## Ranking` section into each cvs/<id>.md
```

## Editing the model

The full logic lives under `scripts/`. Edit in place; outputs are
deterministic given the same inputs.

- `score_candidates.py` — feature extraction, normalisation, and tier assignment.
- `inject_scores.py` — markdown injection (idempotent).
- `run_pipeline.py` — CLI wrapper that runs both phases.
- `venue_tiers.tsv` — default per-bucket venue tier list (copy is taken into
  the user's data-dir on first run).
- `../ranking_model.md` — the design document.

## Known limitations

- **`P` (prestige)** is currently a flat 50 unless you populate ORCID education
  history before scoring. The 3% weight makes this nearly noise-floor.
- **`E` (external recognition)** has no automated source; defaults to 50. Edit
  `scores.tsv` by hand and re-run with `--inject-only` if you want to inject
  award/fellowship signal.
- **Q_top3 (no-LLM mode)** is a cheap proxy `0.5 × FWCI_percentile + 0.5 × venue_tier`,
  which works but doesn't read the abstract. Use `--llm` if you want
  abstract-aware grading.
- **Conference proceedings** sometimes have a missing OpenAlex
  `source.display_name`; the markdown-fallback handles most cases but
  occasional venues escape both. Add the literal proceeding name to
  `venue_tiers.tsv` if a specific conference is being missed.
