"""Capability-test scoring engine (Gate 4).

Implements the design consultant's Phase 3 design (the Phase 3 design document) Q1-Q5
exactly, following the buildout guide section "Offline scoring and
reporting". Standard library only. Deterministic: the same locked release +
run inputs produce byte-identical scores.json.

CLI:
    python -m src.score --release <release_dir> --run <run_dir> --out <scores.json>
        Score one sitting. Optional: --model-check also runs the grid
        miss-rate audit and embeds its maxima in scores.json.
    python -m src.score --release <release_dir> --release-check --out-dir <dir>
        Write attainable.json, screen-feasibility.json and model-check.json
        for the release (no run needed).
    python -m src.score --release <release_dir> --run <run_dir> \
            --scorer-packet <scorer_id> --out <packet.json>
        Build one blind scorer's packet for the run (OD-13): anonymized
        responses + prompts + frozen rubric only.
    python -m src.score --lock-marks <marks.json> --scorer-id <id> --out <locked.json>
        Wrap a bare {"marks": {...}} file in a verified marks lock.

Release directory contract (hashes verified against manifest.json):
    manifest.json       {"version", "form_id", "purpose", "files": {name: sha256}}
    presentation.json   committed presentation (see src/presenter.py docstring)
    scoring-inputs.json keys, rubric components and judge probability tables:
        {"form_id": ...,
         "domains": {"D1": {"title": ..., "facet": ...,
                            "r3_descriptor": ...,
                            "items": {"<item_id>": {
                                "kind": "binary" | "two_part",
                                "key": {"correct_index": int}        (single-select),
                                "components": [{"id": "key"|"A"|"B",
                                                "observable_result": str,
                                                "practice_action": str}],
                                "judges": [{"judge_id": str, "family": str,
                                            "rows": [5 anchor rows]}]}}}}}
        A binary anchor row is {"p2": int percent}; a two-part row is
        {"p0": int, "p1": int, "p2": int} with p0+p1+p2 = 100.

Run directory contract:
    run-meta.json       {"sitting_id", "closed": true, "device",
                         "assumptions_endorsed": true | null (absent, null
                         or false = not endorsed; only an explicit true
                         counts — R-2),
                         "invalid_domains": {"D7": "reason"}}
    responses.json      {"responses": [{"item_id", "status":
                            "answered"|"idk"|"missing"|"invalid",
                            "answer": {"selected_index": int} |
                                      {"text": str} |
                                      {"fields": {"A": str, "B": str}}}]}
    marks-a.json / marks-b.json   {"scorer_id": str,
                                   "marks": {"<item_id>": "0"|"2"|"00"|"01"|"10"|"11"},
                                   "lock": {"locked": true,
                                            "sha256": <SHA-256 of the canonical
                                                       marks payload>,
                                            "locked_at": <ISO timestamp>}}
                                   A present marks file without a valid lock
                                   (locked flag, payload hash, timestamp,
                                   scorer id) is refused with ScoreError
                                   (OD-13 / Phase 6 A-5). A constructed item
                                   with fewer than two marks blocks its
                                   domain; it never resolves on one mark.
    adjudications.json  {"adjudications": {"<item_id>": {"pattern": "<pattern>",
                                   "rubric_citation": str,
                                   "adjudicator": str}}}
                                   The adjudicated pattern must be one of the
                                   two scorers' patterns for the item; any
                                   other pattern is an invented resolution of
                                   a rubric ambiguity and blocks the item.
    confidence.json     {"ratings": {"<item_id>": 0|25|50|75|100|null}}
    events.jsonl        optional administration events, one JSON object/line

All arithmetic on placements, interval endpoints and decision comparisons is
exact (fractions.Fraction / integer convolution with denominator 100000 per
item, per the buildout guide). Fractions are serialised in scores.json as "p/q".
"""

import argparse
import hashlib
import json
import sys
from fractions import Fraction
from pathlib import Path

# ---------------------------------------------------------------- constants

ANCHOR_H = [100, 300, 500, 750, 1000]          # anchor coordinates x100
ANCHORS = [Fraction(h, 100) for h in ANCHOR_H]
GRID_N = 901                                    # grid points 1.00 .. 10.00
DEN = 100000                                    # exact per-item denominator
STEP = Fraction(1)                              # Q1 smallest reportable step

ALPHA_DISPLAY = Fraction(5, 100)                # I(T, .05)
ALPHA_COMPOSITE = Fraction(5, 100) / 9          # I(T, .05/9)
ALPHA_DECISION = Fraction(25, 1000) / 9         # I(T, .025/9)
ALPHA_PROBE = Fraction(25, 1000)                # I(T*, .025)

EXPECTATION = ("NO RELIABLE WEAKEST is the expected outcome of this short "
               "test. You can still leave with a task to practise. A fresh "
               "probe can check whether the difficulty repeats.")
FAMILY_NOTE = ("Family-wise false-flag bound for this diagnostic episode: "
               "\u22645% under the committed item-response assumptions. Battery "
               "screen budget 2.5%; one fresh confirmation probe budget 2.5%. "
               "The achieved real-world rate is unknown. Practice suggestions "
               "carry no error-rate claim.")
UNKNOWN_RATE_NOTE = "False-flag rate unknown; descriptive results only"
CLAIM_BOUNDARY = ("the audit shows that, if responses follow each judge's "
                  "filed item tables with items independent given s, the "
                  "implemented intervals cover at the stated \u03b1. It says "
                  "nothing about the achieved real-world false-flag rate, "
                  "item dependence, or any judge's miscalibration.")
NON_UNITARY_NOTE = ("NON-UNITARY \u2014 observed scores span at least 3.0 "
                    "criterion points; read the domain profile first.")
ABOVE_LADDER = "ABOVE THE LADDER \u2014 all five sampled tasks earned full credit."
HIGHEST_DIFFICULTY = ("The highest difficulty resolved was R5. Performance "
                      "beyond it is unmeasured.")
SCREEN_POSITIVE = "SCREEN-POSITIVE FOR RELATIVE WEAKEST \u2014 fresh probe required."
NO_RELIABLE_WEAKEST = "NO RELIABLE WEAKEST."
WEAKEST_UNAVAILABLE = "WEAKEST COMPARISON UNAVAILABLE"
FEASIBILITY_MESSAGE = ("This form can nominate practice targets but cannot "
                       "resolve a unique weakest domain")
HONOUR_FOOTER = ("self-administered under an honour protocol; no technical "
                 "barrier to assistance existed")
NOT_MEASURED = [
    {"domain": "D4", "title": "Spatial", "status": "not measured in v1"},
    {"domain": "D5", "title": "Working Memory", "status": "not measured in v1"},
]
DOMAIN_ORDER = ["D1", "D2", "D3", "D6", "D7", "D8", "D10", "D11", "D12"]
RUNG_ORDER = ["R1", "R2", "R3", "R4", "R5"]

# Mark vocabulary (OD-13 / Phase 6 A-5): binary items take "0"|"2" (ticks),
# two-part items take one credit pair "00"|"01"|"10"|"11". Anything else is
# refused, never coerced by int() arithmetic.
MARK_VOCABULARY = ("0", "2", "00", "01", "10", "11")
BINARY_PATTERNS = ("0", "2")
TWO_PART_PATTERNS = ("00", "01", "10", "11")


class ScoreError(Exception):
    """Fatal scoring/verification failure (fail closed)."""


def frac_str(fr):
    """Serialise a Fraction deterministically as 'p/q' (or 'p' if integral)."""
    fr = Fraction(fr)
    if fr.denominator == 1:
        return str(fr.numerator)
    return "%d/%d" % (fr.numerator, fr.denominator)


def parse_frac(text):
    return Fraction(text)


def domain_num(domain_id):
    return int(domain_id[1:])


# ------------------------------------------------------- release loading

