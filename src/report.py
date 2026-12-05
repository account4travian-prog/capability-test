"""Capability-test report generator (Gate 4).

Renders the design consultant Q5's report from a scores.json produced by src.score, honouring
blueprint/jordan-decisions.json (domain_display decimal|whole; no secondary
weights exist unless that file preregisters them). Deterministic: the same
scores + decisions produce byte-identical report bytes.

CLI:
    python -m src.report --scores <scores.json> --decisions <decisions.json> --out <report.md>
        Optional: --probe-outcome <probe-outcome.json> records the practice
        target's probe outcome (F6 release path); without it the item-level
        practice sentence stays withheld.
"""

import argparse
import json
import math
import sys
from fractions import Fraction
from pathlib import Path

HONOUR_FOOTER = ("self-administered under an honour protocol; no technical "
                 "barrier to assistance existed")
PREDICTION_PLACEHOLDER = ("Sealed prediction \u2014 revealed after scoring lock; "
                          "comparison pending reveal.")
ASSUMPTIONS_TEXT = ("Model intervals assume within-form conditional "
                    "independence and true cumulatives within the judge "
                    "envelopes. The envelope is a sensitivity assumption, "
                    "not a confidence interval on the judges.")
# the independent reviewer's signed claim boundary for the grid audit (Phase 6 finding F-6);
# kept byte-identical to src.score.CLAIM_BOUNDARY and to the sentence in
# the independent reviewer's Phase 6 review, §2 H-3.
CLAIM_BOUNDARY = ("the audit shows that, if responses follow each judge's "
                  "filed item tables with items independent given s, the "
                  "implemented intervals cover at the stated \u03b1. It says "
                  "nothing about the achieved real-world false-flag rate, "
                  "item dependence, or any judge's miscalibration.")
# C-2 (the independent reviewer delta, SHOULD): custody-basis line for the technical appendix,
# verbatim as the independent reviewer specified it.
CUSTODY_LINE = ("Custody ordering rests on the prediction holder's "
                "attestation and coordinator-held file times; judge "
                "independence rests on table-free packets, not timestamps.")


def parse_frac(text):
    if text is None:
        return None
    return Fraction(text)


def round_half_up(fr, places=1):
    """Round a Fraction half-up to the given decimal places; returns Fraction."""
    scale = 10 ** places
    scaled = fr * scale
    floored = math.floor(scaled)
    if scaled - floored >= Fraction(1, 2):
        floored += 1
    return Fraction(floored, scale)


def fmt_tenth(fr):
    """One-decimal string for a Fraction already rounded to tenths."""
    fr = round_half_up(fr, 1)
    sign = "-" if fr < 0 else ""
    fr = abs(fr)
    whole = fr.numerator // fr.denominator
    rem = fr - whole
    tenth = int(rem * 10)
    return "%s%d.%d" % (sign, whole, tenth)


def fmt_signed_tenth(fr):
    fr = Fraction(fr)
    if fr > 0:
        return "+" + fmt_tenth(fr)
    return fmt_tenth(fr)


def fmt_whole(fr):
    return str(int(round_half_up(fr, 0)))


def outward_interval(lo, hi):
    """Display interval: lower rounded down, upper rounded up, to tenths."""
    lo_t = Fraction(math.floor(lo * 10), 10)
    hi_t = Fraction(math.ceil(hi * 10), 10)
    return fmt_tenth(lo_t), fmt_tenth(hi_t)


def display_index(placement, clip, mode):
    """(index string, limit annotation or None) under the display mode."""
    if mode == "whole":
        shown = round_half_up(placement, 0)
        annotation = None
        if shown == 10 and clip != "high":
            annotation = "rounded to display limit"
        elif clip == "high":
            annotation = "scale limit"
        return str(int(shown)), annotation
    shown = round_half_up(placement, 1)
    annotation = None
    if clip == "high":
        annotation = "scale limit"
    elif shown == 10:
        annotation = "rounded to display limit"
    return fmt_tenth(shown), annotation


def attainable_display(domain, mode):
    vals = set()
    for entry in domain["attainable"]:
        placement = parse_frac(entry["placement"])
        if mode == "whole":
            vals.add(str(int(round_half_up(placement, 0))))
        else:
            vals.add(fmt_tenth(round_half_up(placement, 1)))
    if mode == "whole":
        return sorted(vals, key=lambda v: int(v))
    return sorted(vals, key=lambda v: Fraction(v))


