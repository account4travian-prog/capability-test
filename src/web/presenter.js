"use strict";
/* Zero-feedback presenter client. It renders only what the server sends:
   the current item, fixed strings and controls. It contains no keys, no
   scoring and no response-dependent behaviour. */
let sittingId = null;
let currentState = null;
let calcExpr = "";

async function api(path, body) {
  const opts = { method: body === undefined ? "GET" : "POST",
                 headers: { "Content-Type": "application/json" } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  return res.json();
}

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function fmtClock(s) {
  s = Math.max(0, Math.ceil(s));
  const m = Math.floor(s / 60), r = s % 60;
  return m + ":" + String(r).padStart(2, "0");
}

function renderClock() {
  const clock = document.getElementById("clock");
  if (currentState && typeof currentState.remaining_s === "number" &&
      currentState.screen !== "closed" && currentState.screen !== "start") {
    clock.textContent = fmtClock(currentState.remaining_s);
  } else {
    clock.textContent = "";
  }
}

function renderFooter(state) {
  document.getElementById("honour").textContent = state.footer || "";
}

function renderStart(view) {
  const v = document.getElementById("view");
  v.innerHTML = "";
  v.appendChild(el("p", view.expectation));
  if (view.feasibility_notice) v.appendChild(el("p", view.feasibility_notice));
  v.appendChild(el("p", view.instructions));
  const btn = el("button", "Start");
  btn.onclick = async () => {
    const state = await api("/api/start", { device: navigator.userAgent });
    sittingId = state.sitting_id;
    applyState(state);
  };
  v.appendChild(btn);
  renderFooter(view);
}

function renderCalculator(container) {
  const wrap = el("div");
  const display = el("input");
  display.type = "text"; display.readOnly = true; display.value = calcExpr;
  wrap.appendChild(display);
  const table = el("table", undefined, "calc");
  const rows = [["7", "8", "9", "/"], ["4", "5", "6", "*"], ["1", "2", "3", "-"],
                ["0", ".", "=", "+"]];
  for (const row of rows) {
    const tr = el("tr");
    for (const key of row) {
      const td = el("td");
      const b = el("button", key);
      b.onclick = () => {
        if (key === "=") {
          try { calcExpr = String(Function("return (" + calcExpr + ")")()); }
          catch (e) { calcExpr = ""; }
        } else { calcExpr += key; }
        display.value = calcExpr;
      };
      td.appendChild(b); tr.appendChild(td);
    }
    table.appendChild(tr);
  }
  const clear = el("button", "C");
  clear.onclick = () => { calcExpr = ""; display.value = ""; };
  wrap.appendChild(table); wrap.appendChild(clear);
  container.appendChild(wrap);
}

function collectAnswer(item) {
  const c = item.control;
  if (c.type === "single_select") {
    const sel = document.querySelector("input[name='opt']:checked");
    return sel ? { selected_index: Number(sel.value) } : { selected_index: null };
  }
  if (c.type === "short_answer") {
    return { text: document.getElementById("answer-text").value };
  }
  if (c.type === "two_fields") {
    const fields = {};
    for (const f of c.fields) {
      fields[f] = document.getElementById("answer-" + f).value;
    }
    return { fields };
  }
  return null;
}

function restoreDraft(item, draft) {
  /* Put back an in-progress, unsent answer after a re-render (used by
     "Show item again", mirroring the poll loop's edit preservation). */
  if (!draft) return;
  const c = item.control;
  if (c.type === "single_select") {
    if (draft.selected_index !== null && draft.selected_index !== undefined) {
      const radio = document.querySelector(
        "input[name='opt'][value='" + draft.selected_index + "']");
      if (radio) radio.checked = true;
    }
  } else if (c.type === "short_answer") {
    const ta = document.getElementById("answer-text");
    if (ta && typeof draft.text === "string") ta.value = draft.text;
  } else if (c.type === "two_fields" && draft.fields) {
    for (const f of c.fields) {
      const ta = document.getElementById("answer-" + f);
      if (ta && typeof draft.fields[f] === "string") {
        ta.value = draft.fields[f];
      }
    }
  }
}

function renderItem(state) {
  const item = state.item;
  const v = document.getElementById("view");
  v.innerHTML = "";
  v.appendChild(el("p", item.item_id + " \u00b7 " + item.position + " of " + item.total_items));
  if (item.stimulus) v.appendChild(el("div", item.stimulus, "stimulus"));
  v.appendChild(el("p", item.prompt));
  v.appendChild(el("p", "Permitted aid: " + item.aid));
  const c = item.control;
  if (c.type === "single_select") {
    const fs = el("fieldset");
    c.options.forEach((opt, i) => {
      const label = el("label");
      const radio = document.createElement("input");
      radio.type = "radio"; radio.name = "opt"; radio.value = i;
      label.appendChild(radio);
      label.appendChild(document.createTextNode(" " + opt));
      fs.appendChild(label);
      fs.appendChild(el("br"));
    });
    v.appendChild(fs);
  } else if (c.type === "short_answer") {
    const ta = el("textarea"); ta.id = "answer-text"; ta.rows = 3;
    v.appendChild(ta);
  } else if (c.type === "two_fields") {
    for (const f of c.fields) {
      v.appendChild(el("label", f));
      const ta = el("textarea"); ta.id = "answer-" + f; ta.rows = 3;
      v.appendChild(ta);
    }
  }
  if (state.error) v.appendChild(el("p", state.error, "error"));
  if (item.calculator) renderCalculator(v);
  const submit = el("button", "Submit");
  submit.onclick = async () => {
    const st = await api("/api/submit", { sitting_id: sittingId,
      item_id: item.item_id, answer: collectAnswer(item) });
    applyState(st);
  };
  const idk = el("button", "I don\u2019t know");
  idk.onclick = async () => {
    const st = await api("/api/idk", { sitting_id: sittingId, item_id: item.item_id });
    applyState(st);
  };
  const again = el("button", "Show item again");
  again.onclick = async () => {
    // Preserve any unsent in-progress answer across the redraw, the same
    // way the boot() polling loop preserves it (the third reviewer Finding 3).
    const draft = collectAnswer(item);
    const st = await api("/api/show-again", { sitting_id: sittingId });
    applyState(st);
    if (st.screen === "item" && st.item &&
        st.item.item_id === item.item_id) {
      restoreDraft(st.item, draft);
    }
  };
  const clar = el("button", "Clarification");
  clar.onclick = async () => {
    const res = await api("/api/clarification", { sitting_id: sittingId,
      item_id: item.item_id });
    // A single banner, replaced on repeat clicks — never appended again
    // (the third reviewer Finding 3).
    let note = document.getElementById("clarification-note");
    if (!note) {
      note = el("p", res.message);
      note.id = "clarification-note";
      v.appendChild(note);
    } else {
      note.textContent = res.message;
    }
  };
  const end = el("button", "End sitting");
  end.onclick = async () => {
    const st = await api("/api/end", { sitting_id: sittingId });
    applyState(st);
  };
  for (const b of [submit, idk, again, clar, end]) v.appendChild(b);
  renderFooter(state);
}

function renderConfidence(state) {
  const conf = state.confidence;
  const v = document.getElementById("view");
  v.innerHTML = "";
  v.appendChild(el("p", conf.prompt));
  for (const row of conf.items) {
    const wrap = el("div", undefined, "conf-row");
    wrap.appendChild(el("div", row.item_id));
    if (row.answer) {
      wrap.appendChild(el("div", JSON.stringify(row.answer), "conf-answer"));
    }
    const fs = el("fieldset");
    for (const choice of conf.choices) {
      const label = el("label");
      const radio = document.createElement("input");
      radio.type = "radio"; radio.name = "conf-" + row.item_id;
      radio.value = choice;
      if (row.rating === choice) radio.checked = true;
      radio.onchange = async () => {
        const selections = collectConfidence();
        await api("/api/confidence-save", { sitting_id: sittingId, selections });
      };
      label.appendChild(radio);
      label.appendChild(document.createTextNode(" " + choice + "%"));
      fs.appendChild(label);
    }
    wrap.appendChild(fs);
    v.appendChild(wrap);
  }
  const submit = el("button", "Submit");
  submit.onclick = async () => {
    const st = await api("/api/confidence-submit", { sitting_id: sittingId,
      selections: collectConfidence() });
    applyState(st);
  };
  v.appendChild(submit);
  renderFooter(state);
}

function collectConfidence() {
  const selections = {};
  if (!currentState || !currentState.confidence) return selections;
  for (const row of currentState.confidence.items) {
    const sel = document.querySelector(
      "input[name='conf-" + row.item_id + "']:checked");
    selections[row.item_id] = sel ? Number(sel.value) : null;
  }
  return selections;
}

function renderDomainEnd(state) {
  const v = document.getElementById("view");
  v.innerHTML = "";
  const cont = el("button", "Continue");
  cont.onclick = async () => applyState(await api("/api/continue",
    { sitting_id: sittingId }));
  const brk = el("button", "Take a break");
  brk.onclick = async () => applyState(await api("/api/break",
    { sitting_id: sittingId }));
  v.appendChild(cont); v.appendChild(brk);
  renderFooter(state);
}

function renderBreak(state) {
  const v = document.getElementById("view");
  v.innerHTML = "";
  const resume = el("button", "Resume");
  resume.onclick = async () => applyState(await api("/api/resume",
    { sitting_id: sittingId }));
  v.appendChild(resume);
  renderFooter(state);
}

function applyState(state) {
  if (state.sitting_id) sittingId = state.sitting_id;
  // A submit that failed presence validation returns the item plus an error.
  if (state.screen === "item" && state.error) {
    currentState = state;
    renderClock();
    renderItem(state);
    return;
  }
  currentState = state;
  renderClock();
  const v = document.getElementById("view");
  if (state.screen === "item") renderItem(state);
  else if (state.screen === "confidence") renderConfidence(state);
  else if (state.screen === "domain_end") renderDomainEnd(state);
  else if (state.screen === "break") renderBreak(state);
  else if (state.screen === "closed") {
    v.innerHTML = ""; v.appendChild(el("p", state.message)); renderFooter(state);
  } else if (state.screen === "interrupted") {
    v.innerHTML = ""; v.appendChild(el("p", state.message));
    if (state.can_resume) {
      // Offered only when the server has verified the interruption was
      // purely technical and the release verifies again (Finding 1).
      const resumeBtn = el("button", "Resume");
      resumeBtn.onclick = async () => applyState(await api(
        "/api/resume-interruption", { sitting_id: sittingId }));
      v.appendChild(resumeBtn);
    }
    renderFooter(state);
  }
}

async function boot() {
  const view = await api("/api/start-view");
  renderStart(view);
  setInterval(async () => {
    if (sittingId && currentState && currentState.screen !== "closed") {
      const st = await api("/api/state?sitting_id=" + sittingId);
      // Do not clobber an in-progress answer edit on item screens.
      if (st.screen !== "item" || currentState.screen !== "item" ||
          st.item.item_id !== currentState.item.item_id) {
        applyState(st);
      } else {
        currentState.remaining_s = st.remaining_s;
        renderClock();
      }
    }
  }, 1000);
}

boot();