def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def load_release(release_dir):
    """Load and hash-verify a release directory. Raises ScoreError."""
    release_dir = Path(release_dir)
    manifest_path = release_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ScoreError("release verification failed: manifest.json missing")
    manifest_bytes = manifest_path.read_bytes()
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except Exception as exc:
        raise ScoreError("release verification failed: manifest.json unreadable: %s" % exc)
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ScoreError("release verification failed: manifest lists no files")
    loaded = {}
    for name, expected in sorted(files.items()):
        path = release_dir / name
        if not path.is_file():
            raise ScoreError("release verification failed: %s missing" % name)
        data = path.read_bytes()
        actual = _sha256_bytes(data)
        if actual != expected:
            raise ScoreError(
                "release verification failed: %s hash mismatch (manifest %s, actual %s)"
                % (name, expected, actual))
        loaded[name] = data
    for required in ("presentation.json", "scoring-inputs.json"):
        if required not in loaded:
            raise ScoreError("release verification failed: %s not in manifest" % required)
    try:
        presentation = json.loads(loaded["presentation.json"].decode("utf-8"))
        scoring_inputs = json.loads(loaded["scoring-inputs.json"].decode("utf-8"))
    except Exception as exc:
        raise ScoreError("release verification failed: release JSON unreadable: %s" % exc)
    if presentation.get("form_id") != manifest.get("form_id"):
        raise ScoreError("release verification failed: presentation form_id mismatch")
    if scoring_inputs.get("form_id") != manifest.get("form_id"):
        raise ScoreError("release verification failed: scoring-inputs form_id mismatch")
    return {
        "dir": release_dir,
        "manifest": manifest,
        "manifest_sha256": _sha256_bytes(manifest_bytes),
        "file_hashes": dict(files),
        "presentation": presentation,
        "scoring_inputs": scoring_inputs,
        "purpose": manifest.get("purpose", "battery"),
        "form_id": manifest.get("form_id"),
        "version": manifest.get("version"),
    }


# ------------------------------------------------------- judge tables

def _row_cumulatives(kind, row):
    """Return (q1_percent, q2_percent) as Fractions for one anchor row."""
    if kind == "binary":
        p2 = row["p2"]
        return Fraction(p2), Fraction(p2)
    p1 = row["p1"]
    p2 = row["p2"]
    return Fraction(p1 + p2), Fraction(p2)


def validate_item_tables(item_id, rung, item, panel_exceptions=None):
    """Gate-3 checks (the design consultant Q2 section 3) for one item's judge tables.

    panel_exceptions, when supplied, is the set of item IDs listed in the
    release's top-level panel_exceptions; a two-judge item must be in it
    (the independent reviewer G-2 cross-check). None means no cross-check (direct unit use)."""
    kind = item.get("kind")
    if kind not in ("binary", "two_part"):
        raise ScoreError("item %s: kind must be binary or two_part" % item_id)
    judges = item.get("judges")
    if not isinstance(judges, list) or not 2 <= len(judges) <= 3:
        raise ScoreError(
            "item %s: three judges required (two only under a recorded "
            "panel exception, e.g. an adjudicated standing REJECT)" % item_id)
    if len(judges) == 2 and not item.get("panel_exception"):
        raise ScoreError(
            "item %s: a two-judge panel is accepted only under a recorded "
            "panel exception; this item carries no panel_exception field"
            % item_id)
    if len(judges) == 2 and panel_exceptions is not None \
            and item_id not in panel_exceptions:
        raise ScoreError(
            "item %s: two-judge panel exception is not listed in the "
            "release's top-level panel_exceptions" % item_id)
    for judge in judges:
        rows = judge.get("rows")
        if not isinstance(rows, list) or len(rows) != 5:
            raise ScoreError("item %s judge %s: five anchor rows required"
                             % (item_id, judge.get("judge_id")))
        prev_q1 = prev_q2 = None
        for idx, row in enumerate(rows):
            if kind == "binary":
                p2 = row.get("p2")
                if not isinstance(p2, int) or not 0 <= p2 <= 100:
                    raise ScoreError("item %s judge %s anchor %d: p2 must be an integer percent"
                                     % (item_id, judge.get("judge_id"), idx))
            else:
                vals = [row.get(k) for k in ("p0", "p1", "p2")]
                if any(not isinstance(v, int) or v < 0 or v > 100 for v in vals):
                    raise ScoreError("item %s judge %s anchor %d: p0/p1/p2 must be integer percents"
                                     % (item_id, judge.get("judge_id"), idx))
                if sum(vals) != 100:
                    raise ScoreError("item %s judge %s anchor %d: p0+p1+p2 must sum to 100"
                                     % (item_id, judge.get("judge_id"), idx))
            q1, q2 = _row_cumulatives(kind, row)
            if prev_q1 is not None and (q1 < prev_q1 or q2 < prev_q2):
                raise ScoreError("item %s judge %s: cumulatives must be nondecreasing across anchors"
                                 % (item_id, judge.get("judge_id")))
            prev_q1, prev_q2 = q1, q2
            if rung == "R3":
                if idx == 1 and not q2 < 75:
                    raise ScoreError("item %s judge %s: R3 full credit at anchor 3 must be < 75%%"
                                     % (item_id, judge.get("judge_id")))
                if idx == 2 and not q2 >= 75:
                    raise ScoreError("item %s judge %s: R3 full credit at anchor 5 must be >= 75%%"
                                     % (item_id, judge.get("judge_id")))


def anchor_totals(items):
    """Panel-mean expected form totals at the five anchors (Fractions).

    items: list of item dicts (scoring-inputs form). Also validates tables.
    """
    totals = [Fraction(0)] * 5
    for item in items:
        n_judges = len(item["judges"])
        for judge in item["judges"]:
            for idx, row in enumerate(judge["rows"]):
                q1, q2 = _row_cumulatives(item["kind"], row)
                # panel mean over the judges present for this item,
                # percent -> probability (expected ticks = (q1 + q2) / 100)
                totals[idx] += (q1 + q2) / (100 * n_judges)
    return totals


def place_total(totals, total):
    """Invert the panel-mean expected-total curve (the design consultant Q2 section 4).

    Returns (placement Fraction, clip) with clip in {None, 'low', 'high'}.
    """
    total = Fraction(total)
    if total <= totals[0]:
        return ANCHORS[0], "low"
    if total >= totals[4]:
        return ANCHORS[4], "high"
    for seg in range(4):
        lo_m, hi_m = totals[seg], totals[seg + 1]
        if lo_m <= total <= hi_m:
            span = hi_m - lo_m
            offset = (total - lo_m) * (ANCHORS[seg + 1] - ANCHORS[seg]) / span
            return ANCHORS[seg] + offset, None
    raise ScoreError("placement inversion failed")  # unreachable if totals increase


def item_masses(kind, q1_den, q2_den):
    """Integer masses (m0, m1, m2) over DEN from cumulatives over DEN."""
    return (DEN - q1_den, q1_den - q2_den, q2_den)


def convolve(masses_list):
    """Convolve per-item integer mass triples. Returns integer counts list."""
    counts = [1]
    for m0, m1, m2 in masses_list:
        nxt = [0] * (len(counts) + 2)
        for t, c in enumerate(counts):
            if c:
                nxt[t] += c * m0
                nxt[t + 1] += c * m1
                nxt[t + 2] += c * m2
        counts = nxt
    return counts


