"use strict";

const ACTIVE_SCREENS = ["item", "confidence", "domain_end", "break"];
const HONOUR = "self-administered under an honour protocol; no technical barrier to assistance existed";
const view = document.getElementById("view");
const pauseButton = document.getElementById("pause-btn");
const reconnectButton = document.getElementById("reconnect");
const endDialog = document.getElementById("end-dialog");
let token = readSession("captest-token");
let state = null;
let clockAnchor = 0;
let lastPoll = 0;
let polling = false;
let pending = false;
let problem = null;
let clarification = "";
let calculatorExpression = "";
let confidenceDirty = false;
let confidenceSave = null;

class RequestError extends Error {
  constructor(status, data) {
    super(data?.error || "Request failed");
    this.status = status;
    this.data = data;
  }
}

function readSession(key) {
  try { return sessionStorage.getItem(key); } catch { return null; }
}

function writeSession(key, value) {
  try {
    if (value === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, value);
  } catch { /* The test can still run with browser storage disabled. */ }
}

async function api(path, body) {
  const headers = {};
  if (token && path !== "login") headers.Authorization = "Bearer " + token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/api/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  const result = await response.json();
  if (!response.ok) throw new RequestError(response.status, result);
  return result;
}

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function button(text, cls, handler) {
  const node = el("button", text, cls);
  node.type = "button";
  node.addEventListener("click", handler);
  return node;
}

function beginScreen(title, cls) {
  const heading = el("h1", title);
  heading.id = "screen-title";
  heading.tabIndex = -1;
  view.className = cls || "";
  view.replaceChildren(heading);
  return heading;
}

function focusTitle() {
  document.getElementById("screen-title")?.focus();
  window.scrollTo(0, 0);
}

function setPending(value) {
  pending = value;
  view.setAttribute("aria-busy", String(value));
  for (const control of document.querySelectorAll("#view button[data-action], #pause-btn")) {
    if (value) control.setAttribute("aria-disabled", "true");
    else control.removeAttribute("aria-disabled");
  }
}

function action(text, cls, handler) {
  const node = button(text, cls, () => {
    if (!pending && problem !== "reconcile") handler();
  });
  node.dataset.action = "";
  return node;
}

function showProblem(kind, message, reconnect = false) {
  problem = kind;
  document.getElementById("connection-message").textContent = message;
  document.getElementById("connection").hidden = !message;
  reconnectButton.hidden = !reconnect;
}

function setToken(value) {
  token = value;
  writeSession("captest-token", value);
}

function toLogin(note, error = false) {
  setToken(null);
  state = null;
  clarification = "";
  calculatorExpression = "";
  confidenceDirty = false;
  showProblem(null, "");
  renderClock();
  pauseButton.hidden = true;
  renderLogin(note, error);
  focusTitle();
}

function handleUnauthorized(error, path) {
  if (error.status !== 401) return false;
  if (path === "sign-out") {
    toLogin("Signed out.");
  } else {
    toLogin("Your session ended. Sign in to resume.");
  }
  return true;
}

async function run(path, body = {}, options = {}) {
  if (pending || problem === "reconcile") return;
  setPending(true);
  showProblem(null, "");
  try {
    if (path === "confidence-submit" || path === "pause") await confidenceSave;
    if (path === "pause" && state?.screen === "confidence" && confidenceDirty) {
      const result = await api("confidence-save", {
        domain: state.confidence.domain, selections: confidenceSelections(),
      });
      confidenceDirty = false;
      applyState(result);
    }
    const result = await api(path, body);
    if (path === "sign-out") {
      toLogin("Signed out.");
    } else if (result.screen === "paused") {
      toLogin(result.message);
    } else if (result.screen) {
      applyState(result, options.redraw);
      if (result.error && result.screen === "item") showItemError(result.error);
    } else if (path === "clarification") {
      clarification = result.message;
      document.getElementById("clarification-note").textContent = clarification;
    }
  } catch (error) {
    if (!handleUnauthorized(error, path)) {
      showProblem("reconcile", "The connection dropped. Reconnect to check whether your last action was saved.", true);
      reconnectButton.focus();
    }
  } finally {
    setPending(false);
  }
}