def validate_probe_outcome(record):
    """Validate a probe-outcome record (F6, the second reviewer A-6): the record that
    releases the practice sentence. Shape: {"probe_form_id": str,
    "outcome": "completed"|"waived", "timestamp": str, and for a waiver
    "decision_ref": str naming the recorded decision}. A waiver without
    a decision reference is invalid. Raises ValueError."""
    if not isinstance(record, dict):
        raise ValueError("probe outcome record must be a JSON object")
    form_id = record.get("probe_form_id")
    if not isinstance(form_id, str) or not form_id:
        raise ValueError("probe outcome record has no probe_form_id")
    outcome = record.get("outcome")
    if outcome not in ("completed", "waived"):
        raise ValueError(
            "probe outcome must be \"completed\" or \"waived\", got %r"
            % (outcome,))
    timestamp = record.get("timestamp")
    if not isinstance(timestamp, str) or not timestamp:
        raise ValueError("probe outcome record has no timestamp")
    decision_ref = record.get("decision_ref")
    if outcome == "waived" and not (isinstance(decision_ref, str)
                                    and decision_ref.strip()):
        raise ValueError(
            "a waived probe outcome requires a decision_ref naming the "
            "recorded decision")
    return {"probe_form_id": form_id, "outcome": outcome,
            "timestamp": timestamp, "decision_ref": decision_ref}


def _practice_sentence_released(practice, probe_outcome):
    """The item-level practice sentence is released only by a validated
    probe-outcome record for the practice target's own probe form."""
    if not probe_outcome or not practice.get("domain"):
        return False
    return probe_outcome["probe_form_id"] == "probe-%s" % practice["domain"]