def cumulatives_at(kind, rows, grid_h):
    """One judge's (q1, q2) at grid point grid_h (hundredths), as integers
    over DEN. Exact: anchor percents x interpolation over segments of 200 or
    250 hundredths, and 1000/segment is integral (the site builder's denominator note)."""
    if grid_h <= ANCHOR_H[0]:
        seg, off = 0, 0
    elif grid_h >= ANCHOR_H[4]:
        seg, off = 3, ANCHOR_H[4] - ANCHOR_H[3]
    else:
        seg = 0
        while not (ANCHOR_H[seg] <= grid_h <= ANCHOR_H[seg + 1]):
            seg += 1
        off = grid_h - ANCHOR_H[seg]
    seg_len = ANCHOR_H[seg + 1] - ANCHOR_H[seg]
    factor = 1000 // seg_len  # 5 or 4, exact
    out = []
    for which in ("q1", "q2"):
        pct_lo = _row_cumulatives(kind, rows[seg])[0 if which == "q1" else 1]
        pct_hi = _row_cumulatives(kind, rows[seg + 1])[0 if which == "q1" else 1]
        val = int(pct_lo) * 1000 + (int(pct_hi) - int(pct_lo)) * factor * off
        out.append(val)
    return out[0], out[1]


# ------------------------------------------------------- domain model

class DomainModel:
    """All Q2 computations for one judged form (one domain's item set)."""

    def __init__(self, domain_id, items, panel_exceptions=None):
        """items: list of dicts with item_id, rung, kind, judges (validated).
        panel_exceptions: optional set of item IDs from the release's
        top-level panel_exceptions, cross-checked for two-judge items."""
        self.domain_id = domain_id
        self.items = items
        self.n_items = len(items)
        self.max_total = 2 * self.n_items
        for item in items:
            validate_item_tables(item["item_id"], item["rung"], item["raw"],
                                 panel_exceptions)
        self.totals_at_anchors = anchor_totals([it["raw"] for it in items])
        for a, b in zip(self.totals_at_anchors, self.totals_at_anchors[1:]):
            if not b > a:
                raise ScoreError(
                    "domain %s: panel-mean expected totals must be strictly increasing"
                    % domain_id)
        self._env = None       # (low_counts, high_counts) per grid point
        self._judge_counts = None

    # -- attainable totals and placements
    def attainable_totals(self):
        totals = {0}
        for item in self.items:
            step = {0, 2} if item["kind"] == "binary" else {0, 1, 2}
            totals = {t + s for t in totals for s in step}
        return sorted(totals)

    def placement(self, total):
        return place_total(self.totals_at_anchors, total)

    # -- envelope distributions at every grid point (integer counts)
    def _envelope_counts(self):
        if self._env is not None:
            return self._env
        low_counts, high_counts = [], []
        for gi in range(GRID_N):
            g = 100 + gi
            low_masses, high_masses = [], []
            for item in self.items:
                q1s, q2s = [], []
                for judge in item["raw"]["judges"]:
                    q1, q2 = cumulatives_at(item["kind"], judge["rows"], g)
                    q1s.append(q1)
                    q2s.append(q2)
                low_masses.append(item_masses(item["kind"], min(q1s), min(q2s)))
                high_masses.append(item_masses(item["kind"], max(q1s), max(q2s)))
            low_counts.append(convolve(low_masses))
            high_counts.append(convolve(high_masses))
        self._env = (low_counts, high_counts)
        return self._env

    def interval(self, total, alpha):
        """I(T, alpha) per the design consultant Q2 section 6 / the buildout guide, section 3.

        Returns (lo Fraction, hi Fraction, conflict bool). The interval spans
        all retained cells and the clipped point placement; [1, 10] with
        conflict=True when no cell survives.
        """
        alpha = Fraction(alpha)
        low_counts, high_counts = self._envelope_counts()
        den_n = DEN ** self.n_items
        a_num, a_den = alpha.numerator, alpha.denominator
        # threshold: S / den_n >= alpha/2  <=>  2*a_den*S >= a_num*den_n
        threshold_rhs = a_num * den_n
        retained_lo = None
        retained_hi = None
        for cell in range(GRID_N - 1):
            low = low_counts[cell]
            high = high_counts[cell + 1]
            low_cum = sum(low[: total + 1])
            if 2 * a_den * low_cum < threshold_rhs:
                continue
            high_tail = sum(high[total:])
            if 2 * a_den * high_tail < threshold_rhs:
                continue
            left = Fraction(100 + cell, 100)
            right = Fraction(101 + cell, 100)
            if retained_lo is None:
                retained_lo = left
            retained_hi = right
        point, _clip = self.placement(total)
        if retained_lo is None:
            return Fraction(1), Fraction(10), True
        lo = min(retained_lo, point)
        hi = max(retained_hi, point)
        return lo, hi, False

    def intervals_for_all(self, alphas):
        """{alpha: {total: (lo, hi, conflict)}} for every attainable total."""
        out = {}
        for alpha in alphas:
            per_total = {}
            for total in self.attainable_totals():
                per_total[total] = self.interval(total, alpha)
            out[alpha] = per_total
        return out

    # -- per-judge distributions (for the grid miss-rate audit)
    def _judge_point_counts(self, judge_id, gi):
        g = 100 + gi
        masses = []
        for item in self.items:
            judges = item["raw"]["judges"]
            judge = next((j for j in judges if j["judge_id"] == judge_id), None)
            if judge is not None:
                q1, q2 = cumulatives_at(item["kind"], judge["rows"], g)
                masses.append(item_masses(item["kind"], q1, q2))
                continue
            # Panel exception: this judge filed no table for this item
            # (adjudicated standing REJECT). The audit substitutes the
            # item's panel-mean masses for the missing judge, rounded by
            # largest remainder so the masses still sum to DEN exactly.
            per_judge = []
            for other in judges:
                oq1, oq2 = cumulatives_at(item["kind"], other["rows"], g)
                per_judge.append(item_masses(item["kind"], oq1, oq2))
            n = len(per_judge)
            means = [Fraction(sum(m[k] for m in per_judge), n) for k in range(3)]
            floors = [int(m) for m in means]
            remainder = DEN - sum(floors)
            order = sorted(range(3), key=lambda k: (-(means[k] - floors[k]), k))
            for k in order[:remainder]:
                floors[k] += 1
            masses.append(tuple(floors))
        return convolve(masses)

    def grid_audit(self, alphas):
        """the design consultant acceptance audit: for each judge, at every grid point, the
        mass of totals whose returned I(T, alpha) excludes that point.
        Returns {judge_id: {alpha_str: {"max_miss": Fraction,
        "at_coordinate": Fraction}}}. Exact integer comparisons are used
        against alpha + 1e-10 by the caller."""
        intervals = {alpha: {t: self.interval(t, alpha)
                             for t in self.attainable_totals()}
                     for alpha in alphas}
        den_n = DEN ** self.n_items
        results = {}
        judge_ids = []
        for item in self.items:
            for j in item["raw"]["judges"]:
                if j["judge_id"] not in judge_ids:
                    judge_ids.append(j["judge_id"])
        totals = self.attainable_totals()
        for judge_id in judge_ids:
            worst = {alpha: Fraction(0) for alpha in alphas}
            worst_at = {alpha: Fraction(1) for alpha in alphas}
            for gi in range(GRID_N):
                s = Fraction(100 + gi, 100)
                counts = self._judge_point_counts(judge_id, gi)
                for alpha in alphas:
                    miss = 0
                    for total in totals:
                        lo, hi, _c = intervals[alpha][total]
                        if s < lo or s > hi:
                            miss += counts[total]
                    rate = Fraction(miss, den_n)
                    if rate > worst[alpha]:
                        worst[alpha] = rate
                        worst_at[alpha] = s
            results[judge_id] = {
                frac_str(alpha): {"max_miss": worst[alpha], "at": worst_at[alpha]}
                for alpha in alphas
            }
        return results