async function recover() {
  if (pending || !token) return;
  const reconnecting = document.activeElement === reconnectButton;
  setPending(true);
  try {
    const result = await api("state");
    showProblem(null, "");
    if (result.paused) {
      toLogin("Paused. Sign in again to resume.");
      return;
    }
    applyState(result, !state);
    if (reconnecting || document.activeElement === document.body) focusTitle();
  } catch (error) {
    if (!handleUnauthorized(error, "state")) {
      showProblem("reconcile", "We couldn’t reach the test. Check your connection and reconnect.", true);
      reconnectButton.focus();
    }
  } finally {
    setPending(false);
  }
}

reconnectButton.addEventListener("click", recover);
pauseButton.addEventListener("click", () => run("pause"));
endDialog.addEventListener("close", () => {
  if (endDialog.returnValue === "end" && state?.screen === "item") run("end");
});

function clockText(ms) {
  const seconds = Math.max(0, Math.ceil(ms / 1000));
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function syncClock(source) {
  state.remaining_active_ms = source.remaining_active_ms;
  state.confidence_remaining_ms = source.confidence_remaining_ms;
  clockAnchor = performance.now();
  renderClock();
}

function renderClock() {
  const clock = document.getElementById("clock");
  clock.hidden = typeof state?.remaining_active_ms !== "number" ||
    ["closed", "start"].includes(state.screen);
  if (clock.hidden) return;
  const disconnected = problem === "connection" || problem === "reconcile";
  const running = ACTIVE_SCREENS.includes(state.screen) && !state.paused && !disconnected;
  const elapsed = running ? Math.min(performance.now() - clockAnchor, 5000) : 0;
  const output = document.getElementById("clock-value");
  const remaining = clockText(state.remaining_active_ms - elapsed);
  if ((!disconnected || !output.textContent) && output.textContent !== remaining) output.textContent = remaining;
  const confidenceClock = document.getElementById("confidence-clock");
  if (confidenceClock && Number.isFinite(state.confidence_remaining_ms) && !disconnected) {
    const ratingTime = clockText(state.confidence_remaining_ms - elapsed);
    if (confidenceClock.textContent !== ratingTime) confidenceClock.textContent = ratingTime;
  }
}

async function heartbeat() {
  if (polling || pending || problem === "reconcile" || !ACTIVE_SCREENS.includes(state?.screen)) return;
  const screen = state;
  lastPoll = performance.now();
  polling = true;
  try {
    const update = await api("heartbeat", {});
    if (pending || screen !== state) return;
    if (update.paused) {
      toLogin("Paused. Sign in again to resume.");
      return;
    }
    if (update.screen !== screen.screen) {
      const latest = await api("state");
      if (pending || screen !== state) return;
      if (problem === "connection") showProblem(null, "");
      applyState(latest);
    } else {
      if (problem === "connection") showProblem(null, "");
      syncClock(update);
    }
  } catch (error) {
    if (pending || screen !== state || handleUnauthorized(error, "heartbeat")) return;
    if (!problem) showProblem("connection", "Connection interrupted. Waiting to reconnect…");
  } finally {
    polling = false;
  }
}

setInterval(() => {
  renderClock();
  const sincePoll = performance.now() - lastPoll;
  const confidenceEnded = state?.screen === "confidence" &&
    document.getElementById("confidence-clock")?.textContent === "0:00";
  if (sincePoll >= 5000 || (confidenceEnded && sincePoll >= 1000)) void heartbeat();
}, 250);

function renderLogin(note, error, prefillLabel) {
  beginScreen("Sign in", "panel auth");
  view.append(el("p", "Enter your name and the 8-digit code you were issued. Names are not case sensitive.", "intro"));
  const form = el("form");
  const name = el("input");
  name.id = "login-name";
  name.type = "text";
  name.autocomplete = "username";
  name.autocapitalize = "none";
  name.autocorrect = "off";
  name.required = true;
  if (prefillLabel) name.value = prefillLabel;
  const code = el("input");
  code.id = "login-code";
  code.type = "text";
  code.inputMode = "numeric";
  code.autocomplete = "one-time-code";
  code.pattern = "[0-9]{8}";
  code.title = "Enter all 8 digits.";
  code.required = true;
  code.addEventListener("input", () => { code.value = code.value.replace(/\D/g, "").slice(0, 8); });
  const status = el("p", note || "", error ? "notice error" : "notice");
  status.setAttribute("role", "status");
  const submit = el("button", "Sign in", "primary");
  submit.dataset.action = "";
  form.append(labelFor(name, "Name"), name, labelFor(code, "8-digit code"), code, status, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (pending) return;
    setPending(true);
    status.textContent = "";
    submit.textContent = "Signing in…";
    try {
      const response = await api("login", { label: name.value, code: code.value });
      setToken(response.token);
      applyState(response.view);
    } catch (error) {
      let message = "Couldn’t reach the test. Check your connection and try again.";
      if (error.data?.error === "locked") message = "Too many attempts. Wait up to 15 minutes before trying again.";
      if (error.data?.error === "interrupted") message = error.data.message || "Administration interrupted.";
      if (error.data?.error === "invalid_code") message = "Check your name and 8-digit code, then try again.";
      if (error.data?.error === "code_expired") message = "That code has expired. Use “Get a code” below to create a new one.";
      status.className = "notice error";
      status.textContent = message;
    } finally {
      submit.textContent = "Sign in";
      setPending(false);
    }
  });
  view.append(form);
  const getCode = button("Get a code", "secondary", () => {
    if (!pending) renderIssueCode(name.value);
  });
  getCode.dataset.action = "";
  const alt = el("div", undefined, "alt-action");
  alt.append(el("p", "New here, and nobody has given you a code yet?"), getCode);
  view.append(alt);
  document.getElementById("honour").textContent = HONOUR;
}

