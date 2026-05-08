# Ranking Model for Early-Career Researchers — Operational v2

## Design Principles

This framework scores postdocs and assistant professors using fields available in the existing CV pipeline (`cv_data/cvs/*.md`, OpenAlex, Google Scholar). It is intentionally tied to data we can actually compute on, not to abstract intentions.

The model prioritises:

- Research quality over quantity
- Field-normalised impact over raw citation counts
- Recent performance over lifetime accumulation
- Research coherence and trajectory
- Broad collaboration networks
- Reduced dependence on inherited prestige

The model intentionally de-emphasises:

- Total publication count
- Raw h-index
- Institutional pedigree
- Static career totals

## Inputs Used by the Model

For each candidate the scorer consumes:

- **Verified first-author publications since 2021** only. The "Likely conflation — drop unless review" papers are ignored entirely (no credit, no penalty).
- Per-paper title, abstract, year, venue, OpenAlex `citation_normalized_percentile`, OpenAlex topic + field + domain, full coauthor list (incl. affiliations and countries).
- Author-level OpenAlex 2-year mean citedness (fallback only).
- Education and employment from ORCID/Google Scholar (when present).
- Pre-computed bucket assignment from `cv_data/master_classifications.tsv`.

---

# Overall Scoring Formula

\[
S \;=\;
0.525\,Q \;+\;
0.25\,F \;+\;
0.075\,C \;+\;
0.05\,T \;+\;
0.05\,R \;+\;
0.03\,P \;+\;
0.02\,E
\]

| Symbol | Meaning |
|---|---|
| \(Q\) | Research quality |
| \(F\) | Field-normalised impact |
| \(C\) | Collaboration network score |
| \(T\) | Trajectory |
| \(R\) | Research coherence (two-mode) |
| \(P\) | Prestige / training background |
| \(E\) | External recognition |

**Within-bucket normalisation.** Each raw component is computed, then converted to a 0–100 percentile **within the candidate's bucket** (from `master_classifications.tsv`). Weights are then applied. This means every candidate is scored, but a "Photonics IC" candidate competes against other Photonics IC candidates on each axis, not against an analog-IC or quantum candidate. This avoids cross-field metric incomparability without throwing anyone away.

---

# 1. Research Quality (Q) — 52.5%

\[
Q \;=\; Q_{\text{top3}}
\]

Q is driven **only** by the candidate's three best papers. Earlier versions
included `Q_venue` (mean tier across all pubs) and `Q_selectivity` (share of
pubs in T1/T2), but averaging-over-all-pubs penalises productive candidates
whose mid-tier output dilutes their headline papers. The current model treats
"3 strong papers" as the demonstration of research capability and ignores the
long tail. `Q_venue` and `Q_selectivity` are still computed and reported as
diagnostics in `scores.tsv` — they just don't enter the composite.

## 1a. \(Q_{\text{top3}}\) — LLM rubric on top 3 papers

For the candidate's three best verified pubs since 2021 (selected by OpenAlex `citation_normalized_percentile`, ties broken by venue tier), an LLM scores each paper 0–100 from **title + abstract + venue only** (no full text — keeps cost down). Rubric, each axis 0–25:

1. **Novelty** — does the abstract claim a new mechanism, method, or capability vs. an incremental delta?
2. **Technical depth** — depth of evidence the abstract describes (theory + experiment, ablations, scale).
3. **Evidence strength** — concrete results (numbers, comparisons, baselines) vs. qualitative claims.
4. **Likely impact** — does the contribution plausibly change practice in the candidate's bucket?

\[
Q_{\text{top3}} \;=\; 0.70\,\text{score}_{(1)} \;+\; 0.20\,\text{score}_{(2)} \;+\; 0.10\,\text{score}_{(3)}
\]

where \(\text{score}_{(1)} \ge \text{score}_{(2)} \ge \text{score}_{(3)}\) are
the candidate's three highest-scoring verified pubs, sorted descending.

