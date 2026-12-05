"use strict";
/* Feed an envelope captured from the REAL captest_edge.py push CLI
 * (see validate_fixture.py) into the REAL EdgeCore ingest path.
 * Usage: node validate_ingest.mjs <envelope.json>
 * Exit 0 = fixture bundle accepted, corrupted copies refused. */
import { EdgeCore } from "../worker/src/core.js";
import { readFileSync } from "node:fs";

class MemoryStore {
  constructor() { this.map = new Map(); }
  async get(k) { return this.map.has(k) ? structuredClone(this.map.get(k)) : null; }
  async put(k, v) { this.map.set(k, structuredClone(v)); }
}

let failures = 0;
function check(name, cond, extra = "") {
  if (cond) { console.log("PASS  " + name); }
  else { failures += 1; console.log("FAIL  " + name + (extra ? " — " + extra : "")); }
}

const envelope = JSON.parse(readFileSync(process.argv[2], "utf8"));
const core = new EdgeCore(new MemoryStore(), () => 1_700_000_000_000);

const good = await core.ingestBundle(envelope);
check("EdgeCore accepts the fixture bundle the CLI produced",
      good.ok === true, JSON.stringify(good));
check("accepted bundle reports the fixture form_id",
      good.form_id === "battery-fixture", JSON.stringify(good));
const stored = await core._bundle();
check("stored bundle re-verifies (_verifyBundle)",
      stored && (await core._verifyBundle(stored)) === true);

const corrupt = structuredClone(envelope);
corrupt.files["presentation.json"] =
  corrupt.files["presentation.json"].replace(
    "What shape comes next in the pattern?", "What SHAPE comes next in the pattern?");
if (corrupt.files["presentation.json"] === envelope.files["presentation.json"]) {
  corrupt.files["presentation.json"] += " ";
}
const bad1 = await core.ingestBundle(corrupt);
check("EdgeCore refuses a corrupted presentation (sums mismatch)",
      bad1.ok === false && /SHA256SUMS mismatch/.test(bad1.error || ""),
      JSON.stringify(bad1));

const mismatch = structuredClone(envelope);
mismatch.advance_message = "some other notice";
const bad2 = await core.ingestBundle(mismatch);
check("EdgeCore refuses an advance-message mismatch",
      bad2.ok === false && /advance_message/.test(bad2.error || ""),
      JSON.stringify(bad2));

console.log(failures === 0 ? "\nALL INGEST CHECKS PASSED"
                           : "\n" + failures + " INGEST CHECK(S) FAILED");
process.exit(failures === 0 ? 0 : 1);
