#!/usr/bin/env python3
"""Cross-check: convert the harness's edge run record with the REAL
machine-side tool code (edge/local/captest_edge.py, its api() stubbed
to the fixture), then feed the converted run dir to the FROZEN scoring
engine's loader (src/score.py load_run, unmodified). Exit 0 = pass.
Run after tests/harness.mjs."""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # capability-test/
RECORD = HERE / "fixtures-out" / "run-record.json"

spec = importlib.util.spec_from_file_location(
    "captest_edge", HERE.parent / "local" / "captest_edge.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

record = json.loads(RECORD.read_text("utf-8"))
assert tool.verify_chain(record), "Python chain verification failed"
print("PASS  python hash-chain verification of the edge record")

# Full pull-side verification (the independent reviewer E-1/E-2): the unmutated record is
# accepted, and each of the independent reviewer's demonstrated mutations is refused with a
# named reason.
import copy
anchor = record["close_head"]
assert tool.verify_record(record, anchor_close_head=anchor,
                          expected_sitting_id=record["sitting_id"]) == []
print("PASS  python full record verification accepts the genuine record")

mut = copy.deepcopy(record)
mut["responses"][0]["answer"] = {"selected_index": 3}
assert any("answer" in r for r in tool.verify_record(mut, anchor_close_head=anchor))
print("PASS  python verifier refuses an edited answer (E-1)")

mut = copy.deepcopy(record)
mut["confidence"][next(iter(mut["confidence"]))] = 100
assert tool.verify_record(mut, anchor_close_head=anchor)
print("PASS  python verifier refuses an edited confidence rating (E-1)")

mut = copy.deepcopy(record)
mut["close_reason"] = "completed"
assert tool.verify_record(mut, anchor_close_head=anchor)
print("PASS  python verifier refuses an edited close_reason (E-1)")

mut = copy.deepcopy(record)
mut["events"] = mut["events"][:-3]
mut["last_hash"] = mut["events"][-1]["hash"]
assert tool.verify_record(mut, anchor_close_head=anchor)
print("PASS  python verifier refuses a truncated tail (E-2)")

# A genuine pre-fix record: no close_head, no per-answer hashes, no
# ratings maps, no closure digests — re-chained in the old format so
# its chain is internally consistent, as the two live dummy records are.
legacy = copy.deepcopy(record)
legacy.pop("close_head", None)
for ev in legacy["events"]:
    ev.pop("answer_sha256", None)
    ev.pop("ratings", None)
    if ev.get("type") == "sitting_closed":
        for k in ("responses_sha256", "confidence_sha256", "scored_sha256",
                  "accumulated_active_ms"):
            ev.pop(k, None)
    if ev.get("type") == "sitting_started":
        for k in ("label", "form_id", "presentation_sha256"):
            ev.pop(k, None)
prev = tool.chain_genesis(legacy["sitting_id"], legacy["manifest_hash"])
for ev in legacy["events"]:
    ev["prev_hash"] = prev
    rest = {k: v for k, v in ev.items() if k != "hash"}
    ev["hash"] = tool.sha256hex(prev + "\n" + tool.canonical(rest))
    prev = ev["hash"]
legacy["last_hash"] = prev
assert tool.verify_chain(legacy), "legacy fixture must be chain-consistent"
reasons = tool.verify_record(legacy)
assert reasons and reasons[0].startswith("legacy_unbound"), reasons
print("PASS  python verifier names a pre-fix record legacy/unbound")


def _fake_api(worker, path, token, body=None):
    if path.startswith("/admin/sittings"):
        return {"sittings": [{"sitting_id": record["sitting_id"],
                              "close_head": record["close_head"],
                              "last_hash": record["last_hash"]}]}
    return record


# R-1 probes: header fields are re-derived from the events, not
# trusted — editing any of them is refused with a named reason.
for field, value in (("device", "other-device"),
                     ("pause_count", 99),
                     ("paused_gap_ms_observed", 1),
                     ("break_count", 99),
                     ("break_ms_observed", 1),
                     ("total_wall_ms", 1)):
    mut = copy.deepcopy(record)
    mut[field] = value
    rs = tool.verify_record(mut, anchor_close_head=anchor)
    assert any(r.startswith("header_mismatch: " + field) for r in rs), (field, rs)
print("PASS  python verifier re-derives header fields from events (R-1)")

tool.api = _fake_api
os.environ["CONVERT_CHECK_TOKEN"] = "fixture"

# R-2: a pull with neither --release nor --inspection-only is refused
# before any download happens.
out = Path(tempfile.mkdtemp(prefix="captest-run-"))
args = SimpleNamespace(sitting=record["sitting_id"], out=str(out),
                       release=None, inspection_only=False,
                       worker="fixture", token_env="CONVERT_CHECK_TOKEN")
try:
    tool.cmd_pull(args)
    raise AssertionError("cmd_pull accepted a pull without --release")
except SystemExit as exc:
    assert "--release is required" in str(exc), str(exc)
print("PASS  cmd_pull requires --release for a scoring pull (R-2)")

# The main conversion runs as an explicit inspection pull.
args = SimpleNamespace(sitting=record["sitting_id"], out=str(out),
                       release=None, inspection_only=True,
                       worker="fixture", token_env="CONVERT_CHECK_TOKEN")
tool.cmd_pull(args)
assert (out / "INSPECTION-ONLY.txt").is_file(), "inspection pull not stamped"
print("PASS  inspection-only pull is stamped INSPECTION-ONLY (R-2)")
ident = json.loads((out / "edge-identity.json").read_text("utf-8"))
assert ident["identity_source"] == "admin" and ident["identity_verified"] is True
print("PASS  pull writes the identity-source sidecar (N-1)")

# R-2: a scoring pull against the fixture release verifies the
# record's genesis presentation hash against the release itself.
release_dir = Path(tempfile.mkdtemp(prefix="captest-release-"))
for name in ("presentation.json", "manifest.json"):
    (release_dir / name).write_text((HERE / "fixtures-out" / name).read_text("utf-8"), "utf-8")
out2 = Path(tempfile.mkdtemp(prefix="captest-run-"))
args2 = SimpleNamespace(sitting=record["sitting_id"], out=str(out2),
                        release=str(release_dir), inspection_only=False,
                        worker="fixture", token_env="CONVERT_CHECK_TOKEN")
tool.cmd_pull(args2)
assert not (out2 / "INSPECTION-ONLY.txt").exists(), "scoring pull stamped"
print("PASS  scoring pull against the served release verifies (R-2)")

# W-2: a voided record verifies, but a SCORING pull must refuse it as
# voided_not_scorable; only an inspection pull may fetch it.
voided = json.loads((HERE / "fixtures-out" / "voided-run-record.json")
                    .read_text("utf-8"))
assert tool.verify_record(voided, anchor_close_head=voided["close_head"],
                          expected_sitting_id=voided["sitting_id"]) == []
print("PASS  the voided fixture record itself verifies (W-2)")


def _fake_api_voided(worker, path, token, body=None):
    if path.startswith("/admin/sittings"):
        return {"sittings": [{"sitting_id": voided["sitting_id"],
                              "close_head": voided["close_head"],
                              "last_hash": voided["last_hash"]}]}
    return voided


tool.api = _fake_api_voided
out3 = Path(tempfile.mkdtemp(prefix="captest-run-"))
try:
    tool.cmd_pull(SimpleNamespace(
        sitting=voided["sitting_id"], out=str(out3),
        release=str(release_dir), inspection_only=False,
        worker="fixture", token_env="CONVERT_CHECK_TOKEN"))
    raise AssertionError("cmd_pull accepted a voided record for scoring")
except SystemExit as exc:
    assert "voided_not_scorable" in str(exc), str(exc)
print("PASS  scoring pull refuses a voided record as voided_not_scorable (W-2)")
tool.cmd_pull(SimpleNamespace(
    sitting=voided["sitting_id"], out=str(out3), release=None,
    inspection_only=True, worker="fixture",
    token_env="CONVERT_CHECK_TOKEN"))
assert (out3 / "INSPECTION-ONLY.txt").is_file(), "voided inspection pull not stamped"
print("PASS  inspection pull still fetches the voided record (W-2)")
tool.api = _fake_api

# ---------------------------------------------------------------
# publish-result: the sitter-facing summary is built from the frozen
# engine's scores.json with the frozen report's own formatting, and
# the publish command verifies the pulled record against the release
# before uploading anything.
e2e_scores = json.loads((ROOT / "tests" / "fixtures" / "e2e" / "scores.json")
                        .read_text("utf-8"))
summary = tool.build_result_summary(e2e_scores)
assert len(summary["domains"]) == 9, summary["domains"]
assert all(d["status"] == "valid" and d["band"] and d["score"]
           and len(d["interval"]) == 2 for d in summary["domains"])
assert summary["overall"] and summary["overall"]["score"]
assert summary["practice"]["advance_message"] == (
    "This form can nominate practice targets but cannot resolve a "
    "unique weakest domain")
print("PASS  summary builder emits 9 domain lines, overall, verbatim advance message")

def _all_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _all_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _all_keys(v)

forbidden = {"items", "credit_pattern", "sentence", "attainable",
             "ticks", "ticks_total", "model_check", "admin_log"}
assert not (set(_all_keys(summary)) & forbidden), set(_all_keys(summary))
assert "D11-R1" not in json.dumps(summary), "item ids must not reach the summary"
print("PASS  summary carries scores only — no item content, no judge detail")

# The summary's numbers are the frozen report's own: render the full
# report from the same scores and check the D1 line agrees.
sys.path.insert(0, str(ROOT))
from src import report as frozen_report
decisions = json.loads((ROOT / "blueprint" / "jordan-decisions.json")
                       .read_text("utf-8"))
rendered = frozen_report.render(e2e_scores, decisions)
d1 = summary["domains"][0]
d1_line = next(l for l in rendered.splitlines()
               if l.startswith(d1["title"] + " | placement near"))
assert "placement near %s" % d1["band"] in d1_line, d1_line
assert "| %s/10 criterion index" % d1["score"] in d1_line, d1_line
assert "[%s\u2013%s]" % tuple(d1["interval"]) in d1_line, d1_line
comp_line = next(l for l in rendered.splitlines()
                 if l.startswith("Equal-weight capability index"))
assert "%s/10" % summary["overall"]["score"] in comp_line, comp_line
print("PASS  summary numbers match the frozen report's own presentation")

pub_scores = copy.deepcopy(e2e_scores)
pub_scores["sitting_id"] = record["sitting_id"]
pub_scores["release_manifest_sha256"] = tool.sha256hex(
    (release_dir / "manifest.json").read_text("utf-8"))
pub_run = Path(tempfile.mkdtemp(prefix="captest-scored-"))
(pub_run / "edge-run-record.json").write_text(
    json.dumps(record, indent=2) + "\n", "utf-8")
(pub_run / "scores.json").write_text(
    json.dumps(pub_scores, indent=2) + "\n", "utf-8")
published = {}

def _fake_api_publish(worker, path, token, body=None):
    if path.startswith("/admin/sittings"):
        return {"sittings": [{"sitting_id": record["sitting_id"],
                              "close_head": record["close_head"],
                              "last_hash": record["last_hash"]}]}
    if path == "/admin/publish-result":
        published.update(body)
        return {"ok": True, "sitting_id": body["sitting_id"],
                "already_published": False, "replaced": False}
    raise AssertionError("unexpected path " + path)

tool.api = _fake_api_publish
rc = tool.cmd_publish_result(SimpleNamespace(
    sitting=record["sitting_id"], run=str(pub_run),
    release=str(release_dir), replace=False, worker="fixture",
    token_env="CONVERT_CHECK_TOKEN"))
assert rc == 0 and published["sitting_id"] == record["sitting_id"]
assert len(published["summary"]["domains"]) == 9
assert published["summary"]["practice"]["advance_message"] == (
    "This form can nominate practice targets but cannot resolve a "
    "unique weakest domain")
print("PASS  publish-result verifies the record and uploads the summary")

bad_scores = copy.deepcopy(pub_scores)
bad_scores["release_manifest_sha256"] = "0" * 64
(pub_run / "scores.json").write_text(
    json.dumps(bad_scores, indent=2) + "\n", "utf-8")
try:
    tool.cmd_publish_result(SimpleNamespace(
        sitting=record["sitting_id"], run=str(pub_run),
        release=str(release_dir), replace=False, worker="fixture",
        token_env="CONVERT_CHECK_TOKEN"))
    raise AssertionError("publish-result accepted scores from another release")
except SystemExit as exc:
    assert "not produced against the named release" in str(exc), str(exc)
print("PASS  publish-result refuses scores produced against another release")
(pub_run / "scores.json").write_text(
    json.dumps(pub_scores, indent=2) + "\n", "utf-8")
tool.api = _fake_api

# ... and refuses a release whose presentation differs from the one
# the sitting was served (genesis presentation hash mismatch).
pres = json.loads((release_dir / "presentation.json").read_text("utf-8"))
pres["domains"][0]["items"][0]["prompt"] = "a different prompt"
(release_dir / "presentation.json").write_text(json.dumps(pres), "utf-8")
try:
    tool.cmd_pull(args2)
    raise AssertionError("cmd_pull accepted a mismatched release presentation")
except SystemExit as exc:
    assert "presentation_hash_mismatch" in str(exc), str(exc)
print("PASS  scoring pull refuses a presentation the sitting was not served (R-2)")

# cmd_pull itself refuses a truncated record, with a named reason.
trunc = copy.deepcopy(record)
trunc["events"] = trunc["events"][:-1]
trunc["last_hash"] = trunc["events"][-1]["hash"]
tool.api = lambda w, p, t, body=None: (
    _fake_api(w, p, t) if p.startswith("/admin/sittings") else trunc)
try:
    tool.cmd_pull(SimpleNamespace(
        sitting=record["sitting_id"], out=str(out), release=None,
        inspection_only=True, worker="fixture",
        token_env="CONVERT_CHECK_TOKEN"))
    raise AssertionError("cmd_pull accepted a truncated record")
except SystemExit as exc:
    assert "REFUSED" in str(exc), str(exc)
print("PASS  cmd_pull refuses a truncated record with a named reason (E-2)")
tool.api = _fake_api

for name in ("responses.json", "confidence.json", "run-meta.json", "events.jsonl"):
    assert (out / name).is_file(), "missing converted file " + name
print("PASS  conversion wrote responses/confidence/run-meta/events files")

meta = json.loads((out / "run-meta.json").read_text("utf-8"))
assert meta["assumptions_endorsed"] is None, "endorsement must stay null"
assert meta["closed"] is True and meta["close_reason"] == "timeout"
print("PASS  run-meta carries assumptions_endorsed: null (never presumed)")

sys.path.insert(0, str(ROOT))
from src import score  # frozen engine, unmodified
run = score.load_run(out)
assert run["meta"]["sitting_id"] == record["sitting_id"]
assert len(run["responses"]) == len(record["responses"]) == 10
print("PASS  frozen src.score.load_run accepts the converted run dir")
print("ALL CONVERSION CHECKS PASSED")
