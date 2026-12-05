#!/usr/bin/env python3
"""Validate edge/fixtures/fixture-release/ end to end, locally only.

1. Replicates captest_edge.py cmd_push's local verification (SHA256SUMS
   entries, manifest presentation pin, frozen-engine advance message vs
   the committed screen-feasibility.json).
2. Loads the fixture dir through src/score.py's load_release (the full
   release-shape check).
3. Runs the REAL captest_edge.py push CLI against a local mock HTTP
   server on 127.0.0.1 (nothing leaves this machine; the dummy token is
   a fixture string), captures the exact envelope the CLI sends, and
   feeds it to the real EdgeCore via validate_ingest.mjs: the fixture
   bundle must be ACCEPTED and corrupted copies REFUSED.

Exit 0 = all checks passed.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
FIXTURE = HERE / "fixture-release"
CAPTURE_DIR = HERE / "fixtures-out"
CAPTURE = CAPTURE_DIR / "envelope.json"
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "edge" / "local"))

failures = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else " — " + extra))
    if not cond:
        failures.append(name)


def main():
    import captest_edge
    from src import score

    # ---- 1. cmd_push's local verification, replicated step for step
    files, sums = {}, {}
    for line in (FIXTURE / "SHA256SUMS.txt").read_text("utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2:
            sums[parts[1]] = parts[0]
    ok = True
    for name in captest_edge.BUNDLE_FILES:
        text = (FIXTURE / name).read_text("utf-8")
        if sums.get(name) and sums[name] != captest_edge.sha256hex(text):
            ok = False
        files[name] = text
    check("SHA256SUMS entries verify for all bundle files", ok)
    manifest = json.loads(files["manifest.json"])
    check("manifest pins presentation.json",
          manifest["files"]["presentation.json"]
          == captest_edge.sha256hex(files["presentation.json"]))
    check("manifest purpose/form/version are the fixture's",
          manifest["purpose"] == "battery"
          and manifest["form_id"] == "battery-fixture"
          and manifest["version"] == "fixture-v1")
    advance, _ = captest_edge.compute_advance_message(FIXTURE)
    committed = json.loads(files["screen-feasibility.json"]).get("advance_message")
    check("frozen-engine advance message == committed feasibility message",
          advance == committed, "%r != %r" % (advance, committed))

    # ---- 2. full release-shape load through the frozen engine
    try:
        rel = score.load_release(FIXTURE)
        check("src.score.load_release accepts the fixture release",
              rel["form_id"] == "battery-fixture" and rel["purpose"] == "battery")
    except Exception as exc:  # ScoreError or worse — report, don't hide
        check("src.score.load_release accepts the fixture release", False, str(exc))

    # ---- 3. real CLI push against a local mock server
    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen["path"] = self.path
            seen["token"] = self.headers.get("X-Machine-Token")
            CAPTURE.write_bytes(body)
            payload = b'{"ok": true, "mock": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = dict(os.environ, MACHINE_TOKEN="dummy-fixture-token")
    proc = subprocess.run(
        [sys.executable, str(PROJECT / "edge" / "local" / "captest_edge.py"),
         "push", "--release", str(FIXTURE),
         "--worker", "http://127.0.0.1:%d" % port,
         "--token-env", "MACHINE_TOKEN"],
        capture_output=True, text=True, env=env)
    server.shutdown()
    check("captest_edge.py push (real CLI, mock target) exits 0",
          proc.returncode == 0, proc.stderr.strip()[-300:])
    check("CLI posted the bundle envelope to /admin/bundle",
          seen.get("path") == "/admin/bundle" and CAPTURE.is_file())
    envelope = json.loads(CAPTURE.read_text("utf-8"))
    check("envelope carries exactly the four bundle files + advance_message",
          sorted(envelope["files"]) == sorted(captest_edge.BUNDLE_FILES)
          and envelope["advance_message"] == committed)

    # ---- 4. the captured envelope through the real EdgeCore
    node = subprocess.run(
        ["node", str(HERE / "validate_ingest.mjs"), str(CAPTURE)],
        capture_output=True, text=True)
    print(node.stdout, end="")
    check("EdgeCore ingest accept/refuse suite passes", node.returncode == 0,
          node.stderr.strip()[-300:])

    print("\n" + ("ALL FIXTURE CHECKS PASSED" if not failures
                  else "%d CHECK(S) FAILED" % len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
