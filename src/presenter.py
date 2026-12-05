"""Capability-test local presenter (Gate 4).

Serves the committed presentation one item per screen with zero feedback:
no correctness signals, no live scoring, no answer keys anywhere in served
payloads, and response-independent state shapes. Implements the design consultant Q6 /
the site builder "Local presenter and dry run" fixed strings and behaviour:

  * server-side durable per-sitting record (sitting ID, manifest hash,
    wall-clock start/deadline, screen state, lock state), written atomically;
  * 90:00 hard deadline enforced server-side (commits at elapsed >= 90:00
    are rejected; commits on a different local calendar day are rejected);
  * commit-once semantics: duplicate or stale submissions restore the
    authoritative position and never create a second mark;
  * confidence screen after each domain's fifth commit, 0/25/50/75/100
    choices, auto-lock at 30 seconds saving selections already entered;
  * D2-only calculator flag on item payloads;
  * fail closed: a manifest/presentation hash failure at any advance shows
    "Administration interrupted." and blocks further commits.

presentation.json format (committed, read-only; contains NO keys):
    {"form_id": ..., "purpose": "battery",
     "domains": [{"domain": "D1", "title": ..., "items": [
        {"item_id": ..., "rung": "R1", "facet": ..., "stimulus": ...,
         "prompt": ..., "aid": "none" | "calculator" | "scratch paper",
         "control": {"type": "single_select", "options": [str, ...]} |
                    {"type": "short_answer"} |
                    {"type": "two_fields", "fields": ["A", "B"]}}]}]}

CLI:
    python -m src.presenter --release <dir> --sittings <dir> [--host 127.0.0.1] [--port 8765]
"""

import argparse
import hashlib
import json
import sys
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEADLINE_S = 90 * 60
CONFIDENCE_TIMEOUT_S = 30

START_INSTRUCTIONS = ("You have 90 minutes, including breaks. Work "
                      "independently. Use the supplied calculator in the "
                      "quantitative domain. You may use blank scratch paper "
                      "throughout. Use no other aids. Submit locks each "
                      "answer. You can choose \u2018I don\u2019t know\u2019. "
                      "Breaks are available between domains. The clock keeps "
                      "running.")
EXPECTATION = ("NO RELIABLE WEAKEST is the expected outcome of this short "
               "test. You can still leave with a task to practise. A fresh "
               "probe can check whether the difficulty repeats.")
HONOUR_FOOTER = ("self-administered under an honour protocol; no technical "
                 "barrier to assistance existed")
CLARIFICATION_RESPONSE = ("Use the item as written. You may submit your "
                          "answer or choose \u2018I don\u2019t know\u2019.")
EMPTY_SUBMISSION = "Enter an answer or choose \u2018I don\u2019t know\u2019."
CONFIDENCE_PROMPT = ("How likely is each answer to earn full credit? Choose "
                     "0%, 25%, 50%, 75%, or 100% for each answer. You may "
                     "leave any blank.")
CONFIDENCE_CHOICES = [0, 25, 50, 75, 100]
SITTING_CLOSED = "Sitting closed."
ADMIN_INTERRUPTED = "Administration interrupted."
HONOUR_CHECK_QUESTION = "Explain how you reached your submitted answer."


def _score_module():
    """Lazy import of the scoring engine (R-1 feasibility computation)."""
    try:
        from src import score
    except ImportError:  # running as a loose script inside src/
        import score
    return score


def honour_check_item(manifest_hash, submitted_r5_ids):
    """Q6 sampler: smallest SHA-256 of UTF-8 'manifestHash|itemID' among
    submitted R5 IDs; ties broken by numeric domain ID. submitted_r5_ids is
    a list of (item_id, domain_id). Returns the selected item_id or None."""
    best = None
    for item_id, domain_id in submitted_r5_ids:
        digest = hashlib.sha256(
            ("%s|%s" % (manifest_hash, item_id)).encode("utf-8")).hexdigest()
        key = (digest, int(domain_id[1:]))
        if best is None or key < best[0]:
            best = (key, item_id)
    return best[1] if best else None


