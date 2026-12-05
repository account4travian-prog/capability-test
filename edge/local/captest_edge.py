#!/usr/bin/env python3
"""Machine-side tool for the capability-test edge layer (stdlib only).

The local machine is never publicly reachable. It calls the Worker's
/admin/* endpoints outbound with the MACHINE_TOKEN credential:

  push   Verify a frozen release locally (manifest + SHA256SUMS),
         compute the advance screen-feasibility notice with the frozen
         scoring engine (exactly as src/presenter.py does), and upload
         the bundle. The Worker re-verifies every hash on ingest and
         refuses a bundle that does not verify.

  issue  Generate a random 8-digit sitter code for a sitter LABEL (a
         name or word the sitter chooses; not case sensitive — the
         Worker normalizes it), register ONLY its salted SHA-256 hash
         with the Worker, and print the code once for handoff. The
         code itself is never stored anywhere.

  pull   Download a finished run record (machine credential only),
         verify it fully — event hash chain, genesis binding, the
         per-answer and closure payload digests, the terminal event,
         the chain head against the close head recorded on the
         sitting itself (the independent reviewer E-1/E-2), and the header fields
         re-derived from the event log rather than trusted (the independent reviewer
         R-1) — and only then convert it into the exact run-dir
         format src/score.py consumes: run-meta.json /
         responses.json / confidence.json / events.jsonl — plus
         edge-run-record.json (the full edge record, incl. the pause
         profile) and edge-identity.json (the identity source:
         admin-issued vs self-asserted) alongside. A pre-fix record
         (no payload binding) is refused as legacy/unbound. Each
         accepted pull appends the record's head and hash to a
         custody log beside the output directory. A scoring pull
         REQUIRES --release (the independent reviewer R-2): the release's manifest hash
         and presentation hash are checked against the record. The
         --inspection-only escape skips the release checks and stamps
         the output INSPECTION-ONLY — never usable for scoring. A
         voided record is refused on scoring pulls as
         voided_not_scorable (the independent reviewer W-2) and is pullable only under
         --inspection-only.

  void   Close an abandoned sitting (the independent reviewer N-2): the Worker appends
         sitting_closed{reason:"voided"} to the sitting's own hash
         chain and stores its run record atomically, so the voided
         record still verifies end to end and the bundle gate opens.

  publish-result
         Take a SCORED run dir (a pulled run dir plus the frozen
         engine's scores.json), re-verify the pulled record with
         verify_record against the named release BEFORE anything is
         uploaded, build the sitter-facing summary from scores.json
         with the frozen report module's own display helpers
         (per-domain one-decimal score + band + interval, the overall
         figure, the practice-target lines incl. the advance message
         verbatim — scores only, no item content, no judge detail),
         and upload it via POST /admin/publish-result. A second
         publish that disagrees with the first on any score is
         refused unless --replace is passed.

Usage:
  python3 captest_edge.py push  --release ../../release/v6 \
      --worker https://intelligence.wardenlog.org --token-env MACHINE_TOKEN
  python3 captest_edge.py issue --label Jordan --worker ... \
      --token-env MACHINE_TOKEN
  python3 captest_edge.py pull  --sitting <id> --out ./run-<id> \
      --worker ... --token-env MACHINE_TOKEN --release ../../release/v6
  python3 captest_edge.py void  --sitting <id> --worker ... \
      --token-env MACHINE_TOKEN
  python3 captest_edge.py publish-result --sitting <id> \
      --run ./run-<id> --release ../../release/v6 \
      --worker ... --token-env MACHINE_TOKEN [--replace]
"""

import argparse
import hashlib
import json
import os
import secrets
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BUNDLE_FILES = ("presentation.json", "manifest.json",
                "SHA256SUMS.txt", "screen-feasibility.json")