def render(scores, decisions, probe_outcome=None):
    mode = decisions.get("domain_display", "decimal")
    weights = decisions.get("secondary_weights")
    lines = []
    lines.append("# Capability Test Report \u2014 %s" % scores["form_id"])
    lines.append("")
    lines.append(scores["expectation"])
    lines.append("")
    feasibility = scores.get("feasibility") or {}
    if feasibility.get("advance_message"):
        lines.append(feasibility["advance_message"])
        lines.append("")
    # N-3 (the independent reviewer rerun): the recipient gate is procedural; the report
    # header states the approved recipients from the decisions file.
    recipients = decisions.get("approved_recipients") or []
    if recipients:
        lines.append("Released to: %s"
                     % ", ".join(str(r) for r in recipients))
        lines.append("")

    # ---- findings
    lines.append("## Findings")
    lines.append("")
    finding = scores.get("weakest_finding")
    if finding:
        lines.append("**%s**" % finding)
        lines.append("")
    if scores.get("non_unitary"):
        lines.append(scores["non_unitary_note"])
        lines.append("")
    if scores.get("family_note"):
        lines.append(scores["family_note"])
        lines.append("")
    practice = scores.get("practice_target")
    if practice:
        if practice.get("label") == "No missed task to nominate.":
            lines.append("No missed task to nominate.")
        else:
            lines.append("**%s**" % practice["label"])
            lines.append("")
            _checks = practice["probe_checks"]
            if len(_checks) > 1 and not _checks[1].isupper():
                _checks = _checks[0].lower() + _checks[1:]
            lines.append("The probe checks %s." % _checks)
            # F6: the item-level practice sentence is withheld until the
            # probe outcome (completion or recorded waiver) is supplied.
            if practice.get("sentence") and _practice_sentence_released(
                    practice, probe_outcome):
                lines.append("")
                lines.append(practice["sentence"])
        lines.append("")

    # ---- domain profile (always first among the results sections)
    lines.append("## Domain profile")
    lines.append("")
    for domain in scores["domains"]:
        title = domain["title"]
        if domain["status"] != "valid":
            lines.append("### %s (%s)" % (title, domain["domain"]))
            lines.append("")
            lines.append("Not scored \u2014 %s." % domain["status_note"])
            lines.append("")
            lines.append(domain["admin_log"])
            lines.append("")
            continue
        placement = parse_frac(domain["placement"])
        index_str, annotation = display_index(placement, domain["clip"], mode)
        interval = domain["intervals"]["display"]
        lo_s, hi_s = outward_interval(parse_frac(interval["lo"]),
                                      parse_frac(interval["hi"]))
        unit = "/10 criterion index"
        line = ("%s | placement near %s | %s%s | %d/10 ticks | 95%% "
                "judged-model placement interval [%s\u2013%s]."
                % (title, domain["descriptor_band"], index_str, unit,
                   domain["ticks_total"], lo_s, hi_s))
        if annotation:
            line += " (%s)" % annotation
        lines.append(line)
        # F-11 rider (the independent reviewer X-1, register PG-2): a display interval this
        # wide carries almost no placement information; say so plainly.
        if parse_frac(interval["hi"]) - parse_frac(interval["lo"]) >= 8:
            lines.append("Placement note: this result is compatible with "
                         "almost any placement on the scale.")
        lines.append("")
        credits = []
        for row in domain["items"]:
            if row["credit_pattern"] is None:
                credits.append("%s: unscored" % row["item_id"])
            else:
                credits.append("%s: %s (%d ticks)"
                               % (row["item_id"], row["credit_pattern"], row["ticks"]))
        lines.append("Item credits: " + "; ".join(credits) + ".")
        if domain.get("ceiling_label"):
            lines.append("")
            lines.append("**%s**" % domain["ceiling_label"])
            if domain.get("ceiling_detail"):
                lines.append("")
                lines.append(domain["ceiling_detail"])
        lines.append("")
        lines.append("Attainable indices on this form: [%s]"
                     % ", ".join(attainable_display(domain, mode)))
        lines.append("")
        lines.append(domain["admin_log"])
        lines.append("")

    # ---- composite
    lines.append("## Composite")
    lines.append("")
    composite = scores.get("composite")
    if composite and scores.get("complete_profile"):
        value = parse_frac(composite["value"])
        lo_s, hi_s = outward_interval(parse_frac(composite["interval"]["lo"]),
                                      parse_frac(composite["interval"]["hi"]))
        if mode == "whole":
            shown = str(int(round_half_up(value, 0)))
        else:
            shown = fmt_tenth(round_half_up(value, 1))
        lines.append("Equal-weight capability index %s/10 across nine sampled "
                     "task domains | 95%% judged-model placement interval "
                     "[%s\u2013%s]." % (shown, lo_s, hi_s))
        if weights:
            # the buildout guide, section 4: the committed normalized weighted average of the
            # same J endpoints, printed second; the equal mean stays primary.
            wmap = {d: Fraction(str(w)) for d, w in weights.items()}
            total_w = sum(wmap.values())
            if total_w > 0:
                w_value = sum(wmap[d["domain"]] * parse_frac(d["placement"])
                              for d in scores["domains"]) / total_w
                w_lo = sum(wmap[d["domain"]] *
                           parse_frac(d["intervals"]["composite"]["lo"])
                           for d in scores["domains"]) / total_w
                w_hi = sum(wmap[d["domain"]] *
                           parse_frac(d["intervals"]["composite"]["hi"])
                           for d in scores["domains"]) / total_w
                wlo_s, whi_s = outward_interval(w_lo, w_hi)
                if mode == "whole":
                    w_shown = str(int(round_half_up(w_value, 0)))
                else:
                    w_shown = fmt_tenth(round_half_up(w_value, 1))
                lines.append("")
                lines.append("Jordan's preregistered weighting \u2014 "
                             "capability index %s/10 across nine sampled task "
                             "domains | 95%% judged-model placement interval "
                             "[%s\u2013%s]." % (w_shown, wlo_s, whi_s))
    else:
        lines.append("Composite withheld \u2014 the nine-domain profile is "
                     "incomplete, so no composite is reported.")
    lines.append("")

    # ---- not measured
    lines.append("## Not measured in v1")
    lines.append("")
    for entry in scores.get("not_measured", []):
        lines.append("%s %s \u2014 %s." % (entry["domain"], entry["title"],
                                          entry["status"]))
    lines.append("")

    # ---- D9 descriptive panel
    d9 = scores.get("d9")
    if d9 is not None:
        lines.append("## Confidence (descriptive)")
        lines.append("")
        lines.append("Rated %d of %d eligible answers."
                     % (d9["rated"], d9["eligible"]))
        lines.append("")
        if d9["bias_pp"] is not None:
            lines.append("Confidence bias: %s percentage points."
                         % fmt_signed_tenth(parse_frac(d9["bias_pp"])))
        else:
            lines.append("Confidence bias: Insufficient rated answers.")
        lines.append("")
        if d9["discrimination_pp"] is not None:
            lines.append("Discrimination: %s percentage points."
                         % fmt_signed_tenth(parse_frac(d9["discrimination_pp"])))
        else:
            lines.append("Discrimination: Insufficient rated answers.")
        lines.append("")
        lines.append("Label: %s." % d9["label"])
        lines.append("")

    # ---- predicted versus measured (sealed until reveal)
    lines.append("## Predicted versus measured")
    lines.append("")
    lines.append(PREDICTION_PLACEHOLDER)
    lines.append("")

    # ---- technical appendix
    lines.append("## Technical appendix")
    lines.append("")
    lines.append(ASSUMPTIONS_TEXT)
    lines.append("")
    lines.append(CLAIM_BOUNDARY)
    lines.append("")
    lines.append(CUSTODY_LINE)
    lines.append("")
    # G-1 (the independent reviewer rerun): render each recorded panel exception's appendix
    # line in reports for the form it belongs to (e.g. probe-D8).
    for exc in scores.get("panel_exceptions") or []:
        if exc.get("form") == scores.get("form_id") \
                and exc.get("appendix_line"):
            lines.append(exc["appendix_line"])
            lines.append("")
    lines.append("Release manifest SHA-256: %s" % scores["release_manifest_sha256"])
    lines.append("")
    agreement = scores.get("agreement")
    if agreement:
        overall = agreement["overall"]
        r5 = agreement["r5"]
        lines.append("Pre-adjudication exact pattern agreement: %d/%d overall; "
                     "%d/%d at R5. Adjudications: %d."
                     % (overall["identical"], overall["double_scored"],
                        r5["identical"], r5["double_scored"],
                        agreement["adjudications"]))
        lines.append("")
        # F2 disclosure: items that were not double-scored are counted
        # here, so the agreement denominator never silently shrinks.
        if scores.get("single_marked_items") is not None:
            lines.append("Single-marked constructed items (not "
                         "double-scored; excluded from agreement): %d."
                         % scores["single_marked_items"])
            lines.append("")
    lines.append("Decision bounds (judged-model, unrounded):")
    lines.append("")
    for domain in scores["domains"]:
        decision = domain["intervals"].get("decision")
        if decision:
            lines.append("- %s: [%s, %s]" % (domain["domain"], decision["lo"],
                                             decision["hi"]))
    lines.append("")
    if scores.get("observed_range") is not None:
        lines.append("Observed range of unrounded placements: %s."
                     % scores["observed_range"])
        lines.append("")
    model_check = scores.get("model_check")
    if model_check:
        lines.append("Model check (grid miss-rate audit, maxima):")
        lines.append("")
        for domain_id in sorted(model_check):
            for judge_id in sorted(model_check[domain_id]):
                for alpha_key in sorted(model_check[domain_id][judge_id]):
                    res = model_check[domain_id][judge_id][alpha_key]
                    lines.append("- %s / %s / alpha %s: max miss %s at %s "
                                 "(within alpha + 1e-10: %s)"
                                 % (domain_id, judge_id, alpha_key,
                                    res["max_miss"], res["at_coordinate"],
                                    res["within_alpha_plus_1e-10"]))
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(HONOUR_FOOTER)
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="src.report")
    parser.add_argument("--scores", required=True)
    parser.add_argument("--decisions", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--probe-outcome",
                        help="probe-outcome record JSON (F6): releases the "
                             "practice sentence for the recorded probe")
    args = parser.parse_args(argv)
    try:
        scores = json.loads(Path(args.scores).read_text(encoding="utf-8"))
        decisions = json.loads(Path(args.decisions).read_text(encoding="utf-8"))
        probe_outcome = None
        if args.probe_outcome:
            record = json.loads(
                Path(args.probe_outcome).read_text(encoding="utf-8"))
            probe_outcome = validate_probe_outcome(record)
    except Exception as exc:
        print("report: unreadable or invalid input: %s" % exc, file=sys.stderr)
        return 2
    text = render(scores, decisions, probe_outcome)
    Path(args.out).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