function issueErrorMessage(error) {
  const code = error.data?.error;
  if (code === "registration_paused") return "Registration is paused while results are reviewed. If you already have a code, you can still sign in.";
  if (code === "invalid_label") return "Enter a name or word using only letters, numbers, spaces, hyphens, apostrophes and periods — up to 40 characters.";
  if (code === "issue_refused") return "Your request could not be completed. Check your name and try again.";
  if (code === "cooldown") {
    const minutes = Math.max(1, Math.ceil((error.data.retry_after_ms || 0) / 60000));
    return "A code was already created for this name a few minutes ago. Wait about "
      + minutes + (minutes === 1 ? " minute" : " minutes")
      + ", or sign in with the code you already have.";
  }
  if (code === "ip_limit") return "Too many codes have been requested from this connection. Try again in about an hour.";
  if (code === "daily_cap") return "The daily limit for new codes has been reached. Try again tomorrow, or contact the person who invited you.";
  if (code === "already_issued") return "A code has already been issued for this name. Sign in with it, or contact the person who invited you if you did not receive it.";
  if (code === "already_has_sitting") return "This name already has a test sitting. Sign in with your issued code to continue it.";
  return "Couldn’t reach the test. Check your connection and try again.";
}

function renderIssueCode(prefillLabel) {
  beginScreen("Get a code", "panel auth");
  view.append(el("p", "Choose a name or word you’ll remember — it is not case sensitive — and we will create an 8-digit code for you. The code is shown here once. Write it down, then sign in with it.", "intro"));
  const form = el("form");
  const name = el("input");
  name.id = "issue-name";
  name.type = "text";
  name.autocomplete = "username";
  name.autocapitalize = "none";
  name.autocorrect = "off";
  name.maxLength = 40;
  name.required = true;
  if (prefillLabel) name.value = prefillLabel;
  // Honeypot: a field humans never see or fill. The server refuses,
  // generically, when it arrives filled.
  const hpWrap = el("div", undefined, "hp");
  hpWrap.setAttribute("aria-hidden", "true");
  const hp = el("input");
  hp.id = "issue-website";
  hp.type = "text";
  hp.tabIndex = -1;
  hp.autocomplete = "off";
  hpWrap.append(labelFor(hp, "Website"), hp);
  const status = el("p", "", "notice");
  status.setAttribute("role", "status");
  const submit = el("button", "Create my code", "primary");
  submit.dataset.action = "";
  form.append(labelFor(name, "Name"), name,
    el("p", "A name or word you’ll remember — not case sensitive.", "hint"), hpWrap, status, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (pending) return;
    setPending(true);
    status.textContent = "";
    submit.textContent = "Creating…";
    try {
      const response = await api("issue-code", { label: name.value, website: hp.value });
      renderCodeIssued(response.label, response.code);
    } catch (error) {
      status.className = "notice error";
      status.textContent = issueErrorMessage(error);
    } finally {
      submit.textContent = "Create my code";
      setPending(false);
    }
  });
  view.append(form, button("Back to sign in", "quiet", () => renderLogin()));
  document.getElementById("honour").textContent = HONOUR;
  focusTitle();
}

