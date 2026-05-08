#!/usr/bin/env python3
"""Score early-career-researcher CVs per `ranking_model.md`.

Reads (under <data-dir>):
    master_classifications.tsv   bucket assignment per candidate
    cvs/<id>_<name>.md           verified pubs (DOIs)
    cache_openalex/work_doi_*.json   per-paper OpenAlex data
    cache_openalex/works_<aid>_*_p*.json  per-author paginated cache

Reads (under <data-dir> with skill-shipped fallback):
    venue_tiers.tsv              venue tier list

Writes (under <data-dir>):
    scores.tsv          flat ranking with sub-scores and tier
    scores_detail.json  full per-candidate breakdown
    llm_rubric_cache.json   only when --llm is used

Usage:
    python3 score_candidates.py [--data-dir DIR] [--llm] [--limit N]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Optional

# ----------------------------------------------------------------------------
# Mapping from human-readable bucket names (master_classifications.tsv) to
# slug names used in venue_tiers.tsv. Edit only if you add/rename buckets.
# ----------------------------------------------------------------------------
BUCKET_SLUGS = {
    "Analog / mixed-signal / RF IC design": "analog_mixed_signal_rf_ic_design",
    "Compute-in-memory / AI accelerator / chip design": "compute_in_memory_ai_accelerator_chip_design",
    "Hardware security / PUF": "hardware_security_puf",
    "FPGA": "fpga",
    "2D materials & advanced semiconductor devices": "2d_materials_advanced_semiconductor_devices",
    "Chip thermal management": "chip_thermal_management",
    "Intelligent sensing / MEMS / tactile": "intelligent_sensing_mems_tactile",
    "Magnetism / spintronics / magnetic thin films": "magnetism_spintronics_magnetic_thin_films",
    "Quantum + semiconductor": "quantum_semiconductor",
    "Vacuum micro/nano electronics": "vacuum_micro_nano_electronics",
    "Wearable / flexible electronics": "wearable_flexible_electronics",
    "Machine learning for materials / science": "machine_learning_for_materials_science",
    "Micro / nano robotics": "micro_nano_robotics",
    "Biophotonics / biomedical imaging": "biophotonics_biomedical_imaging",
    "Display / imaging / AR-VR": "display_imaging_ar_vr",
    "Nanophotonics / metasurface / plasmonics": "nanophotonics_metasurface_plasmonics",
    "Optical / photonic computing & AI": "optical_photonic_computing_ai",
    "Optoelectronic chips / photonics / MW-photonics": "optoelectronic_chips_photonics_mw_photonics",
    "Photovoltaics / energy harvesting": "photovoltaics_energy_harvesting",
    "Optical fiber communication and sensing": "optical_fiber_communication_and_sensing",
    "Photonics Integrated Circuits": "photonics_integrated_circuits",
    "Power electronics & wide-bandgap devices": "power_electronics_wide_bandgap_devices",
    "Antennas, radar & RF/microwave systems": "antennas_radar_rf_microwave_systems",
    "Wireless communication & networks": "wireless_communication_networks",
    "Power systems / smart grid": "power_systems_smart_grid",
    "AI/ML algorithms & applications": "ai_ml_algorithms_applications",
    "Cybersecurity / cryptography (non-hardware)": "cybersecurity_cryptography_non_hardware",
    "Acoustics / ultrasound / phononic (non-medical)": "acoustics_ultrasound_phononic_non_medical",
    "EDA / chip-design tooling (non-AI)": "eda_chip_design_tooling_non_ai",
    "Advanced packaging / heterogeneous integration": "advanced_packaging_heterogeneous_integration",
    "Energy materials / electrochemistry / catalysis": "energy_materials_electrochemistry_catalysis",
    "Others": "others",
}

TIER_SCORE = {"T1": 100, "T2": 75, "T3": 50, "T4": 25}

WEIGHTS = {"Q": 0.525, "F": 0.25, "C": 0.075, "T": 0.05, "R": 0.05, "P": 0.03, "E": 0.02}

SKILL_DIR = Path(__file__).resolve().parent  # scripts/
SKILL_VENUE_TIERS = SKILL_DIR / "venue_tiers.tsv"


# ============================================================================
# Loading
# ============================================================================

def load_venue_tiers(path: Path) -> dict[str, dict[str, str]]:
    """Return {bucket_slug: {normalized_venue: tier}}."""
    out: dict[str, dict[str, str]] = defaultdict(dict)
    with path.open() as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            bucket, venue, tier = parts
            tier = tier.strip().upper()
            if tier not in TIER_SCORE:
                continue
            out[bucket.strip()][normalize_venue(venue)] = tier
    return out


def load_classifications(path: Path) -> dict[str, str]:
    """Return {candidate_id: bucket_slug}."""
    out: dict[str, str] = {}
    with path.open() as f:
        header = f.readline().rstrip("\n").split("\t")
        idx_id = header.index("ID")
        idx_bucket = header.index("PrimaryBucket")
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) <= max(idx_id, idx_bucket):
                continue
            cid = parts[idx_id].strip()
            bucket_human = parts[idx_bucket].strip()
            slug = BUCKET_SLUGS.get(bucket_human)
            if slug is None:
                continue
            out[cid] = slug
    return out


# ============================================================================
# CV markdown parsing
# ============================================================================

VERIFIED_HEADER_RE = re.compile(
    r"^## First-Author Publications since 2021 — verified", re.IGNORECASE
)
DROP_HEADER_RE = re.compile(r"^### Likely conflation", re.IGNORECASE)
NEXT_HEADER_RE = re.compile(r"^##\s")
ANCHOR_HEADER_RE = re.compile(r"^## Anchor papers from your WoS list", re.IGNORECASE)
DOI_RE = re.compile(r"\[([^\]]+)\]\((https?://doi\.org/[^)]+)\)")
OPENALEX_ID_RE = re.compile(r"openalex\.org/(A\d+)")


def parse_cv(md_path: Path) -> dict:
    """Extract candidate id, anchor DOIs, verified DOIs, OpenAlex id, primary
    affiliation, and per-DOI venue from the verified-pubs table.

    Conflation-flagged pubs are intentionally skipped.
    """
    cid = md_path.stem
    text = md_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    anchor_dois: list[str] = []
    verified_dois: list[str] = []
    openalex_id: Optional[str] = None
    primary_inst: Optional[str] = None
    in_affiliation = False

    # First pass: extract OpenAlex id and primary affiliation
    for line in lines:
        if openalex_id is None:
            m = OPENALEX_ID_RE.search(line)
            if m:
                openalex_id = m.group(1)
        if line.startswith("## Affiliation in this WoS list"):
            in_affiliation = True
            continue
        if in_affiliation and line.startswith("- ") and primary_inst is None:
            primary_inst = line[2:].split(",")[0].strip()
            in_affiliation = False
        if in_affiliation and line.startswith("##"):
            in_affiliation = False

    # Second pass: extract anchor DOIs and verified-pub DOIs
    in_verified = False
    in_anchor = False
    for line in lines:
        if NEXT_HEADER_RE.match(line):
            if VERIFIED_HEADER_RE.match(line):
                in_verified = True
                in_anchor = False
                continue
            if ANCHOR_HEADER_RE.match(line):
                in_anchor = True
                in_verified = False
                continue
            in_verified = False
            in_anchor = False
            continue
        if DROP_HEADER_RE.match(line):
            in_verified = False
            continue
        if in_verified:
            for m in DOI_RE.finditer(line):
                doi = m.group(2).rsplit("doi.org/", 1)[-1].strip()
                if doi.startswith("10."):
                    verified_dois.append(doi.lower())
        elif in_anchor:
            for m in DOI_RE.finditer(line):
                doi = m.group(2).rsplit("doi.org/", 1)[-1].strip()
                if doi.startswith("10."):
                    anchor_dois.append(doi.lower())

    verified_dois = list(dict.fromkeys(verified_dois))
    anchor_dois = list(dict.fromkeys(anchor_dois))

    # Third pass: per-DOI venue from the verified-pubs markdown table
    venue_by_doi: dict[str, str] = {}
    in_verified = False
    for line in lines:
        if NEXT_HEADER_RE.match(line):
            in_verified = bool(VERIFIED_HEADER_RE.match(line))
            continue
        if DROP_HEADER_RE.match(line):
            in_verified = False
            continue
        if not in_verified or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 4:
            continue
        journal = cells[2]
        m = DOI_RE.search(cells[3])
        if not m:
            continue
        doi = m.group(2).rsplit("doi.org/", 1)[-1].lower()
        if doi.startswith("10.") and journal:
            venue_by_doi.setdefault(doi, journal)

    return {
        "id": cid,
        "verified_dois": verified_dois,
        "anchor_dois": anchor_dois,
        "openalex_id": openalex_id,
        "primary_inst": primary_inst,
        "venue_by_doi": venue_by_doi,
    }


# ============================================================================
# OpenAlex per-DOI cache lookup (with paginated-cache fallback)
# ============================================================================

def doi_to_cache_key(doi: str) -> str:
    return "work_doi_" + doi.replace("/", "_")


def load_work(cache_dir: Path, doi: str) -> Optional[dict]:
    p = cache_dir / (doi_to_cache_key(doi) + ".json")
    if not p.exists():
        return None
    try:
        with p.open() as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def load_author_works(cache_dir: Path, openalex_id: str) -> dict[str, dict]:
    """Build {doi -> work} from cached paginated `works_<aid>_*_p*.json`."""
    out: dict[str, dict] = {}
    for p in cache_dir.glob(f"works_{openalex_id}_*_p*.json"):
        try:
            with p.open() as f:
                d = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        for w in (d.get("results") or []):
            doi = (w.get("doi") or "").rsplit("doi.org/", 1)[-1].lower()
            if doi.startswith("10."):
                out.setdefault(doi, w)
    return out


# ============================================================================
# Per-paper feature extraction
# ============================================================================

def normalize_venue(s: str) -> str:
    if not s:
        return ""
    s = s.lower().strip()
    s = re.sub(r"\s+", " ", s)
    s = s.strip(" .,:")
    return s


_TIER_RANK = {"T1": 1, "T2": 2, "T3": 3, "T4": 4}


def _lookup_venue(name: str, venue_map: dict[str, str], global_map: dict[str, str]) -> Optional[str]:
    """Exact match first; on miss, longest-substring match. Highest tier wins."""
    if not name:
        return None
    if name in venue_map:
        return venue_map[name]
    if name in global_map:
        return global_map[name]
    best: Optional[str] = None
    best_len = 0
    for entry, tier in list(venue_map.items()) + list(global_map.items()):
        if len(entry) < 5:
            continue
        if entry in name:
            if len(entry) > best_len or (
                len(entry) == best_len and best is not None
                and _TIER_RANK[tier] < _TIER_RANK[best]
            ):
                best = tier
                best_len = len(entry)
    return best


def venue_tier_of(
    work: dict,
    venue_map: dict[str, str],
    global_map: dict[str, str],
    md_venue: Optional[str] = None,
) -> Optional[str]:
    pl = work.get("primary_location") or {}
    src = (pl or {}).get("source") or {}
    name_oa = normalize_venue(src.get("display_name") or "")
    tier = _lookup_venue(name_oa, venue_map, global_map)
    if tier is not None:
        return tier
    if md_venue:
        tier = _lookup_venue(normalize_venue(md_venue), venue_map, global_map)
        if tier is not None:
            return tier
    return None


def fwci_percentile(work: dict) -> Optional[float]:
    """0–100 impact score from citation_normalized_percentile or cited_by_percentile_year."""
    cnp = work.get("citation_normalized_percentile") or {}
    if isinstance(cnp, dict):
        v = cnp.get("value")
        if isinstance(v, (int, float)):
            return float(v) * 100
    cpy = work.get("cited_by_percentile_year") or {}
    if isinstance(cpy, dict):
        lo = cpy.get("min")
        hi = cpy.get("max")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            return (float(lo) + float(hi)) / 2.0
    return None


def coauthor_features(works: list[dict], primary_inst: Optional[str]) -> dict[str, float]:
    insts: set[str] = set()
    countries: set[str] = set()
    n_total = 0
    n_external = 0
    primary_inst_norm = (primary_inst or "").lower().strip()
    for w in works:
        n_total += 1
        has_external = False
        for ship in (w.get("authorships") or []):
            for inst in (ship.get("institutions") or []):
                name = (inst.get("display_name") or "").strip()
                if name:
                    insts.add(name.lower())
                    if primary_inst_norm and primary_inst_norm not in name.lower() \
                            and name.lower() not in primary_inst_norm:
                        has_external = True
                country = (inst.get("country_code") or "").strip()
                if country:
                    countries.add(country.upper())
        if has_external:
            n_external += 1
    return {
        "n_inst": float(len(insts)),
        "n_country": float(len(countries)),
        "share_external": (n_external / n_total) if n_total else 0.0,
    }


def topic_distribution(works: list[dict]) -> tuple[dict[str, float], dict[str, float]]:
    topic_counts: dict[str, int] = defaultdict(int)
    field_counts: dict[str, int] = defaultdict(int)
    n = 0
    for w in works:
        pt = w.get("primary_topic") or {}
        tname = (pt.get("display_name") or "").strip()
        fname = ((pt.get("field") or {}).get("display_name") or "").strip()
        if tname:
            topic_counts[tname] += 1
            n += 1
        if fname:
            field_counts[fname] += 1
    if n == 0:
        return {}, {}
    topics = {k: v / n for k, v in topic_counts.items()}
    fields = {k: v / max(1, sum(field_counts.values())) for k, v in field_counts.items()}
    return topics, fields


def coherence_score(topics: dict[str, float], fields: dict[str, float]) -> float:
    """Two-mode: max of specialist concentration and coherent-bridger."""
    if not topics:
        return 50.0
    K = len(topics)
    if K <= 1:
        R_a = 100.0
    else:
        H = -sum(p * math.log(p) for p in topics.values()) / math.log(K)
        R_a = 100.0 * (1.0 - H)
    R_b = 0.0
    if fields:
        sorted_f = sorted(fields.values(), reverse=True)
        f1 = sorted_f[0] if len(sorted_f) >= 1 else 0.0
        f2 = sorted_f[1] if len(sorted_f) >= 2 else 0.0
        f3 = sorted_f[2] if len(sorted_f) >= 3 else 0.0
        if f1 >= 0.25 and f2 >= 0.25 and f3 <= 0.20:
            R_b = 100.0 * min(f1 + f2, 1.0)
    return max(R_a, R_b)


def trajectory_score(per_paper: list[tuple[int, float]]) -> float:
    """T = 50 + 50 * tanh(0.20 * slope of percentile vs year)."""
    pts = [(y, p) for (y, p) in per_paper if p is not None]
    distinct_years = {y for y, _ in pts}
    if len(pts) < 3 or len(distinct_years) < 2:
        if pts:
            return statistics.mean(p for _, p in pts)
        return 50.0
    n = len(pts)
    mean_x = sum(y for y, _ in pts) / n
    mean_y = sum(p for _, p in pts) / n
    num = sum((y - mean_x) * (p - mean_y) for y, p in pts)
    den = sum((y - mean_x) ** 2 for y, _ in pts)
    if den == 0:
        return 50.0
    slope = num / den
    return 50.0 + 50.0 * math.tanh(0.20 * slope)


# ============================================================================
# LLM rubric for Q_top3 (optional)
# ============================================================================

LLM_RUBRIC_PROMPT = """You score a research paper using only its TITLE, ABSTRACT, and VENUE.

