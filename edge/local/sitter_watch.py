#!/usr/bin/env python3
"""Sitter-count watcher for the capability-test edge site (stdlib only).

Jordan's ruling (2026-12-02, revised same night): count FINISHED
sitters on a 15-minute cadence; at 5 finished sitters, disallow new
sitters until he reopens registration manually.
This script is the counting half — a scheduler runs it every
15 minutes. The gate itself lives in the Worker's Durable
Object (GET/POST /admin/registration, machine credential only): while
closed, the Worker refuses self-issue and the starting of any NEW
sitting, and everything else (in-progress sittings, sign-in, status /
results screens, all admin paths) is untouched.

Count rule: sittings that FINISHED — closed with reason completed,
early_end, or timeout — EXCLUDING our own test records: the two
legacy dummy records (labels dummy-inspection@wardenlog.org and
dummy-usability@wardenlog.org) and the security audit's two probe
sittings (by sitting ID). Open, voided, and test sittings never
count toward the gate.

The machine token is read from ~/.config/captest-edge/machine-token
and is never printed. Output is a single line:

  OK count=<n> gate=<open|closed>     below the threshold
  ALREADY_CLOSED count=<n>            at/over threshold, gate already shut
  TRIPPED count=<n> gate=closed verified
                                      this run closed the gate and
                                      re-read both endpoints to prove it
  REOPENED count=<n> gate=open verified   (--reopen, manual use only)

Exit 0 on all handled paths; nonzero only on transport/API failure
(including a trip or reopen that fails to verify on re-read).

Usage:
  python3 sitter_watch.py [--worker https://intelligence.wardenlog.org]
  python3 sitter_watch.py --reopen
"""

import argparse
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

THRESHOLD = 5
TOKEN_FILE = Path.home() / ".config" / "captest-edge" / "machine-token"
DEFAULT_WORKER = "https://intelligence.wardenlog.org"

# The two legacy dummy records from the build phase (see module doc).
DUMMY_LABELS = frozenset({
    "dummy-inspection@wardenlog.org",
    "dummy-usability@wardenlog.org",
})

# Test sittings created by our own security audit probes (2026-12-02);
# excluded by sitting ID so the count reflects real sitters only.
TEST_SITTING_IDS = frozenset({
    "0e1421e2925f",  # audit alpha dec3 (voided by the auditor)
    "9a0b1fab13dd",  # audit gamma dec3 (closed early_end by the auditor)
})


# Close reasons that mean the sitter finished and submitted a record.
FINISHED_REASONS = frozenset({"completed", "early_end", "timeout"})


def count_sittings(sittings):
    """The watcher count: FINISHED sittings only (closed with a
    completion reason), excluding the two legacy dummy records and
    our own audit-probe sittings. Pure function of the
    /admin/sittings list — the harness tests it directly against a
    fixture list."""
    return sum(1 for s in sittings
               if s.get("label") not in DUMMY_LABELS
               and s.get("sitting_id") not in TEST_SITTING_IDS
               and s.get("closed")
               and s.get("close_reason") in FINISHED_REASONS)


def _request(worker, path, token, body=None):
    url = worker.rstrip("/") + path
    headers = {"X-Machine-Token": token, "User-Agent": "captest-edge-tool"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data else "GET")
    # The egress proxy intermittently drops urllib connections
    # (RemoteDisconnected, several times on 2026-12-02/03); retry
    # transport failures with backoff before declaring an API failure.
    last_exc = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (http.client.HTTPException, ConnectionError,
                urllib.error.URLError) as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(2 ** attempt)
    raise last_exc


def read_state(worker, token):
    sittings = _request(worker, "/admin/sittings", token)
    registration = _request(worker, "/admin/registration", token)
    return count_sittings(sittings.get("sittings", [])), \
        bool(registration.get("open"))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sitter_watch")
    parser.add_argument("--worker", default=DEFAULT_WORKER)
    parser.add_argument("--reopen", action="store_true",
                        help="manual use only: reopen registration and "
                             "verify the gate is open")
    args = parser.parse_args(argv)
    try:
        token = TOKEN_FILE.read_text("utf-8").strip()
    except OSError as exc:
        print("sitter_watch: cannot read machine token: %s" % exc,
              file=sys.stderr)
        return 1
    if not token:
        print("sitter_watch: machine token file is empty", file=sys.stderr)
        return 1
    try:
        count, is_open = read_state(args.worker, token)
        if args.reopen:
            res = _request(args.worker, "/admin/registration", token,
                           {"open": True})
            if not res.get("ok"):
                print("sitter_watch: reopen refused: %s" % res,
                      file=sys.stderr)
                return 1
            count, is_open = read_state(args.worker, token)
            if not is_open:
                print("sitter_watch: reopen did not verify — gate still "
                      "closed", file=sys.stderr)
                return 1
            print("REOPENED count=%d gate=open verified" % count)
            return 0
        if count >= THRESHOLD and is_open:
            res = _request(args.worker, "/admin/registration", token,
                           {"open": False})
            if not res.get("ok"):
                print("sitter_watch: gate close refused: %s" % res,
                      file=sys.stderr)
                return 1
            # Verify against a fresh read of BOTH endpoints — the trip
            # counts only when the world actually changed.
            count, is_open = read_state(args.worker, token)
            if is_open:
                print("sitter_watch: trip did not verify — gate still "
                      "open", file=sys.stderr)
                return 1
            print("TRIPPED count=%d gate=closed verified" % count)
            return 0
        if count >= THRESHOLD:
            print("ALREADY_CLOSED count=%d" % count)
            return 0
        print("OK count=%d gate=%s" % (count, "open" if is_open else "closed"))
        return 0
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print("sitter_watch: API failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