function renderCodeIssued(label, code) {
  beginScreen("Your code", "panel auth");
  view.append(el("p", "Write this code down now. It is shown only once.", "intro"));
  const shown = el("p", code, "issued-code");
  shown.setAttribute("aria-label", "Your 8-digit code is " + code.split("").join(" "));
  view.append(shown);
  view.append(el("p", "Sign in with this code and the name “" + label + "” — the name is not case sensitive. If you do not use the code within 7 days it expires, and you can come back here for a new one.", "notice"));
  view.append(button("Sign in now", "primary",
    () => renderLogin("Your code was created. Sign in with it now.", false, label)));
  document.getElementById("honour").textContent = HONOUR;
  focusTitle();
}

function labelFor(input, text) {
  const label = el("label", text, "form-label");
  label.htmlFor = input.id;
  return label;
}

function renderStart(data) {
  beginScreen("Before you start", "panel");
  view.append(el("p", data.instructions, "intro"));
  view.append(el("p", data.expectation, "notice"));
  if (data.feasibility_notice) view.append(el("p", data.feasibility_notice, "notice"));
  view.append(
    action("Start", "primary", () => run("start", { device: navigator.userAgent })),
    action("Sign out", "quiet", () => run("sign-out"))
  );
}

function answerFor(item) {
  const form = document.getElementById("answer-form");
  const values = new FormData(form);
  if (item.control.type === "single_select") {
    const selection = values.get("option");
    return { selected_index: selection === null ? null : Number(selection) };
  }
  if (item.control.type === "short_answer") return { text: values.get("answer") };
  return { fields: Object.fromEntries(item.control.fields.map((field, index) =>
    [field, values.get("field-" + index)])) };
}

function findDraft(item) {
  try {
    const draft = JSON.parse(readSession("captest-draft"));
    if (draft?.sitting === state.sitting_id && draft.item === item.item_id) return draft.answer;
  } catch { /* Ignore a draft the browser could not read. */ }
  return null;
}

function radioChoice(name, value, label, selected, cls) {
  const row = el("label", undefined, cls);
  const radio = el("input");
  radio.type = "radio";
  radio.name = name;
  radio.value = value;
  radio.checked = selected;
  row.append(radio, el("span", label));
  return row;
}

function renderAnswerFields(form, item, draft) {
  const control = item.control;
  if (control.type === "single_select") {
    const group = el("fieldset", undefined, "options");
    group.append(el("legend", "Choose one answer"));
    control.options.forEach((option, index) => {
      group.append(radioChoice("option", index, option, draft?.selected_index === index, "option"));
    });
    form.append(group);
    return;
  }
  const labels = control.type === "short_answer" ? ["Your answer"] : control.fields;
  labels.forEach((label, index) => {
    const textarea = el("textarea");
    textarea.id = "answer-" + index;
    textarea.name = control.type === "short_answer" ? "answer" : "field-" + index;
    textarea.rows = 3;
    textarea.value = (control.type === "short_answer" ? draft?.text : draft?.fields?.[label]) ?? "";
    form.append(labelFor(textarea, label), textarea);
  });
}

function showItemError(message) {
  const error = document.getElementById("answer-error");
  error.textContent = message;
  if (message) error.focus();
}