Rate four axes 0–25:
1. Novelty: new mechanism/method/capability vs incremental delta?
2. Technical depth: theory + experiment, ablations, scale.
3. Evidence strength: concrete numbers, baselines vs qualitative claims.
4. Likely impact: does this plausibly change practice in the bucket?

Return JSON only: {"novelty":N,"depth":N,"evidence":N,"impact":N}.

BUCKET: %s
TITLE: %s
VENUE: %s
ABSTRACT: %s
"""


def reconstruct_abstract(work: dict) -> str:
    inv = work.get("abstract_inverted_index") or {}
    if not inv:
        return ""
    positions: list[tuple[int, str]] = []
    for word, ps in inv.items():
        for p in ps:
            positions.append((p, word))
    positions.sort()
    return " ".join(w for _, w in positions)[:2000]


def llm_score_paper(client, model: str, bucket: str, work: dict, cache: dict, cache_path: Path) -> Optional[float]:
    doi = (work.get("doi") or "").lower().rsplit("doi.org/", 1)[-1]
    if doi in cache:
        d = cache[doi]
        return float(d.get("novelty", 0) + d.get("depth", 0) + d.get("evidence", 0) + d.get("impact", 0))
    title = work.get("title") or work.get("display_name") or ""
    venue = ((work.get("primary_location") or {}).get("source") or {}).get("display_name") or ""
    abstract = reconstruct_abstract(work)
    if not title or not abstract:
        return None
    prompt = LLM_RUBRIC_PROMPT % (bucket, title, venue, abstract)
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=200,
            messages=[{"role": "user", "content": prompt}],
        )
        txt = "".join(b.text for b in resp.content if hasattr(b, "text"))
        m = re.search(r"\{[^}]+\}", txt)
        if not m:
            return None
        data = json.loads(m.group(0))
        cache[doi] = data
        cache_path.write_text(json.dumps(cache, indent=2))
        return float(sum(data.get(k, 0) for k in ("novelty", "depth", "evidence", "impact")))
    except Exception as e:
        print(f"  LLM error on {doi}: {e}", file=sys.stderr)
        return None


# ============================================================================
# Per-candidate scoring
# ============================================================================

def score_candidate(
    cv: dict,
    bucket_slug: str,
    venue_map_bucket: dict[str, str],
    venue_map_global: dict[str, str],
    primary_inst: Optional[str],
    cache_dir: Path,
    use_llm: bool = False,
    llm_client=None,
    llm_model: str = "claude-haiku-4-5",
    llm_cache: Optional[dict] = None,
    llm_cache_path: Optional[Path] = None,
) -> dict:
    fallback_works: dict[str, dict] = {}
    if cv.get("openalex_id"):
        fallback_works = load_author_works(cache_dir, cv["openalex_id"])

    works = []
    missing = 0
    for doi in cv["verified_dois"]:
        w = load_work(cache_dir, doi)
        if w is None:
            w = fallback_works.get(doi)
        if w is None:
            missing += 1
            continue
        works.append(w)

    n = len(works)
    flags = []
    if n == 0:
        flags.append("no_verified_pubs_with_cache")
    if cv["anchor_dois"]:
        anchor_in_verified = any(ad in cv["verified_dois"] for ad in cv["anchor_dois"])
        if not anchor_in_verified:
            flags.append("anchor_not_in_verified")

    venue_by_doi = cv.get("venue_by_doi") or {}
    venue_tiers_per_paper: list[Optional[str]] = []
    for w in works:
        wdoi = (w.get("doi") or "").rsplit("doi.org/", 1)[-1].lower()
        md_venue = venue_by_doi.get(wdoi)
        venue_tiers_per_paper.append(
            venue_tier_of(w, venue_map_bucket, venue_map_global, md_venue=md_venue)
        )
    # Q_venue and Q_selectivity are kept as diagnostics in the output, but
    # they no longer enter Q itself. Q is driven entirely by Q_top3 — see
    # ranking_model.md for the rationale.
    if works:
        q_venue = sum(TIER_SCORE.get(t, 0) for t in venue_tiers_per_paper) / len(works)
        q_selectivity = 100.0 * sum(1 for t in venue_tiers_per_paper if t in ("T1", "T2")) / len(works)
    else:
        q_venue = 0.0
        q_selectivity = 0.0

    per_paper_pct: list[Optional[float]] = [fwci_percentile(w) for w in works]
    pct_known = [p for p in per_paper_pct if p is not None]

    top3_idx = sorted(
        range(len(works)),
        key=lambda i: (per_paper_pct[i] if per_paper_pct[i] is not None else -1),
        reverse=True,
    )[:3]
    # Q_top3 is a weighted sum of the candidate's three highest-scoring papers:
    #   70% top paper + 20% second + 10% third.
    # Missing slots count as 0, so a 1-paper candidate caps at 70/100 (quantity
    # deficit penalty); a 2-paper candidate caps at 90/100. LLM scoring
    # failures are also treated as 0.
    if use_llm and llm_client is not None and llm_cache_path is not None:
        scores = []
        for i in top3_idx:
            s = llm_score_paper(
                llm_client, llm_model, bucket_slug, works[i],
                llm_cache or {}, llm_cache_path,
            )
            scores.append(s if s is not None else 0.0)
    else:
        scores = []
        for i in top3_idx:
            pct = per_paper_pct[i] if per_paper_pct[i] is not None else 0.0
            tier_score = TIER_SCORE.get(venue_tiers_per_paper[i] or "", 0)
            scores.append(0.5 * pct + 0.5 * tier_score)
    # Sort top-3 scores descending and pad to 3 slots with 0
    scores.sort(reverse=True)
    while len(scores) < 3:
        scores.append(0.0)
    TOP3_WEIGHTS = (0.70, 0.20, 0.10)
    q_top3 = sum(w * s for w, s in zip(TOP3_WEIGHTS, scores))

    # Q is the candidate's top-3 paper quality only. Mean over the three
    # highest-FWCI verified pubs (or fewer if the candidate has <3 pubs).
    Q_raw = q_top3

    F_raw = statistics.median(pct_known) if pct_known else 0.0

    coauth = coauthor_features(works, primary_inst)
    C_raw_components = {
        "C_inst": math.log(1.0 + coauth["n_inst"]),
        "C_country": math.log(1.0 + coauth["n_country"]),
        "C_external": coauth["share_external"] * 100.0,
    }

    yp_pairs = []
    for w, p in zip(works, per_paper_pct):
        if p is None:
            continue
        y = w.get("publication_year")
        if isinstance(y, int):
            yp_pairs.append((y, p))
    T_raw = trajectory_score(yp_pairs)

    topics, fields = topic_distribution(works)
    R_raw = coherence_score(topics, fields)

    P_raw = 50.0
    E_raw = 50.0

    return {
        "id": cv["id"],
        "n_verified_dois": len(cv["verified_dois"]),
        "n_works_loaded": n,
        "missing_works": missing,
        "flags": flags,
        "raw": {
            "Q_top3": q_top3, "Q_venue": q_venue, "Q_selectivity": q_selectivity,
            "Q": Q_raw, "F": F_raw, "T": T_raw, "R": R_raw, "P": P_raw, "E": E_raw,
            **C_raw_components,
        },
        "top3_dois": [(works[i].get("doi") or "").rsplit("doi.org/", 1)[-1] for i in top3_idx],
    }


# ============================================================================
# Cohort percentile normalization + final score + tier
# ============================================================================

def percentile_rank(values: list[float], v: float) -> float:
    if not values:
        return 50.0
    n = len(values)
    below = sum(1 for x in values if x < v)
    equal = sum(1 for x in values if x == v)
    return 100.0 * (below + 0.5 * equal) / n


def assign_tiers(scores_in_bucket: list[tuple[str, float, list[str]]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for cid, S, flags in scores_in_bucket:
        if "no_verified_pubs_with_cache" in flags or "anchor_not_in_verified" in flags:
            out[cid] = "D"
    remaining = [(cid, S) for cid, S, flags in scores_in_bucket if cid not in out]
    remaining.sort(key=lambda x: x[1], reverse=True)
    n = len(remaining)
    if n == 0:
        return out
    a_cut = max(1, int(round(0.05 * n)))
    b_cut = max(a_cut + 1, int(round(0.20 * n)))
    c_cut = max(b_cut + 1, int(round(0.50 * n)))
    for i, (cid, _) in enumerate(remaining):
        if i < a_cut:
            out[cid] = "A"
        elif i < b_cut:
            out[cid] = "B"
        elif i < c_cut:
            out[cid] = "C"
        else:
            out[cid] = "D"
    return out


# ============================================================================
# Main
# ============================================================================

def resolve_venue_tiers_path(data_dir: Path) -> Path:
    """Prefer <data-dir>/venue_tiers.tsv. If absent, copy the skill's default into
    data-dir so the user has an editable per-project copy."""
    local = data_dir / "venue_tiers.tsv"
    if local.exists():
        return local
    if SKILL_VENUE_TIERS.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(SKILL_VENUE_TIERS, local)
        print(f"  copied default venue_tiers.tsv -> {local}")
        return local
    return SKILL_VENUE_TIERS  # last resort (read-only)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="./cv_data",
                    help="dir with cvs/, cache_openalex/, master_classifications.tsv")
    ap.add_argument("--llm", action="store_true", help="enable LLM rubric for Q_top3")
    ap.add_argument("--limit", type=int, default=0, help="process only N candidates (0 = all)")
    ap.add_argument("--llm-model", default="claude-haiku-4-5")
    args = ap.parse_args()

    data_dir = Path(args.data_dir).resolve()
    cv_dir = data_dir / "cvs"
    cache_dir = data_dir / "cache_openalex"
    classifications_file = data_dir / "master_classifications.tsv"
    out_tsv = data_dir / "scores.tsv"
    out_json = data_dir / "scores_detail.json"
    llm_cache_path = data_dir / "llm_rubric_cache.json"

    if not cv_dir.exists():
        print(f"ERROR: {cv_dir} not found. Run wos-author-cvs first.", file=sys.stderr)
        return 2
    if not classifications_file.exists():
        print(f"ERROR: {classifications_file} not found. Run the bucket "
              f"classification step before scoring.", file=sys.stderr)
        return 2

    venue_tiers_path = resolve_venue_tiers_path(data_dir)
    print(f"Loading venue tiers from {venue_tiers_path} ...")
    venue_tiers = load_venue_tiers(venue_tiers_path)
    global_map = venue_tiers.get("*", {})
    print(f"  {sum(len(v) for v in venue_tiers.values())} entries across {len(venue_tiers)} buckets")

    print(f"Loading classifications from {classifications_file} ...")
    classifications = load_classifications(classifications_file)
    print(f"  {len(classifications)} candidates with bucket")

    cv_files = sorted(cv_dir.glob("*.md"))
    if args.limit:
        cv_files = cv_files[: args.limit]
    print(f"Scoring {len(cv_files)} CVs ...")

    llm_client = None
    llm_cache: dict = {}
    if args.llm:
        if llm_cache_path.exists():
            try:
                llm_cache = json.loads(llm_cache_path.read_text())
            except Exception:
                llm_cache = {}
        try:
            from anthropic import Anthropic  # type: ignore
            llm_client = Anthropic()
        except ImportError:
            print("anthropic package not installed; run: pip install anthropic", file=sys.stderr)
            return 1

    raw_results: list[dict] = []
    raw_results_by_bucket: dict[str, list[dict]] = defaultdict(list)
    t0 = time.time()
    for i, mdp in enumerate(cv_files):
        cid = mdp.stem
        bucket_slug = classifications.get(cid)
        if bucket_slug is None:
            continue
        cv = parse_cv(mdp)
        primary_inst = cv.get("primary_inst")
        venue_map_bucket = venue_tiers.get(bucket_slug, {})
        res = score_candidate(
            cv, bucket_slug, venue_map_bucket, global_map, primary_inst,
            cache_dir,
            use_llm=args.llm, llm_client=llm_client, llm_model=args.llm_model,
            llm_cache=llm_cache, llm_cache_path=llm_cache_path,
        )
        res["bucket"] = bucket_slug
        raw_results.append(res)
        raw_results_by_bucket[bucket_slug].append(res)
        if (i + 1) % 100 == 0:
            elapsed = time.time() - t0
            print(f"  {i+1}/{len(cv_files)}  ({elapsed:.0f}s)")

    print("Within-bucket normalization ...")
    components = ["Q", "F", "T", "R", "P", "E", "C_inst", "C_country", "C_external"]
    for bucket_slug, members in raw_results_by_bucket.items():
        for comp in components:
            vals = [m["raw"][comp] for m in members]
            for m in members:
                m.setdefault("norm", {})[comp] = percentile_rank(vals, m["raw"][comp])
        for m in members:
            m["norm"]["C"] = (
                0.4 * m["norm"]["C_inst"]
                + 0.3 * m["norm"]["C_country"]
                + 0.3 * m["norm"]["C_external"]
            )

    print("Composing final score and tiers ...")
    for m in raw_results:
        m["S"] = (
            WEIGHTS["Q"] * m["norm"]["Q"]
            + WEIGHTS["F"] * m["norm"]["F"]
            + WEIGHTS["C"] * m["norm"]["C"]
            + WEIGHTS["T"] * m["norm"]["T"]
            + WEIGHTS["R"] * m["norm"]["R"]
            + WEIGHTS["P"] * m["norm"]["P"]
            + WEIGHTS["E"] * m["norm"]["E"]
        )

    for bucket_slug, members in raw_results_by_bucket.items():
        tiers = assign_tiers([(m["id"], m["S"], m["flags"]) for m in members])
        for m in members:
            m["tier"] = tiers.get(m["id"], "D")

    print(f"Writing {out_tsv}")
    with out_tsv.open("w") as f:
        f.write("\t".join([
            "id", "bucket", "tier", "S",
            "Q_norm", "F_norm", "C_norm", "T_norm", "R_norm",
            "Q_raw", "F_raw", "C_inst_raw", "C_country_raw", "C_external_raw",
            "Q_top3_raw", "Q_venue_raw", "Q_selectivity_raw",
            "n_works", "missing_works", "flags", "top3_dois"
        ]) + "\n")
        for m in sorted(raw_results, key=lambda x: (x["bucket"], -x["S"])):
            row = [
                m["id"], m["bucket"], m["tier"], f"{m['S']:.2f}",
                f"{m['norm']['Q']:.2f}", f"{m['norm']['F']:.2f}",
                f"{m['norm']['C']:.2f}", f"{m['norm']['T']:.2f}", f"{m['norm']['R']:.2f}",
                f"{m['raw']['Q']:.2f}", f"{m['raw']['F']:.2f}",
                f"{m['raw']['C_inst']:.3f}", f"{m['raw']['C_country']:.3f}", f"{m['raw']['C_external']:.2f}",
                f"{m['raw']['Q_top3']:.2f}", f"{m['raw']['Q_venue']:.2f}", f"{m['raw']['Q_selectivity']:.2f}",
                str(m["n_works_loaded"]), str(m["missing_works"]),
                ";".join(m["flags"]),
                ";".join(m["top3_dois"]),
            ]
            f.write("\t".join(row) + "\n")

    print(f"Writing {out_json}")
    with out_json.open("w") as f:
        json.dump(raw_results, f, indent=2)

    by_tier: dict[str, int] = defaultdict(int)
    for m in raw_results:
        by_tier[m["tier"]] += 1
    print("Tier distribution:")
    for t in ("A", "B", "C", "D"):
        print(f"  {t}: {by_tier.get(t, 0)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