def _answer_present(answer):
    """Presence validation only (Q6): never content or semantic validity."""
    if answer is None:
        return False
    if isinstance(answer, dict):
        if "selected_index" in answer:
            return answer["selected_index"] is not None
        if "text" in answer:
            return bool(str(answer["text"]).strip())
        if "fields" in answer:
            return any(bool(str(v).strip()) for v in answer["fields"].values())
        return False
    return bool(str(answer).strip())


class PresenterCore:
    """The zero-feedback sitting state machine. now_fn is injectable."""

    def __init__(self, release_dir, sittings_dir, now_fn=time.time):
        self.release_dir = Path(release_dir)
        self.sittings_dir = Path(sittings_dir)
        self.sittings_dir.mkdir(parents=True, exist_ok=True)
        self.now_fn = now_fn
        self.broken = None
        self.presentation = None
        self.manifest_hash = None
        self.feasibility_notice = None
        self._load_release()

    # ------------------------------------------------------------ release
    def _verify_presentation(self):
        manifest_path = self.release_dir / "manifest.json"
        pres_path = self.release_dir / "presentation.json"
        if not manifest_path.is_file() or not pres_path.is_file():
            return False
        # The manifest itself is pinned to the bytes hashed at startup, so
        # a swapped manifest cannot launder a swapped presentation (F1).
        if self.manifest_hash is not None:
            actual_manifest = hashlib.sha256(
                manifest_path.read_bytes()).hexdigest()
            if actual_manifest != self.manifest_hash:
                return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            expected = manifest["files"]["presentation.json"]
        except Exception:
            return False
        actual = hashlib.sha256(pres_path.read_bytes()).hexdigest()
        if actual != expected:
            return False
        # R-1: the scoring inputs the advance notice is computed from are
        # verified on the same paths as the presentation.
        scoring_expected = manifest["files"].get("scoring-inputs.json")
        if scoring_expected is not None:
            scoring_path = self.release_dir / "scoring-inputs.json"
            if not scoring_path.is_file():
                return False
            if hashlib.sha256(scoring_path.read_bytes()).hexdigest() \
                    != scoring_expected:
                return False
        return True

    def _load_release(self):
        manifest_path = self.release_dir / "manifest.json"
        if not manifest_path.is_file():
            self.broken = "manifest.json missing"
            return
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.manifest_hash = hashlib.sha256(
                manifest_path.read_bytes()).hexdigest()
        except Exception as exc:
            self.broken = "manifest unreadable: %s" % exc
            return
        if not self._verify_presentation():
            self.broken = "release hash verification failed"
            return
        try:
            self.presentation = json.loads(
                (self.release_dir / "presentation.json").read_text(encoding="utf-8"))
        except Exception as exc:
            self.broken = "presentation unreadable: %s" % exc
            return
        notice, notice_err = self._compute_feasibility_notice(manifest)
        if notice_err is not None:
            self.broken = notice_err
            return
        self.feasibility_notice = notice
        self._items = []
        for dom in self.presentation["domains"]:
            for item in dom["items"]:
                self._items.append((dom, item))

    def _compute_feasibility_notice(self, manifest):
        """R-1 (the independent reviewer rerun, BLOCKING): the advance notice is computed from
        the hash-verified scoring-inputs, exactly as src.score.score_run
        does — never read from the unverified screen-feasibility.json.
        Returns (notice, error): on a real release any failure to
        establish the notice is an error, so the presenter fails closed
        instead of starting a sitting without the required disclosure.
        Minimal releases whose manifest does not list scoring-inputs.json
        (unit fixtures) fall back to the committed feasibility file.
        R-1a (the independent reviewer delta, SHOULD): that fallback is fixture-only. A
        manifest whose purpose is "battery" must list scoring-inputs.json;
        without it the notice cannot be established from verified inputs,
        so a battery release fails closed here instead of trusting the
        unverified feasibility file (or its absence)."""
        files = manifest.get("files", {})
        if "scoring-inputs.json" not in files:
            if manifest.get("purpose") == "battery":
                return None, ("scoring-inputs.json missing from battery "
                              "release manifest")
            feas_path = self.release_dir / "screen-feasibility.json"
            if feas_path.is_file():
                try:
                    feas = json.loads(feas_path.read_text(encoding="utf-8"))
                    return feas.get("advance_message"), None
                except Exception:
                    return None, None
            return None, None
        scoring_path = self.release_dir / "scoring-inputs.json"
        if not scoring_path.is_file():
            return None, "scoring-inputs.json missing"
        data = scoring_path.read_bytes()
        if hashlib.sha256(data).hexdigest() != files["scoring-inputs.json"]:
            return None, "scoring-inputs hash verification failed"
        try:
            scoring_inputs = json.loads(data.decode("utf-8"))
            score = _score_module()
            release = {"scoring_inputs": scoring_inputs,
                       "presentation": self.presentation}
            models, order = score.build_domain_models(release)
            result = score.screen_feasibility(models, order,
                                              score.ALPHA_DECISION)
        except Exception as exc:
            return None, "feasibility computation failed: %s" % exc
        return result.get("advance_message"), None

    # ------------------------------------------------------------ storage
    def _sitting_path(self, sitting_id):
        return self.sittings_dir / ("sitting-%s" % sitting_id)

    def _save(self, rec):
        path = self._sitting_path(rec["sitting_id"])
        path.mkdir(parents=True, exist_ok=True)
        tmp = path / "state.json.tmp"
        tmp.write_text(json.dumps(rec, sort_keys=True, indent=2,
                                  ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path / "state.json")

    def _load(self, sitting_id):
        path = self._sitting_path(sitting_id) / "state.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _active_sitting(self):
        for child in sorted(self.sittings_dir.glob("sitting-*")):
            state = child / "state.json"
            if state.is_file():
                rec = json.loads(state.read_text(encoding="utf-8"))
                if not rec["closed"]:
                    return rec
        return None

    def _event(self, rec, event_type, **kw):
        event = {"type": event_type, "ts": self._iso(self.now_fn())}
        event.update(kw)
        rec["events"].append(event)
        # Incremental audit log (the third reviewer F4): append each event to
        # events.jsonl as it occurs, so a crash or interruption before
        # _close loses nothing. _export_run no longer rewrites this file.
        try:
            path = self._sitting_path(rec["sitting_id"])
            path.mkdir(parents=True, exist_ok=True)
            with (path / "events.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, sort_keys=True,
                                    ensure_ascii=False) + "\n")
        except Exception:
            pass  # the durable state.json copy of the event still stands

    def _current_item_id(self, rec):
        if self.presentation is None:
            return None
        try:
            dom = self.presentation["domains"][rec["domain_index"]]
            return dom["items"][rec["item_index"]]["item_id"]
        except Exception:
            return None

    def _trip_interruption(self, rec, detail):
        """Fail closed on a presentation/manifest hash failure (the third reviewer F1):
        mark the sitting interrupted, record the affected item, persist."""
        item_id = self._current_item_id(rec)
        rec["interrupted"] = True
        rec["interruption_reason"] = "presentation_hash"
        rec["interrupted_item_id"] = item_id
        self._event(rec, "interruption", item_id=item_id, detail=detail)
        self._save(rec)

    def _integrity_trip(self, rec):
        """Trip an interruption if the on-disk release no longer verifies.
        Returns True when this call tripped the sitting."""
        if rec["closed"] or rec["interrupted"] or self.presentation is None:
            return False
        if self._verify_presentation():
            return False
        self._trip_interruption(rec, "release hash verification failed")
        return True

    def _technical_resume_available(self, rec):
        if not rec["interrupted"]:
            return False
        if rec.get("interruption_reason") != "presentation_hash":
            return False
        now = self.now_fn()
        if now >= rec["deadline_epoch"]:
            return False
        start_day = datetime.fromtimestamp(rec["started_epoch"]).date()
        if datetime.fromtimestamp(now).date() != start_day:
            return False
        if not self._verify_presentation():
            return False
        return self._current_item_id(rec) == rec.get("interrupted_item_id")

    @staticmethod
    def _iso(epoch):
        return datetime.fromtimestamp(epoch).isoformat()

    # ------------------------------------------------------------ views
    def start_view(self):
        if self.broken or not self._verify_presentation():
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        return {
            "screen": "start",
            "instructions": START_INSTRUCTIONS,
            "expectation": EXPECTATION,
            "feasibility_notice": self.feasibility_notice,
            "footer": HONOUR_FOOTER,
            "manifest_hash": self.manifest_hash,
        }

    def start_sitting(self, device=""):
        if self.broken:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        active = self._active_sitting()
        if active is not None:
            return self.state(active["sitting_id"])
        if not self._verify_presentation():
            # Fail closed (F1): never start a sitting on an unverified
            # release, even if it verified when the server started.
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        now = self.now_fn()
        sitting_id = uuid.uuid4().hex[:12]
        rec = {
            "sitting_id": sitting_id,
            "manifest_hash": self.manifest_hash,
            "form_id": self.presentation.get("form_id"),
            "device": device,
            "started_epoch": now,
            "deadline_epoch": now + DEADLINE_S,
            "screen": "item",
            "domain_index": 0,
            "item_index": 0,
            "responses": {},          # item_id -> {status, answer, committed_epoch}
            "confidence": {},         # item_id -> rating or None
            "confidence_open_epoch": None,
            "confidence_locked": False,
            "on_break": False,
            "closed": False,
            "close_reason": None,
            "interrupted": False,
            "interruption_reason": None,
            "interrupted_item_id": None,
            "events": [],
        }
        first_dom = self.presentation["domains"][0]
        self._event(rec, "sitting_started", device=device)
        self._event(rec, "domain_started", domain=first_dom["domain"])
        self._save(rec)
        return self.state(sitting_id)

    # ------------------------------------------------------------ state
    def _current_item(self, rec):
        dom = self.presentation["domains"][rec["domain_index"]]
        item = dom["items"][rec["item_index"]]
        return dom, item

    def _item_payload(self, rec):
        dom, item = self._current_item(rec)
        total_items = len(self._items)
        position = sum(len(d["items"]) for d in
                       self.presentation["domains"][: rec["domain_index"]]) \
            + rec["item_index"] + 1
        return {
            "item_id": item["item_id"],
            "domain": dom["domain"],
            "rung": item["rung"],
            "stimulus": item.get("stimulus", ""),
            "prompt": item.get("prompt", ""),
            "control": item["control"],
            "aid": item.get("aid", "none"),
            "calculator": dom["domain"] == "D2",
            "position": position,
            "total_items": total_items,
        }

    def _confidence_payload(self, rec):
        dom = self.presentation["domains"][rec["domain_index"]]
        rows = []
        for item in dom["items"]:
            resp = rec["responses"].get(item["item_id"], {})
            rows.append({
                "item_id": item["item_id"],
                "answer": resp.get("answer"),
                "rating": rec["confidence"].get(item["item_id"]),
            })
        return {
            "prompt": CONFIDENCE_PROMPT,
            "choices": CONFIDENCE_CHOICES,
            "items": rows,
            "locked": rec["confidence_locked"],
            "opens_at_epoch": rec["confidence_open_epoch"],
            "timeout_s": CONFIDENCE_TIMEOUT_S,
        }

    def state(self, sitting_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        self._apply_time_rules(rec)
        rec = self._load(sitting_id)
        if not rec["closed"] and not rec["interrupted"]:
            # Fail closed on the read path too (F1): a release corrupted
            # after startup must surface as an interruption here, before
            # anything is served or advanced from the cached copy.
            if self._integrity_trip(rec):
                rec = self._load(sitting_id)
        now = self.now_fn()
        base = {
            "sitting_id": sitting_id,
            "footer": HONOUR_FOOTER,
            "elapsed_s": max(0.0, now - rec["started_epoch"]),
            "remaining_s": max(0.0, rec["deadline_epoch"] - now),
        }
        if rec["interrupted"]:
            base.update(screen="interrupted", message=ADMIN_INTERRUPTED,
                        can_resume=self._technical_resume_available(rec))
        elif rec["closed"]:
            base.update(screen="closed", message=SITTING_CLOSED,
                        close_reason=rec["close_reason"])
        elif rec["screen"] == "item":
            base.update(screen="item", item=self._item_payload(rec))
        elif rec["screen"] == "confidence":
            base.update(screen="confidence",
                        confidence=self._confidence_payload(rec))
        elif rec["screen"] == "domain_end":
            base.update(screen="domain_end",
                        controls=["Continue", "Take a break"])
        elif rec["screen"] == "break":
            base.update(screen="break", controls=["Resume"])
        else:
            base.update(screen=rec["screen"])
        return base

    # ------------------------------------------------------------ time rules
    def _apply_time_rules(self, rec):
        """Deadline, day-change and confidence auto-lock. Persists changes."""
        changed = False
        now = self.now_fn()
        if rec["closed"] or rec["interrupted"]:
            return
        if rec["screen"] == "confidence" and not rec["confidence_locked"]:
            opened = rec["confidence_open_epoch"]
            if opened is not None and now - opened >= CONFIDENCE_TIMEOUT_S:
                rec["confidence_locked"] = True
                rec["screen"] = "domain_end"
                self._event(rec, "confidence_auto_locked",
                            domain=self.presentation["domains"]
                            [rec["domain_index"]]["domain"])
                changed = True
        start_day = datetime.fromtimestamp(rec["started_epoch"]).date()
        if datetime.fromtimestamp(now).date() != start_day:
            self._close(rec, "different_calendar_day")
            changed = True
        elif now >= rec["deadline_epoch"]:
            self._close(rec, "timeout")
            changed = True
        if changed:
            self._save(rec)

    def _close(self, rec, reason):
        rec["closed"] = True
        rec["close_reason"] = reason
        rec["screen"] = "closed"
        self._event(rec, "sitting_closed", reason=reason)
        self._export_run(rec)

    def _export_run(self, rec):
        """Write score.py-compatible run files into the sitting directory."""
        path = self._sitting_path(rec["sitting_id"])
        responses = []
        for dom in self.presentation["domains"]:
            for item in dom["items"]:
                resp = rec["responses"].get(item["item_id"])
                if resp is None:
                    responses.append({"item_id": item["item_id"],
                                      "status": "missing", "answer": None})
                else:
                    responses.append({"item_id": item["item_id"],
                                      "status": resp["status"],
                                      "answer": resp.get("answer")})
        (path / "responses.json").write_text(
            json.dumps({"responses": responses}, sort_keys=True, indent=2,
                       ensure_ascii=False) + "\n", encoding="utf-8")
        (path / "confidence.json").write_text(
            json.dumps({"ratings": rec["confidence"]}, sort_keys=True,
                       indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        # events.jsonl is maintained incrementally by _event (the third reviewer F4);
        # it is deliberately not rewritten here, which would duplicate it.
        (path / "run-meta.json").write_text(
            json.dumps({"sitting_id": rec["sitting_id"], "closed": True,
                        "device": rec["device"],
                        # R-2 (the independent reviewer delta, BLOCKING): endorsement is never
                        # presumed. The presenter writes null; the field may
                        # be set to true only by a recorded step applying a
                        # threshold Jordan has ruled.
                        "assumptions_endorsed": None,
                        "close_reason": rec["close_reason"],
                        "invalid_domains": {}},
                       sort_keys=True, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")

    # ------------------------------------------------------------ guards
    def _guard_commit(self, rec):
        """Return an error state dict if a commit must be rejected."""
        self._apply_time_rules(rec)
        rec = self._load(rec["sitting_id"])
        if rec["interrupted"]:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        if rec["closed"]:
            return {"screen": "closed", "message": SITTING_CLOSED,
                    "footer": HONOUR_FOOTER}
        if not self._verify_presentation():
            self._trip_interruption(
                rec, "release hash verification failed")
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        return None

    # ------------------------------------------------------------ actions
    def submit(self, sitting_id, item_id, answer):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        blocked = self._guard_commit(rec)
        if blocked:
            return blocked
        rec = self._load(sitting_id)
        if item_id in rec["responses"]:
            return self.state(sitting_id)  # duplicate: authoritative position
        if rec["screen"] != "item":
            return self.state(sitting_id)
        _dom, item = self._current_item(rec)
        if item_id != item["item_id"]:
            return self.state(sitting_id)  # stale submission: no effect
        if not _answer_present(answer):
            return {"screen": "item", "item": self._item_payload(rec),
                    "error": EMPTY_SUBMISSION, "footer": HONOUR_FOOTER}
        rec["responses"][item_id] = {"status": "answered", "answer": answer,
                                     "committed_epoch": self.now_fn()}
        self._event(rec, "response_committed", item_id=item_id,
                    domain=_dom["domain"])
        self._advance(rec)
        self._save(rec)
        return self.state(sitting_id)

    def idk(self, sitting_id, item_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        blocked = self._guard_commit(rec)
        if blocked:
            return blocked
        rec = self._load(sitting_id)
        if item_id in rec["responses"]:
            return self.state(sitting_id)
        if rec["screen"] != "item":
            return self.state(sitting_id)
        dom, item = self._current_item(rec)
        if item_id != item["item_id"]:
            return self.state(sitting_id)
        rec["responses"][item_id] = {"status": "idk", "answer": None,
                                     "committed_epoch": self.now_fn()}
        self._event(rec, "response_committed", item_id=item_id,
                    domain=dom["domain"], explicit_idk=True)
        self._advance(rec)
        self._save(rec)
        return self.state(sitting_id)

    def clarification(self, sitting_id, item_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"message": CLARIFICATION_RESPONSE}
        dom = None
        for d in self.presentation["domains"]:
            if any(it["item_id"] == item_id for it in d["items"]):
                dom = d["domain"]
        self._event(rec, "clarification", item_id=item_id, domain=dom)
        self._save(rec)
        return {"message": CLARIFICATION_RESPONSE}

    def show_again(self, sitting_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        if not rec["closed"] and not rec["interrupted"] \
                and rec["screen"] == "item":
            # "Show item again" is part of the administration record (F3).
            dom, item = self._current_item(rec)
            self._event(rec, "item_shown_again", item_id=item["item_id"],
                        domain=dom["domain"])
            self._save(rec)
        return self.state(sitting_id)

    def _advance(self, rec):
        dom = self.presentation["domains"][rec["domain_index"]]
        if rec["item_index"] < len(dom["items"]) - 1:
            rec["item_index"] += 1
            return
        # domain complete -> confidence screen
        self._event(rec, "domain_ended", domain=dom["domain"])
        rec["screen"] = "confidence"
        rec["confidence_open_epoch"] = self.now_fn()
        rec["confidence_locked"] = False
        for item in dom["items"]:
            rec["confidence"].setdefault(item["item_id"], None)

    def confidence_save(self, sitting_id, selections):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        self._apply_time_rules(rec)
        rec = self._load(sitting_id)
        if rec["closed"] or rec["interrupted"]:
            return self.state(sitting_id)
        if rec["screen"] != "confidence" or rec["confidence_locked"]:
            return self.state(sitting_id)
        dom = self.presentation["domains"][rec["domain_index"]]
        valid_ids = {it["item_id"] for it in dom["items"]}
        for item_id, rating in (selections or {}).items():
            if item_id in valid_ids and (rating is None or rating in CONFIDENCE_CHOICES):
                rec["confidence"][item_id] = rating
        self._save(rec)
        return self.state(sitting_id)

    def confidence_submit(self, sitting_id, selections):
        state = self.confidence_save(sitting_id, selections)
        rec = self._load(sitting_id)
        if rec is None or rec["closed"] or rec["interrupted"]:
            return state
        if rec["screen"] == "confidence" and not rec["confidence_locked"]:
            rec["confidence_locked"] = True
            rec["screen"] = "domain_end"
            self._event(rec, "confidence_locked",
                        domain=self.presentation["domains"]
                        [rec["domain_index"]]["domain"])
            self._save(rec)
        return self.state(sitting_id)

    def continue_next(self, sitting_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        blocked = self._guard_commit(rec)
        if blocked:
            return blocked
        rec = self._load(sitting_id)
        if rec["screen"] not in ("domain_end", "break"):
            return self.state(sitting_id)
        if rec["screen"] == "break":
            # Continuing directly from a break closes the break first, so
            # its duration event is never lost (the third reviewer F4).
            self._end_break(rec)
            self._save(rec)
        if rec["domain_index"] >= len(self.presentation["domains"]) - 1:
            self._close(rec, "completed")
            self._save(rec)
            return self.state(sitting_id)
        rec["domain_index"] += 1
        rec["item_index"] = 0
        rec["screen"] = "item"
        rec["on_break"] = False
        dom = self.presentation["domains"][rec["domain_index"]]
        self._event(rec, "domain_started", domain=dom["domain"])
        self._save(rec)
        return self.state(sitting_id)

    def take_break(self, sitting_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        if rec["screen"] == "domain_end" and not rec["closed"] \
                and not rec["interrupted"]:
            if self._integrity_trip(rec):
                return self.state(sitting_id)
            rec["screen"] = "break"
            rec["on_break"] = True
            rec["break_started_epoch"] = self.now_fn()
            self._event(rec, "break_started",
                        domain=self.presentation["domains"]
                        [rec["domain_index"]]["domain"])
            self._save(rec)
        return self.state(sitting_id)

    def _end_break(self, rec):
        """Close an open break, keeping sub-second duration precision (F4)."""
        started = rec.get("break_started_epoch", self.now_fn())
        seconds = round(self.now_fn() - started, 3)
        rec["screen"] = "domain_end"
        rec["on_break"] = False
        self._event(rec, "break", domain=self.presentation["domains"]
                    [rec["domain_index"]]["domain"], seconds=seconds)

    def resume(self, sitting_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        if rec["screen"] == "break" and not rec["closed"] \
                and not rec["interrupted"]:
            if self._integrity_trip(rec):
                return self.state(sitting_id)
            self._end_break(rec)
            self._save(rec)
        return self.state(sitting_id)

    def resume_interruption(self, sitting_id):
        """Verified resume from a purely technical interruption (F1).

        Resumes solely when the interruption was a presentation-hash
        failure, the on-disk release verifies again, the sitting is still
        before its deadline on the same calendar day, and the current
        item is identical to the item recorded when the interruption
        tripped. Any other interruption stays interrupted; an interruption
        that outlives the deadline or the day closes the sitting instead.
        """
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        if not rec["interrupted"] \
                or rec.get("interruption_reason") != "presentation_hash":
            return self.state(sitting_id)
        now = self.now_fn()
        start_day = datetime.fromtimestamp(rec["started_epoch"]).date()
        if datetime.fromtimestamp(now).date() != start_day:
            rec["interrupted"] = False
            self._close(rec, "different_calendar_day")
            self._save(rec)
            return self.state(sitting_id)
        if now >= rec["deadline_epoch"]:
            rec["interrupted"] = False
            self._close(rec, "timeout")
            self._save(rec)
            return self.state(sitting_id)
        if not self._verify_presentation():
            return self.state(sitting_id)  # still corrupted: stay interrupted
        if self._current_item_id(rec) != rec.get("interrupted_item_id"):
            return self.state(sitting_id)  # position moved: not identical
        item_id = rec.get("interrupted_item_id")
        rec["interrupted"] = False
        rec["interruption_reason"] = None
        rec["interrupted_item_id"] = None
        self._event(rec, "interruption_resolved", item_id=item_id,
                    detail="presentation hash verified after technical "
                           "interruption; identical item restored")
        self._save(rec)
        return self.state(sitting_id)

    def end_sitting(self, sitting_id):
        rec = self._load(sitting_id)
        if rec is None:
            return {"screen": "interrupted", "message": ADMIN_INTERRUPTED,
                    "footer": HONOUR_FOOTER}
        if not rec["closed"]:
            self._close(rec, "early_end")
            self._save(rec)
        return self.state(sitting_id)


# ------------------------------------------------------------ HTTP layer

WEB_DIR = Path(__file__).resolve().parent / "web"


def make_handler(core):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # silent operation
            pass

        def _send(self, code, body, content_type="application/json"):
            if isinstance(body, (dict, list)):
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            else:
                data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self):
            if self.path == "/":
                return self._send(200, (WEB_DIR / "index.html").read_bytes(),
                                  "text/html; charset=utf-8")
            if self.path == "/presenter.js":
                return self._send(200, (WEB_DIR / "presenter.js").read_bytes(),
                                  "text/javascript; charset=utf-8")
            if self.path == "/presenter.css":
                return self._send(200, (WEB_DIR / "presenter.css").read_bytes(),
                                  "text/css; charset=utf-8")
            if self.path == "/api/start-view":
                return self._send(200, core.start_view())
            if self.path.startswith("/api/state"):
                sitting_id = self.path.split("sitting_id=")[-1] \
                    if "sitting_id=" in self.path else ""
                return self._send(200, core.state(sitting_id))
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            body = self._body()
            sitting_id = body.get("sitting_id", "")
            routes = {
                "/api/start": lambda: core.start_sitting(body.get("device", "")),
                "/api/submit": lambda: core.submit(
                    sitting_id, body.get("item_id"), body.get("answer")),
                "/api/idk": lambda: core.idk(sitting_id, body.get("item_id")),
                "/api/clarification": lambda: core.clarification(
                    sitting_id, body.get("item_id")),
                "/api/show-again": lambda: core.show_again(sitting_id),
                "/api/confidence-save": lambda: core.confidence_save(
                    sitting_id, body.get("selections", {})),
                "/api/confidence-submit": lambda: core.confidence_submit(
                    sitting_id, body.get("selections", {})),
                "/api/continue": lambda: core.continue_next(sitting_id),
                "/api/break": lambda: core.take_break(sitting_id),
                "/api/resume": lambda: core.resume(sitting_id),
                "/api/resume-interruption": lambda: core.resume_interruption(
                    sitting_id),
                "/api/end": lambda: core.end_sitting(sitting_id),
            }
            handler = routes.get(self.path)
            if handler is None:
                return self._send(404, {"error": "not found"})
            return self._send(200, handler())

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="src.presenter")
    parser.add_argument("--release", required=True)
    parser.add_argument("--sittings", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    core = PresenterCore(args.release, args.sittings)
    if core.broken:
        print("presenter: release failed verification: %s" % core.broken,
              file=sys.stderr)
        # Fail closed: still serve, but every view is the interrupted state.
    server = ThreadingHTTPServer((args.host, args.port), make_handler(core))
    print("presenter serving on %s:%d" % (args.host, args.port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