function renderItem(data) {
  const { item } = data;
  const heading = beginScreen("Item " + item.position + " of " + item.total_items, "panel item");
  const meta = el("div", undefined, "item-meta");
  meta.append(el("span", item.item_id, "item-id"));
  const progress = el("progress");
  progress.max = item.total_items;
  progress.value = item.position;
  progress.setAttribute("aria-label", "Item progress");
  meta.append(progress);
  heading.before(meta);
  if (item.stimulus) view.append(el("div", item.stimulus, "stimulus"));
  view.append(el("p", item.prompt, "prompt"));
  view.append(el("p", "Permitted aid: " + item.aid, "aid"));
  const form = el("form");
  form.id = "answer-form";
  renderAnswerFields(form, item, findDraft(item));
  const error = el("p", "", "notice error");
  error.id = "answer-error";
  error.tabIndex = -1;
  form.append(error);
  form.addEventListener("input", () => {
    writeSession("captest-draft", JSON.stringify({
      sitting: state.sitting_id, item: item.item_id, answer: answerFor(item),
    }));
    showItemError("");
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    void run("submit", { item_id: item.item_id, answer: answerFor(item) });
  });
  view.append(form);
  if (item.calculator) renderCalculator(view);
  const actions = el("div", undefined, "actions");
  const submit = el("button", "Submit", "primary");
  submit.type = "submit";
  submit.setAttribute("form", form.id);
  submit.dataset.action = "";
  actions.append(
    submit,
    action("I don’t know", "secondary", () => run("idk", { item_id: item.item_id }))
  );
  view.append(actions);
  const tools = el("div", undefined, "item-tools");
  tools.append(
    action("Show item again", "quiet", () => run("show-again", {}, { redraw: true })),
    action("Clarification", "quiet", () => run("clarification", { item_id: item.item_id })),
    action("End sitting", "quiet danger-text", () => {
      endDialog.returnValue = "cancel";
      endDialog.showModal();
    })
  );
  view.append(tools);
  const note = el("p", clarification, "notice");
  note.id = "clarification-note";
  note.setAttribute("role", "status");
  view.append(note);
}

function evaluateCalculation(expression) {
  // A four-operation calculator with standard precedence and signed operands.
  const operand = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?/;
  let rest = expression;
  const readNumber = () => {
    const match = operand.exec(rest);
    if (!match) throw new Error("Incomplete expression");
    rest = rest.slice(match[0].length);
    return Number(match[0]);
  };
  let term = readNumber();
  let total = 0;
  while (rest) {
    const op = rest[0];
    rest = rest.slice(1);
    const next = readNumber();
    if (op === "*") term *= next;
    else if (op === "/") term /= next;
    else if (op === "+" || op === "-") {
      total += term;
      term = op === "+" ? next : -next;
    } else throw new Error("Unsupported operation");
  }
  const result = total + term;
  if (!Number.isFinite(result)) throw new Error("Number outside range");
  return String(Number(result.toPrecision(15)));
}

function renderCalculator(container) {
  const wrap = el("details", undefined, "calculator");
  wrap.append(el("summary", "Calculator"));
  const display = el("input");
  display.type = "text";
  display.readOnly = true;
  display.setAttribute("aria-label", "Calculator display");
  const symbols = { "/": "÷", "*": "×", "-": "−" };
  const names = { "/": "Divide", "*": "Multiply", "-": "Subtract", "+": "Add", "=": "Equals" };
  let calculationError = false;
  const refresh = () => {
    display.value = calculationError ? "Error" :
      calculatorExpression.replace(/[/*-]/g, symbol => symbols[symbol]);
  };
  const press = key => {
    if (key === "Escape" || key === "Clear") {
      calculatorExpression = "";
      calculationError = false;
    } else if (key === "Backspace") {
      calculatorExpression = calculatorExpression.slice(0, -1);
      calculationError = false;
    } else if (key === "=") {
      try {
        calculatorExpression = evaluateCalculation(calculatorExpression);
        calculationError = false;
      } catch {
        calculationError = true;
      }
    } else {
      if (calculationError) calculatorExpression = "";
      calculationError = false;
      if (calculatorExpression.length < 80) calculatorExpression += key;
    }
    refresh();
  };
  const grid = el("div", undefined, "calc-grid");
  for (const key of ["7", "8", "9", "/", "4", "5", "6", "*",
                     "1", "2", "3", "-", "0", ".", "=", "+"]) {
    const keyButton = button(symbols[key] || key, "secondary", () => press(key));
    if (names[key]) keyButton.setAttribute("aria-label", names[key]);
    grid.append(keyButton);
  }
  display.addEventListener("keydown", event => {
    const key = event.key === "Enter" ? "=" : event.key;
    if (/^[0-9.+*/=-]$/.test(key) || ["Escape", "Backspace"].includes(key)) {
      event.preventDefault();
      press(key);
    }
  });
  wrap.append(display, grid, button("Clear", "quiet", () => press("Clear")));
  refresh();
  container.append(wrap);
}