The headline paper dominates: 70% of Q_top3 comes from the candidate's single
best work. Sustained record matters but is secondary (20% + 10% from #2 and
#3).

**Quantity penalty.** Missing slots score 0. A candidate with 1 paper caps at
70 (= 0.70 × 100), 2 papers caps at 90 (= 0.70 × 100 + 0.20 × 100), and 3+
papers can reach the full 100. A candidate with 0 verified pubs auto-tiers to
D regardless.

## 1b. \(Q_{\text{venue}}\) — venue tier, mean over all verified pubs

Use a **per-bucket** venue tier list (one .tsv per bucket; built once, edited by hand). Tier values:

| Tier | Score |
|---|---|
| T1 (top venue in this bucket) | 100 |
| T2 | 75 |
| T3 | 50 |
| T4 | 25 |
| Unlisted | 0 |

\[
Q_{\text{venue}} \;=\; \frac{1}{N}\sum_{i=1}^{N} \text{tier\_score}(\text{venue}_i)
\]

over all \(N\) verified first-author pubs since 2021. Examples for IC-design buckets: ISSCC/JSSC/Nature Electronics = T1; DAC/MICRO/ISCA/IEDM/TCAD = T2; etc. Build the list per bucket — no single global list works across EE.

## 1c. \(Q_{\text{selectivity}}\) — concentration in top-tier venues

\[
Q_{\text{selectivity}} \;=\; 100 \cdot \frac{\#\{\text{pubs in T1 or T2}\}}{N}
\]

Captures whether high-end venues are a pattern or a one-off.

---

# 2. Field-Normalised Impact (F) — 25%

Use OpenAlex's per-work `citation_normalized_percentile` (already field- and year-normalised by OpenAlex). Aggregate as median across verified first-author pubs since 2021:

\[
F \;=\; 100 \cdot \operatorname{median}_i\!\bigl(\text{citation\_normalized\_percentile}_i\bigr)
\]

**Fallback** when `citation_normalized_percentile` is missing for a paper (rare, mostly very recent pubs): use OpenAlex 2-year mean citedness for that work's primary topic as a denominator. Pubs from 2026 with no citation history yet are excluded from the median rather than zeroed out.

Median (not mean) is deliberate — one viral paper shouldn't carry the whole score.

---

# 3. Collaboration Network Score (C) — 7.5%

Pull full coauthor lists from OpenAlex `works` (already cached in `cv_data/cache_openalex/`). Compute three sub-features over verified first-author pubs since 2021:

| Sub-feature | Definition |
|---|---|
| \(C_{\text{inst}}\) | \(\log(1 + \#\text{distinct coauthor institutions})\) |
| \(C_{\text{country}}\) | \(\log(1 + \#\text{distinct coauthor countries})\) |
| \(C_{\text{external}}\) | share of pubs with ≥1 coauthor outside the candidate's primary affiliation |

Each sub-feature is min-max normalised to 0–100 **within bucket**, then:

\[
C \;=\; 0.4\,C_{\text{inst}} \;+\; 0.3\,C_{\text{country}} \;+\; 0.3\,C_{\text{external}}
\]

Single-author papers contribute 0 to all three — that's the intended signal.

---

# 4. Trajectory (T) — 5%

Measures whether impact is rising, flat, or falling across the 5-year window.

\[
T \;=\; 50 \;+\; 50 \cdot \tanh\!\bigl(k \cdot \beta\bigr)
\]

where \(\beta\) is the OLS slope of `citation_normalized_percentile` regressed on publication year over verified pubs since 2021, and \(k\) is a scaling constant (start with \(k = 20\); tune if T saturates). The \(\tanh\) keeps T bounded to (0, 100) and centred at 50 for flat trajectories.

**Edge cases**:
- Fewer than 3 verified pubs across distinct years → \(T = F\) (no slope, fall back to level).
- All pubs in a single year → \(T = F\).

---

# 5. Research Coherence (R) — 5%, two-mode

Coherence accommodates both specialists and intentional bridgers (AI-for-Science being the canonical case). Compute both modes; take the max.

**Mode A — specialist concentration.** Let \(p_t\) be the share of pubs whose OpenAlex primary topic is \(t\). Define normalised entropy:

\[
H \;=\; -\sum_t p_t \log p_t \;\big/\; \log K
\]

where \(K\) is the number of distinct topics. Then

\[
R_{\text{A}} \;=\; 100\,(1 - H)
\]

A pure specialist with all pubs in one topic scores 100; a uniform scatter across many topics scores 0.

**Mode B — coherent bridger.** Compute the share \(f_j\) of pubs in each OpenAlex **field** (one level above topic, e.g., "Computer Science", "Materials Science", "Engineering", "Physics and Astronomy"). Sort fields by share; let \(f_{(1)}, f_{(2)}, f_{(3)}\) be the top three.

\[
R_{\text{B}} \;=\;
\begin{cases}
100 \cdot \min(f_{(1)} + f_{(2)},\, 1) & \text{if } f_{(1)} \ge 0.25 \text{ and } f_{(2)} \ge 0.25 \text{ and } f_{(3)} \le 0.20 \\
0 & \text{otherwise}
\end{cases}
\]

A candidate with 60% CS / 35% Materials / 5% other is a coherent bridger and scores ~95. A candidate split 40/30/30 across three fields scores 0 on Mode B (incoherent breadth).

\[
R \;=\; \max(R_{\text{A}},\, R_{\text{B}})
\]

---

# 6. Prestige / Training Background (P) — 3%

Map the PhD institution (if available in ORCID education) to a global rank percentile in the candidate's field, using QS-by-subject or CSRankings as appropriate per bucket. If education is missing, fall back to the first-author affiliation in the WoS list.

\[
P \;=\; 100 - \text{rank\_percentile}(\text{institution})
\]

Many CVs lack education data — impute \(P = 50\) (median) when unavailable. Weight is 3%, so imputation is harmless.

---

# 7. External Recognition (E) — 2%

No data is currently collected for this in the CV pipeline. Default \(E = 50\) for everyone. The 2% slot exists so a reviewer can manually override (e.g., add a known fellowship or major award) before final tier assignment, without re-running the pipeline.

---

# Tiering (final output)

The continuous score \(S \in [0, 100]\) is **not** the final output. Convert to tiers within each bucket:

| Tier | Within-bucket percentile | Action |
|---|---|---|
| **A** | top 5% | Manual review queue |
| **B** | next 15% (top 5–20%) | Secondary review |
| **C** | next 30% (top 20–50%) | Hold |
| **D** | bottom 50% | Drop |

Auto-D overrides regardless of score:

- 0 verified first-author pubs since 2021
- Anchor WoS paper not in the verified list (identity mismatch)
- All verified pubs in unrecognised venues (no T1–T4 hits)

---

# Pipeline Summary

For each candidate:

1. Load CV markdown + cached OpenAlex works.
2. Drop conflation-flagged pubs; keep verified pubs since 2021.
3. Compute raw \(Q_{\text{top3}}, Q_{\text{venue}}, Q_{\text{selectivity}}, F, C_{\text{inst}}, C_{\text{country}}, C_{\text{external}}, T, R, P, E\).
4. Within bucket, percentile-normalise each raw component to 0–100.
5. Apply weights → \(S\).
6. Apply tier cutoffs + auto-D rules.
7. Emit TSV row: `id, name, bucket, tier, S, Q, F, C, T, R, P, E, n_verified_pubs, top3_dois, flags`.

---

# Core Philosophy

The framework rewards:

- recent high-quality first-author work,
- strong field-normalised impact,
- coherent scientific direction (specialist or coherent bridger),
- broad and healthy collaboration networks,
- and upward trajectory.

The framework intentionally reduces emphasis on:

- raw publication counts,
- inherited prestige,
- large-group inflation,
- and static career totals.