def build_domain_models(release):
    """Assemble DomainModels from a loaded release, in presentation order."""
    scoring = release["scoring_inputs"]
    presentation = release["presentation"]
    exception_ids = {e.get("item_id")
                     for e in scoring.get("panel_exceptions", [])
                     if isinstance(e, dict) and e.get("item_id")}
    models = {}
    order = []
    for dom in presentation["domains"]:
        domain_id = dom["domain"]
        order.append(domain_id)
        sdom = scoring["domains"].get(domain_id)
        if sdom is None:
            raise ScoreError("scoring-inputs missing domain %s" % domain_id)
        items = []
        for pit in dom["items"]:
            item_id = pit["item_id"]
            raw = sdom["items"].get(item_id)
            if raw is None:
                raise ScoreError("scoring-inputs missing item %s" % item_id)
            items.append({
                "item_id": item_id,
                "rung": pit["rung"],
                "kind": raw["kind"],
                "facet": pit.get("facet", sdom.get("facet", "")),
                "raw": raw,
            })
        models[domain_id] = DomainModel(domain_id, items,
                                        panel_exceptions=exception_ids)
    return models, order


# ------------------------------------------------------- Q1 decisions

def screen_from_bounds(bounds):
    """bounds: {domain: (L, U)} decision bounds (Fractions), complete profile.
    Returns (screen_positive_domain or None). At most one domain can satisfy
    the inequality; enforced defensively."""
    winners = []
    for d, (_l_d, u_d) in bounds.items():
        m_d = min(l_j for j, (l_j, _u) in bounds.items() if j != d)
        if u_d + STEP <= m_d:
            winners.append(d)
    if len(winners) > 1:
        raise ScoreError("screen arithmetic produced two winners (impossible)")
    return winners[0] if winners else None


def probe_decisions(battery_bounds_d, peer_min_lower, probe_bounds_d, *,
                    domain, r3_descriptor, eligible, eligibility_note=""):
    """Q1 confirmation tests for the selected domain. Pure arithmetic.

    battery_bounds_d / probe_bounds_d: (L, U) Fractions for domain d.
    peer_min_lower: frozen M_d from the battery. Returns a dict of labels.
    Ineligible probes (exposed, coached, second attempt, late,
    assumption-failed) never confirm."""
    l_d, u_d = battery_bounds_d
    l_s, u_s = probe_bounds_d
    out = {
        "domain": domain,
        "eligible": bool(eligible),
        "eligibility_note": eligibility_note,
        "relative_confirmed": False,
        "criterion_gap_confirmed": False,
        "labels": [],
    }
    if not eligible:
        return out
    if u_s + STEP <= peer_min_lower:
        out["relative_confirmed"] = True
        label = ("CONFIRMED RELATIVE WEAKEST on these nine task ladders "
                 "\u2014 %s." % domain)
        if l_d >= 5 and l_s >= 5:
            label += " relative least-strength; mid-level standard met."
            out["least_strength_clause"] = True
        out["labels"].append(label)
    if u_d < 5 and u_s < 5:
        out["criterion_gap_confirmed"] = True
        out["labels"].append(
            "CONFIRMED BELOW THE MID-LEVEL STANDARD \u2014 %s: %s."
            % (domain, r3_descriptor))
    return out


def descriptor_band(placement):
    """Q5: highest anchor at or below the unrounded placement."""
    if placement >= 10:
        return "R5"
    if placement >= Fraction(15, 2):
        return "R4"
    if placement >= 5:
        return "R3"
    if placement >= 3:
        return "R2"
    return "R1"


def ceiling_status(total, r5_ticks, clip, n_items):
    """Q4 ceiling precedence. Returns (label or None, detail)."""
    if total == 2 * n_items:
        return ABOVE_LADDER, HIGHEST_DIFFICULTY
    if (r5_ticks == 2 and total >= 8) or clip == "high":
        return ("UPPER LIMIT IN VIEW \u2014 %d/%d ticks." % (total, 2 * n_items)), None
    return None, None


# ------------------------------------------------------- run ingest

def _load_json_file(path, required=True):
    path = Path(path)
    if not path.is_file():
        if required:
            raise ScoreError("run verification failed: %s missing" % path.name)
        return None
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except Exception as exc:
        raise ScoreError("run verification failed: %s unreadable: %s" % (path.name, exc))