function confidenceSelections() {
  const selected = new FormData(document.getElementById("confidence-form"));
  return Object.fromEntries(state.confidence.items.map(row => {
    const value = selected.get(row.item_id);
    return [row.item_id, value === null ? null : Number(value)];
  }));
}

function saveConfidence() {
  confidenceDirty = true;
  if (confidenceSave) return;
  const original = state;
  confidenceSave = (async () => {
    while (confidenceDirty && !pending && state === original) {
      confidenceDirty = false;
      try {
        const result = await api("confidence-save", {
          domain: original.confidence.domain, selections: confidenceSelections(),
        });
        if (state !== original || pending) return;
        if (problem === "confidence") showProblem(null, "");
        applyState(result);
      } catch (error) {
        if (state !== original) return;
        confidenceDirty = true;
        if (pending || handleUnauthorized(error, "confidence-save")) return;
        showProblem("confidence", "Your latest ratings couldn’t be saved. Use Submit ratings to try again.");
        break;
      }
    }
  })().finally(() => { confidenceSave = null; });
}

function confidenceAnswer(row) {
  if (row.status === "idk") return "I don’t know";
  if (row.option_text != null) return row.option_text;
  if (row.answer?.text != null) return row.answer.text;
  if (row.answer?.fields) {
    return Object.entries(row.answer.fields)
      .map(([field, answer]) => field + ": " + (String(answer ?? "").trim() ? answer : "Blank")).join("\n");
  }
  return "No answer submitted";
}

function renderConfidence(data) {
  const conf = data.confidence;
  beginScreen("Rate your confidence", "panel");
  view.append(el("p", conf.prompt, "intro"));
  const countdown = el("p", undefined, "confidence-time");
  const countdownValue = el("span");
  countdownValue.id = "confidence-clock";
  countdownValue.setAttribute("role", "timer");
  countdown.append("Ratings lock in ", countdownValue);
  view.append(countdown);
  const form = el("form");
  form.id = "confidence-form";
  for (const row of conf.items) {
    const group = el("fieldset", undefined, "conf-row");
    group.append(el("legend", row.item_id), el("p", confidenceAnswer(row), "conf-answer"));
    const choices = el("div", undefined, "conf-choices");
    for (const choice of conf.choices) {
      choices.append(radioChoice(row.item_id, choice, choice + "%", row.rating === choice, "rating"));
    }
    group.append(choices);
    form.append(group);
  }
  form.addEventListener("change", saveConfidence);
  form.append(action("Submit ratings", "primary", () => run("confidence-submit", {
    domain: conf.domain, selections: confidenceSelections(),
  })));
  view.append(form);
}

function renderTransition(data) {
  beginScreen(data.screen === "break" ? "On a break" : "Section complete", "panel");
  const actions = el("div", undefined, "actions");
  if (data.screen === "break") {
    view.append(el("p", "The test clock keeps running during this break.", "intro"));
    actions.append(action("Resume", "primary", () => run("resume")));
  } else {
    view.append(el("p", "Continue when you’re ready. The test clock keeps running.", "intro"));
    actions.append(action("Continue", "primary", () => run("continue")),
      action("Take a break", "secondary", () => run("break")));
  }
  view.append(actions);
}

function renderRegistrationPaused(data) {
  beginScreen("Registration paused", "panel");
  view.append(el("p", data.message || "Registration is paused while results are reviewed. If you already have a code, you can still sign in.", "intro"));
  view.append(action("Sign out", "quiet", () => run("sign-out")));
}