def sha256hex(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(value):
    if value is None or not isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(canonical(v) for v in value) + "]"
    keys = sorted(value.keys())
    return "{" + ",".join(
        json.dumps(k, ensure_ascii=False) + ":" + canonical(value[k])
        for k in keys) + "}"


def chain_genesis(sitting_id, manifest_hash):
    return sha256hex("captest-edge-genesis:%s:%s" % (sitting_id, manifest_hash))


def verify_chain(record):
    prev = chain_genesis(record["sitting_id"], record["manifest_hash"])
    for ev in record["events"]:
        if ev.get("prev_hash") != prev:
            return False
        rest = {k: v for k, v in ev.items() if k != "hash"}
        if sha256hex(prev + "\n" + canonical(rest)) != ev.get("hash"):
            return False
        prev = ev["hash"]
    return prev == record["last_hash"]


def verify_record(record, anchor_close_head=None, expected_sitting_id=None,
                  expected_manifest_hash=None):
    """Full pull-side verification (the independent reviewer E-1/E-2). Returns a list of
    named refusal reasons; an empty list accepts the record. Mirrors
    the JS verifyChain in edge/worker/src/core.js, plus the anchors
    only the machine side can check: the requested sitting id, the
    release's manifest hash, and the close head recorded on the
    sitting itself (fetched separately from the record under test)."""
    events = record.get("events") or []
    closed_events = [e for e in events if e.get("type") == "sitting_closed"]
    # A pre-fix record carries none of the payload binding. Refuse it
    # under its own name, not as a generic chain failure: the only such
    # records in existence are the two dummy fixture sittings.
    if "close_head" not in record and not any(
            "scored_sha256" in e for e in closed_events):
        return ["legacy_unbound: record predates the E-1/E-2 payload "
                "binding (no close_head / closure digests); not "
                "acceptable for scoring"]
    reasons = []
    if (expected_sitting_id is not None
            and record.get("sitting_id") != expected_sitting_id):
        reasons.append("sitting_id_mismatch: record is for %s, not the "
                       "requested %s"
                       % (record.get("sitting_id"), expected_sitting_id))
    if (expected_manifest_hash is not None
            and record.get("manifest_hash") != expected_manifest_hash):
        reasons.append("manifest_hash_mismatch: record is not the "
                       "named release's manifest")
    for i, ev in enumerate(events):
        if ev.get("seq") != i:
            reasons.append("event_sequence_gap: event at position %d "
                           "carries seq %r" % (i, ev.get("seq")))
            break
    if not verify_chain(record):
        reasons.append("hash_chain_invalid")
    first = events[0] if events else {}
    if first.get("type") != "sitting_started":
        reasons.append("missing_genesis_event: first event is not "
                       "sitting_started")
    else:
        if (first.get("label") != record.get("label")
                or first.get("form_id") != record.get("form_id")):
            reasons.append("payload_mismatch: sitting_started header "
                           "(label/form_id)")
        if not first.get("presentation_sha256"):
            reasons.append("payload_mismatch: sitting_started carries "
                           "no presentation hash")
    last = events[-1] if events else {}
    if last.get("type") != "sitting_closed" or len(closed_events) != 1:
        reasons.append("missing_terminal_event: record does not end in "
                       "its only sitting_closed (truncated tail?)")
    else:
        if record.get("close_head") != record.get("last_hash"):
            reasons.append("close_head_mismatch: record close_head != "
                           "record last_hash")
        if anchor_close_head is None:
            reasons.append("close_head_anchor_missing: the sitting "
                           "record carries no close head")
        elif anchor_close_head != record.get("close_head"):
            reasons.append("close_head_mismatch: record close_head != "
                           "the sitting's recorded close head")
        if last.get("reason") != record.get("close_reason"):
            reasons.append("payload_mismatch: close_reason")
        if last.get("accumulated_active_ms") != record.get("accumulated_active_ms"):
            reasons.append("payload_mismatch: accumulated_active_ms")
        if last.get("responses_sha256") != sha256hex(canonical(record["responses"])):
            reasons.append("payload_digest_mismatch: responses")
        if last.get("confidence_sha256") != sha256hex(canonical(record["confidence"])):
            reasons.append("payload_digest_mismatch: confidence")
        scored = {"label": record["label"], "form_id": record["form_id"],
                  "close_reason": record["close_reason"],
                  "accumulated_active_ms": record["accumulated_active_ms"],
                  "responses": record["responses"],
                  "confidence": record["confidence"]}
        if last.get("scored_sha256") != sha256hex(canonical(scored)):
            reasons.append("payload_digest_mismatch: scored record")
    committed = {}
    for ev in events:
        if ev.get("type") == "response_committed":
            if ev.get("item_id") in committed:
                reasons.append("payload_mismatch: duplicate commit for "
                               "%s" % ev.get("item_id"))
            committed[ev.get("item_id")] = ev
        if ev.get("type") in ("confidence_locked", "confidence_auto_locked"):
            ratings = ev.get("ratings")
            if not isinstance(ratings, dict):
                reasons.append("payload_mismatch: confidence lock for "
                               "%s carries no ratings map" % ev.get("domain"))
            else:
                for item_id, rating in ratings.items():
                    if record["confidence"].get(item_id) != rating:
                        reasons.append("payload_mismatch: confidence "
                                       "rating for %s" % item_id)
    for resp in record["responses"]:
        ev = committed.pop(resp["item_id"], None)
        if resp["status"] == "missing":
            if ev is not None or resp.get("answer") is not None:
                reasons.append("payload_mismatch: response for %s"
                               % resp["item_id"])
            continue
        if ev is None:
            reasons.append("payload_mismatch: no commit event for %s"
                           % resp["item_id"])
            continue
        if sha256hex(canonical(resp.get("answer"))) != ev.get("answer_sha256"):
            reasons.append("payload_mismatch: answer for %s" % resp["item_id"])
        if (ev.get("explicit_idk") is True) != (resp["status"] == "idk"):
            reasons.append("payload_mismatch: status for %s" % resp["item_id"])
    for item_id in committed:
        reasons.append("payload_mismatch: commit event with no response "
                       "for %s" % item_id)
    # Header derivation (the independent reviewer R-1): the record's header fields are not
    # trusted — each is re-derived from the event log and any mismatch
    # refuses the record. None of these fields is scored, but each was
    # editable undetected before this check.
    if first.get("type") == "sitting_started":
        if record.get("device") != first.get("device"):
            reasons.append("header_mismatch: device (record %r != "
                           "sitting_started %r)"
                           % (record.get("device"), first.get("device")))
        if record.get("started_wall_ms") != first.get("ts_ms"):
            reasons.append("header_mismatch: started_wall_ms (record "
                           "%r != sitting_started ts_ms %r)"
                           % (record.get("started_wall_ms"),
                              first.get("ts_ms")))
        if record.get("identity_source") != first.get("identity_source"):
            reasons.append("payload_mismatch: identity_source (record "
                           "%r != sitting_started %r)"
                           % (record.get("identity_source"),
                              first.get("identity_source")))
    if last.get("type") == "sitting_closed":
        if record.get("finished_wall_ms") != last.get("ts_ms"):
            reasons.append("header_mismatch: finished_wall_ms (record "
                           "%r != sitting_closed ts_ms %r)"
                           % (record.get("finished_wall_ms"),
                              last.get("ts_ms")))
    if (record.get("started_wall_ms") is not None
            and record.get("finished_wall_ms") is not None
            and record.get("total_wall_ms")
                != record["finished_wall_ms"] - record["started_wall_ms"]):
        reasons.append("header_mismatch: total_wall_ms (record %r != "
                       "finished - started %r)"
                       % (record.get("total_wall_ms"),
                          record["finished_wall_ms"]
                          - record["started_wall_ms"]))
    derived_pauses = sum(1 for e in events if e.get("type") == "pause")
    if record.get("pause_count") != derived_pauses:
        reasons.append("header_mismatch: pause_count (record %r != "
                       "derived %r)"
                       % (record.get("pause_count"), derived_pauses))
    derived_gap = sum(e.get("observed_gap_ms", 0) for e in events
                      if e.get("type") in ("resume", "checkin_gap"))
    if record.get("paused_gap_ms_observed") != derived_gap:
        reasons.append("header_mismatch: paused_gap_ms_observed "
                       "(record %r != derived %r)"
                       % (record.get("paused_gap_ms_observed"),
                          derived_gap))
    # Break time (the independent reviewer W-1): break time is wall-clock time on the
    # between-domain break screen; it is NOT active time. The header's
    # break fields are re-derived from the break events, whose
    # duration_ms the core records from the break_started event.
    break_events = [e for e in events if e.get("type") == "break"]
    derived_break_ms = sum(
        e.get("duration_ms", (e.get("seconds") or 0) * 1000)
        for e in break_events)
    if record.get("break_count") != len(break_events):
        reasons.append("header_mismatch: break_count (record %r != "
                       "derived %r)"
                       % (record.get("break_count"), len(break_events)))
    if record.get("break_ms_observed") != derived_break_ms:
        reasons.append("header_mismatch: break_ms_observed (record "
                       "%r != derived %r)"
                       % (record.get("break_ms_observed"),
                          derived_break_ms))
    return reasons


def api(worker, path, token, body=None):
    url = worker.rstrip("/") + path
    data = None
    headers = {"X-Machine-Token": token, "User-Agent": "captest-edge-tool"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise SystemExit("worker refused %s: %s %s" % (path, exc.code, detail))


def token_from(args):
    token = os.environ.get(args.token_env, "")
    if not token:
        raise SystemExit("environment variable %s is not set" % args.token_env)
    return token


# --------------------------------------------------------------- push
def compute_advance_message(release_dir):
    """Recompute the notice with the frozen engine, as the local
    presenter does (src/presenter.py _compute_feasibility_notice)."""
    root = release_dir.resolve()
    for _ in range(6):  # walk up to the capability-test project root
        if (root / "src" / "score.py").is_file():
            break
        root = root.parent
    sys.path.insert(0, str(root))
    from src import score  # the frozen engine, unmodified
    manifest = json.loads((release_dir / "manifest.json").read_text("utf-8"))
    scoring_inputs = json.loads((release_dir / "scoring-inputs.json").read_text("utf-8"))
    presentation = json.loads((release_dir / "presentation.json").read_text("utf-8"))
    release = {"scoring_inputs": scoring_inputs, "presentation": presentation}
    models, order = score.build_domain_models(release)
    result = score.screen_feasibility(models, order, score.ALPHA_DECISION)
    return result.get("advance_message"), manifest


def cmd_push(args):
    release_dir = Path(args.release)
    files = {}
    sums = {}
    sums_path = release_dir / "SHA256SUMS.txt"
    for line in sums_path.read_text("utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2:
            sums[parts[1]] = parts[0]
    for name in BUNDLE_FILES:
        text = (release_dir / name).read_text("utf-8")
        actual = sha256hex(text)
        if sums.get(name) and sums[name] != actual:
            raise SystemExit("local release does not verify: %s" % name)
        files[name] = text
    manifest = json.loads(files["manifest.json"])
    if manifest["files"]["presentation.json"] != sha256hex(files["presentation.json"]):
        raise SystemExit("local release does not verify: manifest/presentation")
    advance, _ = compute_advance_message(release_dir)
    committed = json.loads(files["screen-feasibility.json"]).get("advance_message")
    if advance != committed:
        raise SystemExit("computed advance message %r != committed %r"
                         % (advance, committed))
    res = api(args.worker, "/admin/bundle", token_from(args),
              {"files": files, "advance_message": advance})
    print(json.dumps(res, indent=2))
    return 0


# --------------------------------------------------------------- issue
def cmd_issue(args):
    if not args.label:
        raise SystemExit("issue requires --label (a name or word the "
                         "sitter chooses)")
    code = "%08d" % secrets.randbelow(100_000_000)
    salt = secrets.token_hex(8)
    code_hash = sha256hex("%s:%s" % (salt, code))
    res = api(args.worker, "/admin/issue-code", token_from(args),
              {"label": args.label, "salt": salt, "code_hash": code_hash})
    if not res.get("ok"):
        raise SystemExit("issue failed: %s" % res)
    print("Sitter code for %s: %s" % (args.label, code))
    print("Shown once. Only its salted hash was stored by the Worker.")
    return 0


# --------------------------------------------------------------- pull
def cmd_pull(args):
    token = token_from(args)
    inspection_only = getattr(args, "inspection_only", False)
    # Scoring pulls require --release (the independent reviewer R-2): without it the
    # manifest-hash and item-coverage checks were silently skipped.
    # The only escape is an explicitly non-scoring inspection pull,
    # which is stamped as such in the output dir and the custody log.
    if not args.release and not inspection_only:
        raise SystemExit("pull REFUSED — --release is required for a "
                         "scoring pull; pass --inspection-only for a "
                         "non-scoring inspection pull")
    record = api(args.worker, "/admin/runs/" + args.sitting, token)
    if not record.get("closed"):
        raise SystemExit("run record is not closed")
    # Pull-side anchors (the independent reviewer E-2): the close head recorded on the
    # sitting itself, fetched separately from the record under test,
    # and — when a release is named — that release's manifest hash.
    sittings = api(args.worker, "/admin/sittings", token)
    anchor = next((s for s in sittings.get("sittings", [])
                   if s.get("sitting_id") == args.sitting), None)
    anchor_head = anchor.get("close_head") if anchor else None
    expected_manifest = None
    if args.release:
        expected_manifest = sha256hex(
            (Path(args.release) / "manifest.json").read_text("utf-8"))
    reasons = verify_record(record, anchor_close_head=anchor_head,
                            expected_sitting_id=args.sitting,
                            expected_manifest_hash=expected_manifest)
    if reasons:
        raise SystemExit("run record REFUSED — " + "; ".join(reasons))
    # A voided sitting was annulled by an admin (the independent reviewer W-2): its record
    # verifies, but it is not a sitting anyone sat — a scoring pull
    # must never convert it into a scorer-ready run. Inspection pulls
    # may still fetch it, stamped INSPECTION-ONLY as usual.
    if record.get("close_reason") == "voided" and not inspection_only:
        raise SystemExit("run record REFUSED — voided_not_scorable: "
                         "close_reason is 'voided'; pull with "
                         "--inspection-only to inspect the annulled "
                         "record")
    responses = record["responses"]
    if args.release:
        pres = json.loads((Path(args.release) / "presentation.json").read_text("utf-8"))
        # The sitting must have been served THIS release's presentation
        # (the independent reviewer R-2): the genesis event's presentation hash must equal
        # the hash of the canonical release presentation.
        started_ev = record["events"][0] if record.get("events") else {}
        pres_hash = sha256hex(canonical(pres))
        if started_ev.get("presentation_sha256") != pres_hash:
            raise SystemExit(
                "run record REFUSED — presentation_hash_mismatch: "
                "sitting_started.presentation_sha256 %s != "
                "sha256(canonical(release presentation.json)) %s"
                % (started_ev.get("presentation_sha256"), pres_hash))
        expected = [it["item_id"] for d in pres["domains"] for it in d["items"]]
        if [r["item_id"] for r in responses] != expected:
            raise SystemExit("record responses do not cover the release presentation")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "responses.json").write_text(
        json.dumps({"responses": responses}, sort_keys=True, indent=2,
                   ensure_ascii=False) + "\n", "utf-8")
    (out / "confidence.json").write_text(
        json.dumps({"ratings": record["confidence"]}, sort_keys=True,
                   indent=2, ensure_ascii=False) + "\n", "utf-8")
    # Exactly the local presenter's run-meta shape; endorsement is null,
    # never presumed (presenter R-2 rule, carried to the edge unchanged).
    (out / "run-meta.json").write_text(
        json.dumps({"sitting_id": record["sitting_id"], "closed": True,
                    "device": record["device"],
                    "assumptions_endorsed": None,
                    "close_reason": record["close_reason"],
                    "invalid_domains": {}},
                   sort_keys=True, indent=2, ensure_ascii=False) + "\n", "utf-8")
    with (out / "events.jsonl").open("w", encoding="utf-8") as fh:
        for ev in record["events"]:
            fh.write(json.dumps(ev, sort_keys=True, ensure_ascii=False) + "\n")
    (out / "edge-run-record.json").write_text(
        json.dumps(record, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        "utf-8")
    # Identity custody (the independent reviewer N-1): whether the sitting's label was
    # admin-issued or merely self-asserted rides in a sidecar — the
    # frozen run-meta shape is untouched — and in the custody log.
    identity_source = record.get("identity_source")
    (out / "edge-identity.json").write_text(
        json.dumps({"sitting_id": record["sitting_id"],
                    "label": record["label"],
                    "identity_source": identity_source,
                    "identity_verified": identity_source == "admin"},
                   sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        "utf-8")
    if inspection_only:
        (out / "INSPECTION-ONLY.txt").write_text(
            "INSPECTION-ONLY pull — pulled without --release at %s. "
            "Not verified against a release; NOT usable for scoring.\n"
            % datetime.now(timezone.utc).isoformat(), "utf-8")
    # Custody log (the independent reviewer E-2): the pulled chain head and the record's
    # SHA-256, written on the machine at pull time, beside the run dir.
    entry = {"sitting_id": record["sitting_id"],
             "pulled_at": datetime.now(timezone.utc).isoformat(),
             "last_hash": record["last_hash"],
             "close_head": record["close_head"],
             "identity_source": identity_source,
             "inspection_only": bool(inspection_only),
             "record_sha256": sha256hex(canonical(record))}
    with (out.parent / "custody-log.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
    pauses = [e for e in record["events"] if e["type"] == "pause"]
    gaps = [e for e in record["events"]
            if e["type"] in ("resume", "checkin_gap")]
    print("run %s verified and written to %s" % (record["sitting_id"], out))
    print("  close_reason=%s  active=%d ms  wall=%d ms  pauses=%d  "
          "observed_gap_ms=%d"
          % (record["close_reason"], record["accumulated_active_ms"],
             record["total_wall_ms"], len(pauses),
             sum(e.get("observed_gap_ms", 0) for e in gaps)))
    print("  identity_source=%s (%s)"
          % (identity_source,
             "admin-issued" if identity_source == "admin"
             else "UNVERIFIED identity — label self-asserted"))
    if inspection_only:
        print("  INSPECTION-ONLY pull — not verified against a "
              "release; NOT usable for scoring")
    return 0


# --------------------------------------------------------------- void
def cmd_void(args):
    res = api(args.worker, "/admin/void/" + args.sitting,
              token_from(args), {})
    if not res.get("ok"):
        raise SystemExit("void failed: %s" % res)
    print("sitting %s voided (close_head=%s)"
          % (res["sitting_id"], res.get("close_head")))
    print("The void is recorded in the sitting's own hash chain; pull "
          "the record to verify it.")
    return 0


# --------------------------------------------------------------- publish-result
def _project_root():
    root = Path(__file__).resolve()
    for _ in range(6):  # walk up to the capability-test project root
        if (root / "src" / "score.py").is_file():
            return root
        root = root.parent
    raise SystemExit("cannot locate the capability-test project root")


def build_result_summary(scores):
    """The sitter-facing summary for one scored run, built from the
    frozen engine's scores.json with the frozen report module's own
    display helpers (imported read-only, never modified), so every
    number is formatted exactly as the full report formats it:
    per-domain one-decimal score with its descriptor band and display
    interval, the overall figure, and the practice-target lines
    including the advance message verbatim. Scores only — no item
    content, no item credits, no judge detail, no other sitter's data.
    """
    root = _project_root()
    sys.path.insert(0, str(root))
    from src import report as frozen_report  # frozen, unmodified
    decisions = json.loads(
        (root / "blueprint" / "jordan-decisions.json").read_text("utf-8"))
    mode = decisions.get("domain_display", "decimal")
    domains = []
    for domain in scores["domains"]:
        entry = {"domain": domain["domain"], "title": domain["title"]}
        if domain["status"] != "valid":
            entry["status"] = domain["status"]
            entry["status_note"] = domain.get("status_note")
        else:
            index_str, annotation = frozen_report.display_index(
                frozen_report.parse_frac(domain["placement"]),
                domain["clip"], mode)
            interval = domain["intervals"]["display"]
            lo_s, hi_s = frozen_report.outward_interval(
                frozen_report.parse_frac(interval["lo"]),
                frozen_report.parse_frac(interval["hi"]))
            entry.update({"status": "valid",
                          "band": domain["descriptor_band"],
                          "score": index_str, "annotation": annotation,
                          "interval": [lo_s, hi_s]})
        domains.append(entry)
    overall = None
    composite = scores.get("composite")
    if composite and scores.get("complete_profile"):
        value = frozen_report.parse_frac(composite["value"])
        lo_s, hi_s = frozen_report.outward_interval(
            frozen_report.parse_frac(composite["interval"]["lo"]),
            frozen_report.parse_frac(composite["interval"]["hi"]))
        if mode == "whole":
            shown = str(int(frozen_report.round_half_up(value, 0)))
        else:
            shown = frozen_report.fmt_tenth(
                frozen_report.round_half_up(value, 1))
        overall = {"score": shown, "interval": [lo_s, hi_s]}
    practice = None
    feasibility = scores.get("feasibility") or {}
    target = scores.get("practice_target") or {}
    if feasibility.get("advance_message") or target.get("label"):
        practice = {"advance_message": feasibility.get("advance_message"),
                    "label": target.get("label"),
                    "probe_checks": target.get("probe_checks")}
        if practice["label"] == "No missed task to nominate.":
            # The frozen report prints this label alone, with no
            # probe-checks line; mirror it.
            practice["probe_checks"] = None
    return {"sitting_id": scores["sitting_id"],
            "form_id": scores["form_id"],
            "domains": domains, "overall": overall, "practice": practice}


def cmd_publish_result(args):
    token = token_from(args)
    run_dir = Path(args.run)
    record_path = run_dir / "edge-run-record.json"
    scores_path = run_dir / "scores.json"
    if not record_path.is_file() or not scores_path.is_file():
        raise SystemExit("publish-result REFUSED — the scored run dir "
                         "must contain edge-run-record.json (from a "
                         "verified pull) and scores.json (from the "
                         "frozen engine)")
    record = json.loads(record_path.read_text("utf-8"))
    scores = json.loads(scores_path.read_text("utf-8"))
    # Verify BEFORE uploading anything: the pulled record must pass
    # the full pull-side verification against the named release, with
    # the sitting's own recorded close head as the anchor (the independent reviewer E-2).
    sittings = api(args.worker, "/admin/sittings", token)
    anchor = next((s for s in sittings.get("sittings", [])
                   if s.get("sitting_id") == args.sitting), None)
    anchor_head = anchor.get("close_head") if anchor else None
    expected_manifest = sha256hex(
        (Path(args.release) / "manifest.json").read_text("utf-8"))
    reasons = verify_record(record, anchor_close_head=anchor_head,
                            expected_sitting_id=args.sitting,
                            expected_manifest_hash=expected_manifest)
    if reasons:
        raise SystemExit("publish-result REFUSED — run record failed "
                         "verification: " + "; ".join(reasons))
    if record.get("close_reason") == "voided":
        raise SystemExit("publish-result REFUSED — voided_not_scorable: "
                         "a voided sitting has no result to publish")
    if scores.get("sitting_id") != args.sitting:
        raise SystemExit("publish-result REFUSED — scores.json is for "
                         "sitting %s, not %s"
                         % (scores.get("sitting_id"), args.sitting))
    if scores.get("release_manifest_sha256") != expected_manifest:
        raise SystemExit("publish-result REFUSED — scores.json was not "
                         "produced against the named release (release "
                         "manifest hash mismatch)")
    summary = build_result_summary(scores)
    res = api(args.worker, "/admin/publish-result", token,
              {"sitting_id": args.sitting, "summary": summary,
               "replace": bool(args.replace)})
    if not res.get("ok"):
        raise SystemExit("publish failed: %s" % res)
    if res.get("already_published"):
        print("result for sitting %s already published with identical "
              "scores; nothing changed" % args.sitting)
    elif res.get("replaced"):
        print("result for sitting %s REPLACED (--replace) and published"
              % args.sitting)
    else:
        print("result for sitting %s published" % args.sitting)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="captest_edge")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("push", "issue", "pull", "void", "publish-result"):
        p = sub.add_parser(name)
        p.add_argument("--worker", required=True)
        p.add_argument("--token-env", default="MACHINE_TOKEN")
        if name == "push":
            p.add_argument("--release", required=True)
        elif name == "issue":
            p.add_argument("--label",
                           help="sitter label: a name or word the sitter "
                                "chooses (not case sensitive)")
            p.add_argument("--email", dest="label",
                           help=argparse.SUPPRESS)  # pre-ruling alias
        elif name == "void":
            p.add_argument("--sitting", required=True)
        elif name == "publish-result":
            p.add_argument("--sitting", required=True)
            p.add_argument("--run", required=True,
                           help="scored run dir (edge-run-record.json "
                                "+ scores.json)")
            p.add_argument("--release", required=True)
            p.add_argument("--replace", action="store_true",
                           help="replace an already-published result "
                                "whose scores disagree with the new one")
        else:
            p.add_argument("--sitting", required=True)
            p.add_argument("--out", required=True)
            p.add_argument("--release")
            p.add_argument("--inspection-only", action="store_true",
                           help="non-scoring inspection pull; skips the "
                                "--release requirement and stamps the "
                                "output INSPECTION-ONLY")
    args = parser.parse_args(argv)
    return {"push": cmd_push, "issue": cmd_issue, "pull": cmd_pull,
            "void": cmd_void,
            "publish-result": cmd_publish_result}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