def marks_payload_hash(marks):
    """SHA-256 of the canonical marks payload (the lock's committed hash)."""
    payload = json.dumps(marks, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return _sha256_bytes(payload)


def make_marks_file(marks, scorer_id, locked_at=None):
    """Wrap a marks dict in a lock record (OD-13 / Phase 6 A-5 F1).

    The lock commits the scorer to the exact marks payload before any
    comparison: locked flag, payload hash, timestamp, scorer identity."""
    if locked_at is None:
        from datetime import datetime, timezone
        locked_at = datetime.now(timezone.utc).isoformat()
    return {"scorer_id": scorer_id, "marks": dict(marks),
            "lock": {"locked": True, "sha256": marks_payload_hash(marks),
                     "locked_at": locked_at}}


def _verify_marks_file(obj, name):
    """Verify one marks file's lock; returns (marks, lock_info).

    Raises ScoreError on any lock defect: no lock record, locked flag not
    true, payload hash mismatch, missing timestamp or missing scorer id."""
    if not isinstance(obj, dict) or not isinstance(obj.get("marks"), dict):
        raise ScoreError(
            "run verification failed: %s is not a marks file with a marks "
            "object" % name)
    marks = obj["marks"]
    lock = obj.get("lock")
    if not isinstance(lock, dict) or lock.get("locked") is not True:
        raise ScoreError(
            "run verification failed: %s carries no valid marks lock "
            "(a present marks file must be locked before comparison)" % name)
    if lock.get("sha256") != marks_payload_hash(marks):
        raise ScoreError(
            "run verification failed: %s marks lock hash mismatch "
            "(marks changed after locking)" % name)
    locked_at = lock.get("locked_at")
    if not isinstance(locked_at, str) or not locked_at:
        raise ScoreError(
            "run verification failed: %s marks lock has no timestamp" % name)
    scorer_id = obj.get("scorer_id")
    if not isinstance(scorer_id, str) or not scorer_id:
        raise ScoreError(
            "run verification failed: %s marks lock has no scorer id" % name)
    return marks, {"scorer_id": scorer_id, "locked_at": locked_at,
                   "sha256": lock["sha256"]}


def _verify_adjudication_record(item_id, rec):
    """Validate one adjudication record's shape (Phase 6 A-5 F3): the
    record must carry the pattern, a rubric citation and the adjudicator's
    identity, so the citation requirement is checkable in the record."""
    if not isinstance(rec, dict):
        raise ScoreError(
            "run verification failed: adjudication for %s must be a record "
            "carrying pattern, rubric_citation and adjudicator" % item_id)
    pattern = rec.get("pattern")
    if not isinstance(pattern, str) or pattern not in MARK_VOCABULARY:
        raise ScoreError(
            "run verification failed: adjudication pattern for %s is not "
            "in the mark vocabulary" % item_id)
    citation = rec.get("rubric_citation")
    if not isinstance(citation, str) or not citation.strip():
        raise ScoreError(
            "run verification failed: adjudication for %s carries no "
            "rubric citation" % item_id)
    adjudicator = rec.get("adjudicator")
    if not isinstance(adjudicator, str) or not adjudicator.strip():
        raise ScoreError(
            "run verification failed: adjudication for %s carries no "
            "adjudicator identity" % item_id)
    return {"pattern": pattern, "rubric_citation": citation,
            "adjudicator": adjudicator}


def load_run(run_dir):
    run_dir = Path(run_dir)
    meta = _load_json_file(run_dir / "run-meta.json")
    if not meta.get("closed"):
        raise ScoreError("run verification failed: sitting is not closed")
    responses = _load_json_file(run_dir / "responses.json")
    marks_a_raw = _load_json_file(run_dir / "marks-a.json", required=False)
    marks_b_raw = _load_json_file(run_dir / "marks-b.json", required=False)
    if marks_a_raw is None:
        marks_a, marks_a_lock = {}, None
    else:
        marks_a, marks_a_lock = _verify_marks_file(marks_a_raw, "marks-a.json")
    if marks_b_raw is None:
        marks_b, marks_b_lock = {}, None
    else:
        marks_b, marks_b_lock = _verify_marks_file(marks_b_raw, "marks-b.json")
    adjud = _load_json_file(run_dir / "adjudications.json", required=False)
    adjudications = {}
    for item_id, rec in ((adjud or {}).get("adjudications", {})).items():
        adjudications[item_id] = _verify_adjudication_record(item_id, rec)
    confidence = _load_json_file(run_dir / "confidence.json", required=False)
    events = []
    events_path = run_dir / "events.jsonl"
    if events_path.is_file():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return {
        "dir": run_dir,
        "meta": meta,
        "responses": {r["item_id"]: r for r in responses.get("responses", [])},
        "marks_a": marks_a,
        "marks_b": marks_b,
        "marks_a_lock": marks_a_lock,
        "marks_b_lock": marks_b_lock,
        "adjudications": adjudications,
        "ratings": (confidence or {}).get("ratings", {}),
        "events": events,
    }


def build_scorer_packet(release, run, scorer_id):
    """Construct one blind scorer's packet (OD-13 / Phase 6 A-5 F1).

    For every constructed-response item answered in the run: the response
    (anonymized), its stimulus and prompt, and the frozen rubric material
    from scoring-inputs (rubric text, short-key spec, components,
    exemplars). The packet carries no sitting_id, no device, no
    confidence ratings, no marks (neither scorer's), no judge tables and
    no prediction material. Items follow the committed presentation
    order."""
    presentation = release["presentation"]
    scoring = release["scoring_inputs"]
    entries = []
    for pres_domain in presentation["domains"]:
        domain_id = pres_domain["domain"]
        s_items = scoring["domains"][domain_id]["items"]
        for pit in pres_domain["items"]:
            if pit["control"]["type"] == "single_select":
                continue
            resp = run["responses"].get(pit["item_id"])
            if resp is None or resp.get("status") != "answered":
                continue
            raw = s_items[pit["item_id"]]
            rubric = {}
            if raw.get("rubric") is not None:
                rubric["rubric"] = raw["rubric"]
            key = raw.get("key") or {}
            if key.get("key_spec") is not None:
                rubric["key_spec"] = key["key_spec"]
            if raw.get("components"):
                rubric["components"] = raw["components"]
            if raw.get("exemplars"):
                rubric["exemplars"] = raw["exemplars"]
            entries.append({
                "item_id": pit["item_id"],
                "domain": domain_id,
                "rung": pit["rung"],
                "stimulus": pit["stimulus"],
                "prompt": pit["prompt"],
                "aid": pit.get("aid"),
                "response": resp.get("answer"),
                "rubric": rubric,
            })
    return {"format": "scorer-packet-v1", "scorer_id": scorer_id,
            "form_id": release["form_id"], "items": entries}


def validate_pattern(kind, pattern, where="pattern"):
    """Vocabulary validation (Phase 6 A-5 F3): a mark or adjudication
    pattern must be in the documented vocabulary and applicable to the
    item's format; anything else is refused with ScoreError."""
    if not isinstance(pattern, str) or pattern not in MARK_VOCABULARY:
        raise ScoreError(
            "%s %r is not in the mark vocabulary {0, 2, 00, 01, 10, 11}"
            % (where, pattern))
    if kind == "binary" and pattern not in BINARY_PATTERNS:
        raise ScoreError(
            "%s %r is not a binary-item pattern (0 or 2)" % (where, pattern))
    if kind == "two_part" and pattern not in TWO_PART_PATTERNS:
        raise ScoreError(
            "%s %r is not a two-part pattern (00, 01, 10 or 11)"
            % (where, pattern))
    return pattern


def pattern_ticks(kind, pattern):
    validate_pattern(kind, pattern)
    if kind == "binary":
        return int(pattern)
    return int(pattern[0]) + int(pattern[1])


def resolve_domain_evidence(domain_id, model, pres_domain, run):
    """Resolve credit patterns for one domain.

    Returns (rows, status, note, agreement_rows) where rows are evidence
    dicts, status in {"valid", "incomplete", "blocked", "invalid"} and
    agreement_rows are (item_id, rung, pattern_a, pattern_b) for
    double-scored constructed items."""
    scoring_items = {it["item_id"]: it for it in model.items}
    rows = []
    agreement_rows = []
    adjudication_count = 0
    status = "valid"
    note = ""
    invalid_domains = run["meta"].get("invalid_domains", {})
    domain_invalid = domain_id in invalid_domains
    for pit in pres_domain["items"]:
        item_id = pit["item_id"]
        item = scoring_items[item_id]
        raw = item["raw"]
        resp = run["responses"].get(item_id)
        row = {
            "domain": domain_id,
            "item_id": item_id,
            "rung": pit["rung"],
            "facet": pit.get("facet", ""),
            "max_ticks": 2,
            "credit_pattern": None,
            "ticks": None,
            "validity": "missing",
            "note": "",
        }
        if domain_invalid:
            row["validity"] = "invalid"
            row["note"] = "domain invalidated: %s" % invalid_domains[domain_id]
            rows.append(row)
            continue
        if resp is None or resp.get("status") in (None, "missing"):
            row["note"] = "unpresented or unfinished"
            rows.append(row)
            continue
        if resp.get("status") == "invalid":
            row["validity"] = "invalid"
            row["note"] = "response invalid"
            rows.append(row)
            continue
        if resp.get("status") == "idk":
            pattern = "0" if item["kind"] == "binary" else "00"
            row.update(credit_pattern=pattern, ticks=0, validity="valid",
                       note="explicit I don't know")
            rows.append(row)
            continue
        # answered
        control_type = pit["control"]["type"]
        if control_type == "single_select":
            answer = resp.get("answer") or {}
            selected = answer.get("selected_index")
            correct = raw["key"]["correct_index"]
            pattern = "2" if selected == correct else "0"
            row.update(credit_pattern=pattern,
                       ticks=pattern_ticks(item["kind"], pattern),
                       validity="valid")
            rows.append(row)
            continue
        # constructed response: marks decide (OD-13: 100% blind
        # double-scoring, enforced in code — Phase 6 A-5 F1–F3)
        pa = run["marks_a"].get(item_id)
        pb = run["marks_b"].get(item_id)
        if pa is not None:
            validate_pattern(item["kind"], pa,
                             "marks-a pattern for %s" % item_id)
        if pb is not None:
            validate_pattern(item["kind"], pb,
                             "marks-b pattern for %s" % item_id)
        if pa is not None and pb is not None:
            agreement_rows.append((item_id, pit["rung"], pa, pb))
        if pa is not None and pb is not None and pa == pb:
            pattern = pa
        elif pa is not None and pb is not None:
            # scorer disagreement: the adjudication record decides
            adj = run["adjudications"].get(item_id)
            if adj is None:
                row["validity"] = "blocked"
                row["note"] = "scorer disagreement without adjudication"
                rows.append(row)
                continue
            validate_pattern(item["kind"], adj["pattern"],
                             "adjudication pattern for %s" % item_id)
            if adj["pattern"] not in (pa, pb):
                # The adjudicated pattern must be one of the two
                # scorers' patterns. Anything else invents a resolution
                # of a rubric ambiguity, and ambiguity blocks (Q6).
                row["validity"] = "blocked"
                row["note"] = ("adjudication pattern matches neither "
                               "scorer; rubric ambiguity blocks this item")
                rows.append(row)
                continue
            adjudication_count += 1
            pattern = adj["pattern"]
            row["note"] = "adjudicated"
        elif pa is not None or pb is not None:
            # F2: a lone mark never resolves a constructed item. The
            # item blocks its domain; the partial-profile machinery
            # withholds the composite and the weakest finding.
            row["validity"] = "blocked"
            row["note"] = "single-marked"
            rows.append(row)
            continue
        else:
            row["note"] = "constructed response unscored"
            rows.append(row)
            continue
        row.update(credit_pattern=pattern,
                   ticks=pattern_ticks(item["kind"], pattern),
                   validity="valid")
        rows.append(row)
    if domain_invalid:
        status, note = "invalid", "domain invalidated: %s" % invalid_domains[domain_id]
    elif any(r["validity"] == "blocked" for r in rows):
        if any(r["note"] == "single-marked" for r in rows):
            status, note = "blocked", (
                "incomplete double-scoring: constructed item(s) "
                "single-marked (OD-13 requires two marks per item)")
        else:
            status, note = "blocked", "unresolvable rubric ambiguity blocks this domain"
    elif any(r["validity"] != "valid" for r in rows):
        status, note = "incomplete", "fewer than five valid scored responses"
    return rows, status, note, agreement_rows, adjudication_count


def admin_log_line(domain_id, run):
    """One deterministic administration log line per domain (Q6)."""
    meta = run["meta"]
    device = meta.get("device", "unknown device")
    evs = [e for e in run["events"] if e.get("domain") == domain_id]
    if not evs:
        return "Administration log \u2014 device: %s; no event record supplied." % device
    from datetime import datetime

    def _ts(e):
        return e.get("ts")

    starts = [e for e in evs if e.get("type") == "domain_started"]
    ends = [e for e in evs if e.get("type") == "domain_ended"]
    elapsed = None
    if starts and ends and _ts(starts[0]) and _ts(ends[-1]):
        try:
            delta = (datetime.fromisoformat(_ts(ends[-1]))
                     - datetime.fromisoformat(_ts(starts[0])))
            elapsed = int(delta.total_seconds())
        except Exception:
            elapsed = None
    break_secs = sum(int(e.get("seconds", 0)) for e in evs if e.get("type") == "break")
    clarifications = sum(1 for e in evs if e.get("type") == "clarification")
    interruptions = [e for e in evs if e.get("type") == "interruption"]
    parts = ["device: %s" % device]
    if elapsed is not None:
        parts.append("elapsed %d:%02d" % (elapsed // 60, elapsed % 60))
    parts.append("breaks %d:%02d" % (break_secs // 60, break_secs % 60))
    if clarifications:
        parts.append("%d clarification%s" % (clarifications, "s" if clarifications > 1 else ""))
    for intr in interruptions:
        parts.append("interruption: %s" % intr.get("detail", "recorded"))
    return "Administration log \u2014 " + "; ".join(parts) + "."


# ------------------------------------------------------- D9 (descriptive)

def compute_d9(rows_by_domain, ratings):
    """the design consultant Q3. rows: valid scored battery evidence. Returns dict."""
    rated = []
    eligible = 0
    for rows in rows_by_domain:
        for row in rows:
            if row["validity"] != "valid" or row["ticks"] is None:
                continue
            eligible += 1
            rating = ratings.get(row["item_id"])
            if rating is None:
                continue
            if rating not in (0, 25, 50, 75, 100):
                continue
            p = Fraction(rating, 100)
            y = 1 if row["ticks"] == 2 else 0
            rated.append((p, y))
    out = {
        "rated": len(rated),
        "eligible": eligible,
        "bias_pp": None,
        "discrimination_pp": None,
        "bias_note": "Insufficient rated answers",
        "discrimination_note": "Insufficient rated answers",
        "label": "retrospective, whole-test, descriptive",
    }
    if len(rated) >= 30:
        bias = sum((p - y) for p, y in rated) / len(rated) * 100
        out["bias_pp"] = frac_str(bias)
        out["bias_note"] = None
        ones = [p for p, y in rated if y == 1]
        zeros = [p for p, y in rated if y == 0]
        if len(ones) >= 5 and len(zeros) >= 5:
            disc = (sum(ones) / len(ones) - sum(zeros) / len(zeros)) * 100
            out["discrimination_pp"] = frac_str(disc)
            out["discrimination_note"] = None
    return out


# ------------------------------------------------------- feasibility

def screen_feasibility(models, order, decision_alpha):
    """the buildout guide, section 5: witness/shortfall per candidate domain, computed from
    decision intervals over all attainable totals (conflict totals excluded)."""
    per_domain = {}
    usable = {}
    for domain_id in order:
        model = models[domain_id]
        entries = {}
        for total in model.attainable_totals():
            lo, hi, conflict = model.interval(total, decision_alpha)
            if not conflict:
                entries[total] = (lo, hi)
        usable[domain_id] = entries
        per_domain[domain_id] = entries
    result = {"candidates": {}, "any_witness": False, "advance_message": None}
    complete = all(len(usable[d]) > 0 for d in order)
    for d in order:
        entries = usable[d]
        cand = {"domain": d, "usable_totals": len(entries), "feasible": False,
                "witness_total": None, "peer_witness_totals": {},
                "min_upper": None, "peer_min_lower_bound": None,
                "shortfall": None}
        if entries and complete:
            min_upper_total = min(entries, key=lambda t: entries[t][1])
            min_upper = entries[min_upper_total][1]
            peer_bounds = {}
            ok = True
            for j in order:
                if j == d:
                    continue
                if not usable[j]:
                    ok = False
                    break
                t_j = max(usable[j], key=lambda t: usable[j][t][0])
                peer_bounds[j] = (t_j, usable[j][t_j][0])
            if ok:
                m_peer = min(v[1] for v in peer_bounds.values())
                cand["min_upper"] = frac_str(min_upper)
                cand["peer_min_lower_bound"] = frac_str(m_peer)
                cand["witness_total"] = min_upper_total
                cand["peer_witness_totals"] = {j: v[0] for j, v in peer_bounds.items()}
                if min_upper + STEP <= m_peer:
                    cand["feasible"] = True
                    result["any_witness"] = True
                else:
                    cand["shortfall"] = frac_str((min_upper + STEP) - m_peer)
        result["candidates"][d] = cand
    if not result["any_witness"]:
        result["advance_message"] = FEASIBILITY_MESSAGE
    return result


# ------------------------------------------------------- scoring assembly

def _audit_to_json(audit):
    out = {}
    for judge_id, per_alpha in audit.items():
        out[judge_id] = {}
        for alpha_key, res in per_alpha.items():
            alpha = parse_frac(alpha_key)
            out[judge_id][alpha_key] = {
                "max_miss": frac_str(res["max_miss"]),
                "at_coordinate": frac_str(res["at"]),
                "within_alpha_plus_1e-10": res["max_miss"] <= alpha + Fraction(1, 10 ** 10),
            }
    return out


def _missed_component(item_wrapper, row):
    """First missed component in key order for an evidence row, or None."""
    raw = item_wrapper["raw"]
    components = raw.get("components", [])
    if row["ticks"] is None or row["ticks"] >= 2:
        return None
    if item_wrapper["kind"] == "binary":
        return components[0] if components else {"id": "key", "observable_result": "",
                                                 "practice_action": ""}
    pattern = row["credit_pattern"]
    for idx, comp in enumerate(components[:2]):
        if pattern[idx] == "0":
            return comp
    return components[0] if components else None


def score_run(release, run, model_check=False):
    purpose = release["purpose"]
    models, order = build_domain_models(release)
    presentation = release["presentation"]
    pres_domains = {d["domain"]: d for d in presentation["domains"]}
    scoring = release["scoring_inputs"]
    if purpose == "battery":
        alphas = {"display": ALPHA_DISPLAY, "composite": ALPHA_COMPOSITE,
                  "decision": ALPHA_DECISION}
        audit_alphas = [ALPHA_DISPLAY, ALPHA_COMPOSITE, ALPHA_DECISION]
    elif purpose == "probe":
        alphas = {"display": ALPHA_DISPLAY, "decision": ALPHA_PROBE}
        audit_alphas = [ALPHA_PROBE]
    else:
        alphas = {"display": ALPHA_DISPLAY}
        audit_alphas = [ALPHA_DISPLAY]

    domains_out = []
    rows_by_domain = {}
    agreement_rows_all = []
    total_adjudications = 0
    for domain_id in order:
        model = models[domain_id]
        rows, status, note, agreement_rows, adj_count = resolve_domain_evidence(
            domain_id, model, pres_domains[domain_id], run)
        rows_by_domain[domain_id] = rows
        agreement_rows_all.extend(agreement_rows)
        total_adjudications += adj_count
        sdom = scoring["domains"][domain_id]
        entry = {
            "domain": domain_id,
            "title": sdom.get("title", domain_id),
            "facet": sdom.get("facet", ""),
            "r3_descriptor": sdom.get("r3_descriptor", ""),
            "status": status,
            "status_note": note,
            "items": rows,
            "admin_log": admin_log_line(domain_id, run),
            "ticks_total": None,
            "placement": None,
            "clip": None,
            "descriptor_band": None,
            "ceiling_label": None,
            "ceiling_detail": None,
            "model_conflict": False,
            "intervals": {},
            "attainable": [
                {"total": t, "placement": frac_str(model.placement(t)[0])}
                for t in model.attainable_totals()
            ],
        }
        if status == "valid":
            total = sum(r["ticks"] for r in rows)
            entry["ticks_total"] = total
            placement, clip = model.placement(total)
            entry["placement"] = frac_str(placement)
            entry["clip"] = clip
            entry["descriptor_band"] = descriptor_band(placement)
            for name, alpha in alphas.items():
                lo, hi, conflict = model.interval(total, alpha)
                entry["intervals"][name] = {"lo": frac_str(lo), "hi": frac_str(hi),
                                            "conflict": conflict}
                if conflict:
                    entry["model_conflict"] = True
            if purpose == "battery":
                r5_row = next(r for r in rows if r["rung"] == "R5")
                label, detail = ceiling_status(total, r5_row["ticks"], clip,
                                               model.n_items)
                entry["ceiling_label"] = label
                entry["ceiling_detail"] = detail
        domains_out.append(entry)

    valid_domains = [d for d in domains_out if d["status"] == "valid"]
    complete = (purpose == "battery" and len(valid_domains) == len(order)
                and not any(d["model_conflict"] for d in domains_out))
    # R-2 (the independent reviewer delta, BLOCKING): endorsement is never presumed. Only an
    # explicit true — written by a recorded step applying a threshold
    # Jordan has ruled — counts as endorsed; absent, null or false all
    # mean not endorsed, and the report takes the unknown-rate fallback.
    assumptions_endorsed = run["meta"].get("assumptions_endorsed") is True

    # ---- composite, range, screen (complete battery profile only)
    composite = None
    observed_range = None
    non_unitary = False
    screen_domain = None
    bounds = {}
    if complete:
        placements = {d["domain"]: parse_frac(d["placement"]) for d in domains_out}
        value = sum(placements.values()) / 9
        lo = sum(parse_frac(d["intervals"]["composite"]["lo"]) for d in domains_out) / 9
        hi = sum(parse_frac(d["intervals"]["composite"]["hi"]) for d in domains_out) / 9
        composite = {"value": frac_str(value),
                     "interval": {"lo": frac_str(lo), "hi": frac_str(hi)}}
        observed_range = max(placements.values()) - min(placements.values())
        non_unitary = observed_range >= 3
        bounds = {d["domain"]: (parse_frac(d["intervals"]["decision"]["lo"]),
                                parse_frac(d["intervals"]["decision"]["hi"]))
                  for d in domains_out}
        if assumptions_endorsed:
            screen_domain = screen_from_bounds(bounds)

    # ---- weakest finding
    if purpose != "battery":
        finding = None
    elif not complete:
        finding = WEAKEST_UNAVAILABLE
    elif not assumptions_endorsed:
        finding = UNKNOWN_RATE_NOTE
    elif screen_domain:
        finding = SCREEN_POSITIVE
    else:
        finding = NO_RELIABLE_WEAKEST

    # ---- practice target (descriptive; available on partial profiles too)
    practice = None
    candidates = []
    for d in valid_domains:
        model = models[d["domain"]]
        wrappers = {it["item_id"]: it for it in model.items}
        for row in d["items"]:
            comp = _missed_component(wrappers[row["item_id"]], row)
            if comp is not None:
                candidates.append((d, row, comp))
                break
    if candidates:
        chosen = None
        if screen_domain:
            for cand in candidates:
                if cand[0]["domain"] == screen_domain:
                    chosen = cand
                    break
        if chosen is None:
            chosen = min(candidates,
                         key=lambda c: (parse_frac(c[0]["placement"]),
                                        domain_num(c[0]["domain"])))
        d, row, comp = chosen
        # earliest rung with loss, then first missed component in key order
        model = models[d["domain"]]
        wrappers = {it["item_id"]: it for it in model.items}
        for rung in RUNG_ORDER:
            rung_rows = [r for r in d["items"] if r["rung"] == rung]
            hit = None
            for r in rung_rows:
                c = _missed_component(wrappers[r["item_id"]], r)
                if c is not None:
                    hit = (r, c)
                    break
            if hit:
                row, comp = hit
                break
        sentence = ("On %s, you %s. Practise %s. The probe checks %s."
                    % (row["item_id"], comp.get("observable_result", ""),
                       comp.get("practice_action", ""), d["r3_descriptor"]))
        practice = {
            "domain": d["domain"],
            "item_id": row["item_id"],
            "rung": row["rung"],
            "component": comp.get("id"),
            "facet": row["facet"],
            "label": "PRACTICE TARGET \u2014 %s." % row["facet"],
            "probe_checks": d["r3_descriptor"],
            "sentence": sentence,
            "sentence_held_until_probe_outcome": True,
        }
    elif valid_domains and all(
            r["ticks"] == 2 for d in valid_domains for r in d["items"]):
        practice = {"label": "No missed task to nominate."}

    # ---- agreement statistics (pre-adjudication, constructed items)
    def _agreement(rows_subset):
        if not rows_subset:
            return {"identical": 0, "double_scored": 0}
        ident = sum(1 for _i, _r, a, b in rows_subset if a == b)
        return {"identical": ident, "double_scored": len(rows_subset)}

    agreement = {
        "overall": _agreement(agreement_rows_all),
        "r5": _agreement([r for r in agreement_rows_all if r[1] == "R5"]),
        "adjudications": total_adjudications,
    }

    d9 = compute_d9([rows_by_domain[d] for d in order],
                    run["ratings"]) if purpose == "battery" else None
    if d9 is not None:
        # F9 (the second reviewer A-7): the D9 panel is computed over the valid subset;
        # on a partial profile it must not carry the "whole-test" label.
        d9["complete_profile"] = complete
        if not complete:
            d9["label"] = ("retrospective, partial profile \u2014 %d of %d "
                           "domains, descriptive"
                           % (len(valid_domains), len(order)))

    # F2 disclosure: single-marked items are excluded from the agreement
    # denominator; the count is published so the shrinkage is never silent.
    single_marked_items = sum(
        1 for rows in rows_by_domain.values() for r in rows
        if r["note"] == "single-marked")
    feasibility = (screen_feasibility(models, order, ALPHA_DECISION)
                   if purpose == "battery" else None)

    out = {
        "format_version": 1,
        "form_id": release["form_id"],
        "release_version": release["version"],
        "purpose": purpose,
        "release_manifest_sha256": release["manifest_sha256"],
        "release_files": release["file_hashes"],
        "sitting_id": run["meta"].get("sitting_id"),
        "device": run["meta"].get("device"),
        "assumptions_endorsed": assumptions_endorsed,
        "domains": domains_out,
        "complete_profile": complete,
        "composite": composite,
        "observed_range": frac_str(observed_range) if observed_range is not None else None,
        "non_unitary": non_unitary,
        "non_unitary_note": NON_UNITARY_NOTE if non_unitary else None,
        "screen_positive_domain": screen_domain,
        "weakest_finding": finding,
        "family_note": FAMILY_NOTE if (complete and assumptions_endorsed) else (
            UNKNOWN_RATE_NOTE if not assumptions_endorsed else None),
        "practice_target": practice,
        "agreement": agreement,
        "single_marked_items": single_marked_items,
        "d9": d9,
        "feasibility": feasibility,
        "not_measured": NOT_MEASURED,
        "expectation": EXPECTATION,
        "honour_footer": HONOUR_FOOTER,
        # G-1: pass the release's recorded panel exceptions through so the
        # report can render their appendix lines for the matching form.
        "panel_exceptions": scoring.get("panel_exceptions", []),
    }
    if model_check:
        out["model_check"] = {
            domain_id: _audit_to_json(models[domain_id].grid_audit(audit_alphas))
            for domain_id in order
        }
    return out


def composite_audit(models, order):
    """F-6 composite audit block for model-check.json.

    The composite rule (implemented in score_run) is: the equal (unweighted)
    mean of the nine unrounded domain placements, with interval endpoints
    equal to the means of the per-domain J = I(T, ALPHA_COMPOSITE) endpoints.
    No 1/sqrt(9) shrinkage and no Kelley shrinkage are applied. This audit
    publishes the composite value and interval for a deterministic set of
    attainable profiles, recomputed from the domain models' placements and
    J intervals, so an external checker can re-derive the aggregation from
    scoring-inputs.json; it also records the aggregation identities exactly
    (a shrinkage step would break the width identity, and a Kelley pull
    toward a prior would move the value off the plain mean).
    """
    n = len(order)
    profiles = []
    common = set(models[order[0]].attainable_totals())
    for d in order[1:]:
        common &= set(models[d].attainable_totals())
    for t in sorted(common):
        profiles.append({d: t for d in order})
    mins = {d: min(models[d].attainable_totals()) for d in order}
    for d in order:
        for t in models[d].attainable_totals():
            prof = dict(mins)
            prof[d] = t
            profiles.append(prof)
    records = []
    width_err = Fraction(0)
    within = True
    for prof in profiles:
        placements, los, his = [], [], []
        for d in order:
            p, _clip = models[d].placement(prof[d])
            lo, hi, _conf = models[d].interval(prof[d], ALPHA_COMPOSITE)
            placements.append(p)
            los.append(lo)
            his.append(hi)
        value = sum(placements) / n
        c_lo = sum(los) / n
        c_hi = sum(his) / n
        mean_width = sum(h - l for l, h in zip(los, his)) / n
        width_err = max(width_err, abs((c_hi - c_lo) - mean_width))
        within = within and c_lo <= value <= c_hi
        records.append({
            "totals": {d: prof[d] for d in order},
            "value": frac_str(value),
            "interval": {"lo": frac_str(c_lo), "hi": frac_str(c_hi)},
        })
    # N-1 (the independent reviewer rerun): the two identity flags are computed, not asserted.
    # A second pass re-derives every profile's placements and J endpoints
    # from the domain models and compares them exactly against the
    # serialised records parsed back to Fractions.
    mean_ok = True
    endpoints_ok = True
    for prof, rec in zip(profiles, records):
        placements2, los2, his2 = [], [], []
        for d in order:
            p2_, _clip2 = models[d].placement(prof[d])
            lo2, hi2, _conf2 = models[d].interval(prof[d], ALPHA_COMPOSITE)
            placements2.append(p2_)
            los2.append(lo2)
            his2.append(hi2)
        if parse_frac(rec["value"]) != sum(placements2) / n:
            mean_ok = False
        if parse_frac(rec["interval"]["lo"]) != sum(los2) / n \
                or parse_frac(rec["interval"]["hi"]) != sum(his2) / n:
            endpoints_ok = False
    return {
        "rule": ("equal (unweighted) mean of the nine unrounded domain "
                 "placements; interval endpoints are the equal means of the "
                 "per-domain J endpoints, J = I(T, ALPHA_COMPOSITE)"),
        "alpha": frac_str(ALPHA_COMPOSITE),
        "weights": "equal, 1/%d per domain" % n,
        "shrinkage": "none: no 1/sqrt(9) factor and no Kelley shrinkage",
        "profiles_checked": len(records),
        "profiles": records,
        "identities": {
            "value_is_unweighted_mean_of_placements": mean_ok,
            "endpoints_are_means_of_domain_J_endpoints": endpoints_ok,
            "width_equals_mean_of_domain_J_widths_max_abs_error":
                frac_str(width_err),
            "value_within_interval_for_all_profiles": within,
        },
    }


def release_check(release, out_dir):
    models, order = build_domain_models(release)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    attainable = {}
    for domain_id in order:
        model = models[domain_id]
        rows = []
        for total in model.attainable_totals():
            placement, clip = model.placement(total)
            d_lo, d_hi, d_conf = model.interval(total, ALPHA_DISPLAY)
            b_lo, b_hi, b_conf = model.interval(total, ALPHA_DECISION)
            rows.append({
                "total": total,
                "placement": frac_str(placement),
                "clip": clip,
                "display_interval": {"lo": frac_str(d_lo), "hi": frac_str(d_hi),
                                     "conflict": d_conf},
                "decision_interval": {"lo": frac_str(b_lo), "hi": frac_str(b_hi),
                                      "conflict": b_conf},
            })
        attainable[domain_id] = rows
    feasibility = screen_feasibility(models, order, ALPHA_DECISION)
    audit = {domain_id: _audit_to_json(models[domain_id].grid_audit(
        [ALPHA_DISPLAY, ALPHA_COMPOSITE, ALPHA_DECISION])) for domain_id in order}
    audit["grid_points"] = GRID_N
    audit["composite"] = composite_audit(models, order)
    audit["claim_boundary"] = CLAIM_BOUNDARY
    _write_json(out_dir / "attainable.json", attainable)
    _write_json(out_dir / "screen-feasibility.json", feasibility)
    _write_json(out_dir / "model-check.json", audit)
    return {"attainable": attainable, "feasibility": feasibility,
            "model_check": audit}


def _write_json(path, obj):
    text = json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    Path(path).write_text(text, encoding="utf-8")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(prog="src.score")
    parser.add_argument("--release")
    parser.add_argument("--run")
    parser.add_argument("--out")
    parser.add_argument("--release-check", action="store_true")
    parser.add_argument("--out-dir")
    parser.add_argument("--model-check", action="store_true")
    parser.add_argument("--scorer-packet", metavar="SCORER_ID",
                        help="build one blind scorer's packet for the run")
    parser.add_argument("--lock-marks", metavar="MARKS_JSON",
                        help="wrap a bare marks file in a verified lock")
    parser.add_argument("--scorer-id",
                        help="scorer identity for --lock-marks")
    parser.add_argument("--locked-at",
                        help="lock timestamp for --lock-marks (ISO; "
                             "defaults to now, UTC)")
    args = parser.parse_args(argv)
    try:
        if args.lock_marks:
            if not args.scorer_id or not args.out:
                parser.error("--lock-marks requires --scorer-id and --out")
            bare = _load_json_file(args.lock_marks)
            marks = bare.get("marks") if isinstance(bare, dict) else None
            if not isinstance(marks, dict):
                raise ScoreError("--lock-marks input carries no marks object")
            _write_json(args.out, make_marks_file(marks, args.scorer_id,
                                                  args.locked_at))
            return 0
        if not args.release:
            parser.error("--release is required")
        release = load_release(args.release)
        if args.release_check:
            if not args.out_dir:
                parser.error("--release-check requires --out-dir")
            release_check(release, args.out_dir)
            return 0
        if not args.run or not args.out:
            parser.error("scoring requires --run and --out")
        run = load_run(args.run)
        if args.scorer_packet:
            packet = build_scorer_packet(release, run, args.scorer_packet)
            _write_json(args.out, packet)
            return 0
        scores = score_run(release, run, model_check=args.model_check)
        _write_json(args.out, scores)
        return 0
    except ScoreError as exc:
        print("score: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