function renderStatus(data) {
  beginScreen("Your sitting was received", "panel");
  if (data.close_reason === "voided") {
    view.append(el("p", "This sitting was closed before it could be scored, so no results will be published for it. Contact the person who invited you.", "intro"));
  } else if (typeof data.queue_position === "number") {
    view.append(el("p", "You are #" + data.queue_position + " in the scoring queue.", "intro"));
    view.append(el("p", "Scoring takes some time. Your results will appear here when they are ready — sign in again with your name and code to check.", "notice"));
  } else {
    view.append(el("p", "Your results are being prepared. Sign in again with your name and code to check whether they are ready.", "notice"));
  }
  view.append(action("Sign out", "quiet", () => run("sign-out")));
}

function renderResults(data) {
  const result = data.result;
  beginScreen("Your results", "panel");
  for (const domain of result.domains) {
    if (domain.status !== "valid") {
      view.append(el("p", domain.title + " (" + domain.domain + ") — not scored: "
        + (domain.status_note || domain.status) + ".", "domain-line"));
      continue;
    }
    let line = domain.title + " | placement near " + domain.band + " | "
      + domain.score + "/10 criterion index | 95% judged-model placement "
      + "interval [" + domain.interval[0] + "\u2013" + domain.interval[1] + "].";
    if (domain.annotation) line += " (" + domain.annotation + ")";
    view.append(el("p", line, "domain-line"));
  }
  if (result.overall) {
    view.append(el("p", "Equal-weight capability index " + result.overall.score
      + "/10 across nine sampled task domains | 95% judged-model placement "
      + "interval [" + result.overall.interval[0] + "\u2013"
      + result.overall.interval[1] + "].", "overall-line"));
  } else {
    view.append(el("p", "Overall index withheld — the nine-domain profile is "
      + "incomplete, so no overall figure is reported.", "overall-line"));
  }
  const practice = result.practice;
  if (practice) {
    if (practice.advance_message) {
      view.append(el("p", practice.advance_message, "notice"));
    }
    if (practice.label) view.append(el("p", practice.label, "practice-line"));
    if (practice.probe_checks) {
      let checks = practice.probe_checks;
      if (checks.length > 1 && !checks[1].match(/[A-Z]/)) {
        checks = checks[0].toLowerCase() + checks.slice(1);
      }
      view.append(el("p", "The probe checks " + checks + ".", "notice"));
    }
  }
  view.append(action("Sign out", "quiet", () => run("sign-out")));
}

function renderTerminal(data) {
  beginScreen(data.message, "panel");
  if (data.can_resume) view.append(action("Resume", "primary", () => run("resume-interruption")));
  view.append(action("Sign out", "quiet", () => run("sign-out")));
}

function applyState(next, redraw = false) {
  const previous = state;
  const sameScreen = next.screen === previous?.screen && next.item?.item_id === previous?.item?.item_id;
  if (sameScreen && !redraw) {
    syncClock(next);
    return;
  }
  if (!sameScreen) {
    clarification = "";
    calculatorExpression = "";
    if (previous?.screen === "item") {
      try {
        const draft = JSON.parse(readSession("captest-draft"));
        if (draft?.sitting === previous.sitting_id && draft.item === previous.item.item_id) {
          writeSession("captest-draft", null);
        }
      } catch { /* An unreadable draft cannot be restored. */ }
    }
    if (previous?.screen === "confidence" && problem === "confidence") {
      showProblem("ratings-locked", "Time ran out. Only ratings saved before the deadline were kept.");
    }
    confidenceDirty = false;
    if (endDialog.open) endDialog.close("cancel");
    if (problem === "ratings-locked" && next.screen !== "domain_end") showProblem(null, "");
  }
  state = next;
  pauseButton.hidden = !ACTIVE_SCREENS.includes(next.screen);
  if (next.screen === "start") renderStart(next);
  else if (next.screen === "item") renderItem(next);
  else if (next.screen === "confidence") renderConfidence(next);
  else if (["domain_end", "break"].includes(next.screen)) renderTransition(next);
  else if (next.screen === "registration_paused") renderRegistrationPaused(next);
  else if (next.screen === "status") renderStatus(next);
  else if (next.screen === "results") renderResults(next);
  else renderTerminal(next);
  document.getElementById("honour").textContent = next.footer || HONOUR;
  syncClock(next);
  lastPoll = performance.now();
  focusTitle();
}

if (token) void recover();
else renderLogin();

