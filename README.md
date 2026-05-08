# rank-candidates — a Claude Code skill

Score and tier early-career-researcher candidates from CVs produced by the
[`wos-author-cvs`](https://github.com/) skill. Applies a transparent,
configurable ranking model and writes back tier (A/B/C/D) plus component
sub-scores to a TSV and into each CV's markdown.

## What it does

For every candidate CV under `<data-dir>/cvs/`, the skill:

1. Parses verified first-author publications from the CV markdown (skipping
   conflation-flagged ones).
2. Pulls per-paper data from the OpenAlex cache shipped by `wos-author-cvs`
   (FWCI percentile, coauthors, topics, venue).
3. Looks up each venue against a per-bucket tier list (T1–T4).
4. Computes seven component scores (Q, F, C, T, R, P, E) per candidate.
5. Normalises each component to a within-bucket percentile so candidates
   compete only against same-bucket peers.
6. Combines into a composite score `S` and assigns tiers within bucket
   (top 5% → A, 5–20% → B, 20–50% → C, bottom 50% → D).
7. Writes `scores.tsv`, `scores_detail.json`, and a `## Ranking` block in
   each CV's markdown.

## Composite score

```
S = 0.525·Q + 0.25·F + 0.075·C + 0.05·T + 0.05·R + 0.03·P + 0.02·E
```

| Symbol | Meaning |
|---|---|
| `Q` | Research quality — weighted top-3 paper score (0.70·top + 0.20·#2 + 0.10·#3); missing slots count as 0 |
| `F` | Field-normalised citation impact — median FWCI percentile across verified pubs |
| `C` | Collaboration network — distinct coauthor institutions / countries / share-with-external |
| `T` | Trajectory — slope of FWCI percentile vs publication year |
| `R` | Coherence (two-mode) — specialist concentration OR coherent bridger across two fields |
| `P` | Prestige — PhD institution rank percentile (defaults to 50 when missing) |
| `E` | External recognition — manual override slot for awards / fellowships (defaults to 50) |

See [`ranking_model.md`](./ranking_model.md) for the full design and rationale.

## Install

Clone into your Claude Code skills directory:

```bash
git clone https://github.com/deepwhite18/rank-candidates.git \
    ~/.claude/skills/rank-candidates
```

Then invoke from any project that has a `cv_data/` folder (produced by
`wos-author-cvs`):

```bash
/rank-candidates                         # default: ./cv_data
/rank-candidates --data-dir ./other_dir
/rank-candidates --limit 50              # smoke test
/rank-candidates --llm                   # use Anthropic API for Q_top3 rubric
/rank-candidates --score-only            # don't touch the CVs
/rank-candidates --inject-only           # re-inject from edited scores.tsv
```

## Prerequisites

Produced by `wos-author-cvs` (or compatible pipeline):

| Path | Required |
|---|---|
| `<data-dir>/cvs/*.md` | yes — each CV's markdown |
| `<data-dir>/cache_openalex/*.json` | yes — per-DOI and per-author OpenAlex caches |
| `<data-dir>/master_classifications.tsv` | yes — bucket assignment per candidate |
| `<data-dir>/venue_tiers.tsv` | auto-copied from the skill default on first run |

## Outputs

```
<data-dir>/
├── scores.tsv               # flat ranking, one row per candidate
├── scores_detail.json       # full per-candidate breakdown (raw + normalised)
├── venue_tiers.tsv          # editable per-project copy of the tier list
├── llm_rubric_cache.json    # only when --llm was used
└── cvs/<id>.md              # each CV gets a `## Ranking` section
```

## Editing the venue tier list

`<data-dir>/venue_tiers.tsv` is a plain TSV: `bucket<TAB>venue<TAB>tier`.
Bucket `*` applies to every bucket; bucket-specific entries override `*`.
Substring fallback (longest match wins) handles long conference-proceedings
names matching the canonical entry.

After editing, re-score and re-inject:

```bash
/rank-candidates                # full re-score + re-inject
```

## Cost & runtime

| Mode | 4,313 CVs |
|---|---|
| Default (no LLM) | ~95 seconds, free |
| `--llm` (Anthropic Haiku rubric, top 3 papers each) | ~13K calls; cached after first run |

## License

MIT.
