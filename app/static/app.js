// The Cortex page: the chat on the left asks the backend and follows each question's event stream; each answer's
// result card goes on the right, under the particle hero. Every value from the server goes into the page through
// textContent (or markdown.js and the card renderers, which use it too).

import { renderCards } from "./cards.js";
import { debugOn, debugPanel, debugSwitch } from "./debug.js";
import { startHero } from "./hero.js";
import { how, tableBlock } from "./how.js";
import { render } from "./markdown.js";

const $ = (id) => document.getElementById(id);
const messages = $("messages");
const right = $("right");
const form = $("composer");
const box = $("q");
const send = form.querySelector(".send");
const SUGGESTIONS = 4;
const REVEAL_MS = 800;  // the longest the controls stay hidden for the server's reply and the fonts

const state = { conversation: null, busy: false, results: 0, demo: null, demoAsked: [], model: null };

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await response.json(); } catch { /* an empty or non-JSON body */ }
  if (!response.ok) {
    const detail = data && data.detail;
    throw Object.assign(new Error(typeof detail === "string" ? detail : `The server answered ${response.status}.`),
      { status: response.status });
  }
  return data;
}

async function newConversation() {
  state.conversation = (await api("/api/conversations", state.model ? { model: state.model } : {})).conversation_id;
}

function setBusy(busy) {
  state.busy = busy;
  for (const b of [send, ...document.querySelectorAll("#suggest button")]) b.setAttribute("aria-disabled", String(busy));
}

// Chat

function addMsg(kind, ...content) {
  const m = el("div", `msg ${kind} jag`);
  m.dataset.jag = "bubble";
  m.append(...content);
  messages.append(m);
  jagify(m);
  messages.scrollTop = messages.scrollHeight;
  return m;
}

function typingBubble() {
  const row = el("div", "typing-row");
  const dots = el("span", "typing");
  dots.setAttribute("aria-label", "Working");
  dots.append(el("i"), el("i"), el("i"));
  const line = el("span", "progress-line");
  row.append(dots, line);
  const bubble = addMsg("bot", row);
  bubble.progress = (text) => { line.textContent = text; };
  return bubble;
}

function notesList(notes) {
  const list = el("ul", "notes");
  list.setAttribute("role", "note");
  for (const note of notes) list.append(el("li", null, note));
  return list;
}

// Buttons that answer "which player did you mean?": one sends its ordinal; with two names, Send sends both.
function suggestionButtons(groups) {
  const block = el("div", "suggestions");
  const chosen = {};
  const sendBoth = el("button", "choice", "Send");
  sendBoth.type = "button";
  sendBoth.disabled = true;
  const lock = () => block.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  for (const group of groups) {
    block.append(el("h3", null, groups.length > 1 ? `Which “${group.name}”?` : "Did you mean:"));
    const choices = el("div", "choices");
    group.options.forEach((option, i) => {
      const button = el("button", "choice");
      button.type = "button";
      button.setAttribute("aria-pressed", "false");
      button.append(el("span", "name", option.label));
      if (option.detail) button.append(el("span", "detail", option.detail));
      button.addEventListener("click", () => {
        if (state.busy) return;
        if (groups.length === 1) {
          button.setAttribute("aria-pressed", "true");
          lock();
          ask(option.reply);
          return;
        }
        chosen[group.name] = i;
        choices.querySelectorAll(".choice").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
        sendBoth.disabled = groups.some((g) => !(g.name in chosen));
      });
      choices.append(button);
    });
    block.append(choices);
  }
  if (groups.length > 1) {
    sendBoth.addEventListener("click", () => {
      if (state.busy) return;
      lock();
      ask(groups.map((g) => `${g.options[chosen[g.name]].reply} for ${g.name}`).join(", "));
    });
    block.append(sendBoth);
  }
  return block;
}

// Results

// The table a card shows when the answer has no stat card: the main table of the turn's last data tool call.
const MAIN_TABLE = { event_results: 1, player_results: 0, head_to_head: 0, rank_players: 0, run_sql: 0 };

function mainTable(steps) {
  for (const step of [...steps].reverse()) {
    for (const call of [...step.calls].reverse()) {
      if (!(call.tool in MAIN_TABLE) || call.result.kind === "error" || call.refused) continue;
      const tables = call.result.tables || [];
      const t = tables[MAIN_TABLE[call.tool]] || tables[0];
      if (t && t.rows && t.rows.length) return t;
    }
  }
  return null;
}

function scrollToResult(card) {
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.classList.remove("flash");
  void card.offsetWidth;
  card.classList.add("flash");
}

function resultCard(question, turn) {
  const n = ++state.results;
  const card = el("article", "result jag enter");
  card.dataset.jag = "card";
  card.id = `result-${n}`;
  const meta = el("div", "meta");
  meta.append(el("span", "tag", `Result #${n}`),
    el("span", "ts", new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })));
  const body = el("div", "result-body");
  if (turn.figures.length) body.append(renderCards(turn.figures));
  if (turn.table) body.append(tableBlock(turn.table));
  if (turn.steps.length) body.append(how(turn.steps, turn.examples));
  card.append(meta, el("h2", null, question), body);
  const wrap = el("div", "shadow-dark");
  wrap.append(card);
  right.append(wrap);
  jagify(wrap);
  requestAnimationFrame(() => scrollToResult(card));
  return { card, n };
}

// A question

// One event of a question's stream, from the server or from the demo's recording.
function apply(event, turn, bubble) {
  if (turn.debug) {
    const pinned = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 80;
    turn.debug.apply(event);
    if (pinned) messages.scrollTop = messages.scrollHeight;  // follow the panel as it grows, unless scrolled up
  }
  switch (event.type) {
    case "queued":
      bubble.progress(event.ahead > 0 ? `Waiting: ${event.ahead} question${event.ahead === 1 ? "" : "s"} ahead` : "Next in line");
      break;
    case "waiting": bubble.progress(event.label); break;
    case "started": bubble.progress("Starting"); break;
    case "thinking": bubble.progress(event.label); break;
    case "tool_started": bubble.progress(event.label); break;
    case "step": turn.steps.push(event); break;
    case "examples": turn.examples = event.examples; break;
    case "answer": turn.answer = event; break;
    case "figures": turn.figures = event.figures; break;
    case "error": turn.error = event.message; break;
  }
}

// A tunnel can hold an event stream back until it ends (Cloudflare's quick tunnels do), so away from this machine the
// page polls instead: each poll answers as soon as there's a new event, or after two seconds with none.
const LOCAL = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);

async function poll(jobId, turn, bubble) {
  let after = 0;
  for (let failures = 0; failures < 5;) {
    let out;
    try {
      out = await api(`/api/jobs/${encodeURIComponent(jobId)}/poll?after=${after}`);
      failures = 0;
    } catch (error) {
      if (error.status === 404) break;
      failures += 1;
      await new Promise((r) => setTimeout(r, 1000));
      continue;
    }
    for (const event of out.events) {
      if (event.type === "done") return;
      apply(event, turn, bubble);
    }
    after = out.next;
    if (out.finished) return;
  }
  turn.error = turn.error || "The connection to the server was lost.";
}

function follow(jobId, turn, bubble) {
  if (!LOCAL) return poll(jobId, turn, bubble);
  return new Promise((resolve) => {
    const source = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
    let ended = false;
    source.onmessage = (message) => {
      const event = JSON.parse(message.data);
      if (event.type === "done") {
        ended = true;
        source.close();
        resolve();
        return;
      }
      apply(event, turn, bubble);
    };
    source.onerror = () => {
      if (!ended && source.readyState === EventSource.CLOSED) {
        turn.error = turn.error || "The connection to the server was lost.";
        resolve();
      }
    };
  });
}

function reply(question, turn) {
  if (turn.error) {
    const m = addMsg("bot error", el("p", null, turn.error));
    if (turn.steps.length) m.append(how(turn.steps, turn.examples));  // the steps before it stopped
    return;
  }
  const a = turn.answer;
  const parts = [];
  if (a.notes.length) parts.push(notesList(a.notes));
  if (a.problem) parts.push(el("p", "problem", a.problem));
  if (a.text) parts.push(render(a.text));
  if (a.suggestions.length) parts.push(suggestionButtons(a.suggestions));
  const listed = turn.figures.some((f) => f.kind === "leaderboard");  // a leaderboard keeps the full table under it
  turn.table = a.outcome === "answered" && (!turn.figures.length || listed) ? mainTable(turn.steps) : null;
  if (a.outcome === "answered" && (turn.figures.length || turn.table)) {
    const { card, n } = resultCard(question, turn);
    const chip = el("button", "result-chip", `View result #${n} →`);
    chip.type = "button";
    chip.addEventListener("click", () => scrollToResult(card));
    parts.push(chip);
  }
  addMsg("bot", ...parts);
}

async function ask(question) {
  question = question.trim();
  if (!question || state.busy) return;
  setBusy(true);
  document.body.classList.add("chatting");  // the title folds away and the chat fills the column
  addMsg("user", document.createTextNode(question));
  const turn = { steps: [], examples: [], figures: [], answer: null, error: null, table: null, debug: null };
  if (debugOn()) {  // the Debug switch: a panel that fills in as the events arrive (debug.js)
    turn.debug = debugPanel(question);
    messages.append(turn.debug.node);
  }
  const bubble = typingBubble();
  if (state.demo) {
    await playDemo(question, turn, bubble);
    bubble.remove();
    if (turn.answer) reply(question, turn);
    else addMsg("bot", el("p", null, "This preview only has recorded answers for the sample questions: pick one above the box."));
    setBusy(false);
    box.focus();
    return;
  }
  const body = turn.debug ? { question, debug: true } : { question };  // with Debug on, the thinking streams in
  try {
    let job;
    try {
      if (!state.conversation) await newConversation();  // opened at the first question, not on page load
      job = await api(`/api/conversations/${state.conversation}/questions`, body);
    } catch (error) {
      if (error.status !== 404) throw error;
      await newConversation();  // the conversation expired: start a new one
      job = await api(`/api/conversations/${state.conversation}/questions`, body);
    }
    await follow(job.job_id, turn, bubble);
  } catch (error) {
    turn.error = error.message;
  }
  bubble.remove();
  if (!turn.answer && !turn.error) turn.error = "No answer came back.";
  if (turn.error && turn.debug) turn.debug.apply({ type: "error", message: turn.error });
  reply(question, turn);
  setBusy(false);
  box.focus();
}

// Setup

form.addEventListener("submit", (e) => {
  e.preventDefault();
  if (!box.value.trim() || state.busy) return;
  const question = box.value;
  box.value = "";
  ask(question);
});

async function restart() {
  if (state.busy) return;
  messages.querySelectorAll(".msg").forEach((m, i) => { if (i > 0) m.remove(); });  // keep the greeting
  messages.querySelectorAll(".debug-panel").forEach((m) => m.remove());
  right.querySelectorAll(".shadow-dark").forEach((r) => r.remove());
  state.results = 0;
  state.demoAsked = [];
  document.body.classList.remove("chatting");
  state.conversation = null;  // the next question opens a new one
  window.scrollTo({ top: 0, behavior: "smooth" });
  box.focus();
}

$("restart").addEventListener("click", restart);

// Live mode with more than one model: a picker beside "New conversation". A conversation keeps the model it was
// opened with, so picking another starts a new one. A model the server can't use here (a public site, the GPU off)
// is listed grayed out, with why, and can't be picked.
function modelPicker(models) {
  const label = el("label", "model-pick");
  label.append(el("span", null, "Model"));
  const select = el("select");
  select.id = "model";
  for (const m of models) {
    const option = el("option", null, m.disabled ? `${m.label} · ${m.disabled.toLowerCase()}` : m.label);
    option.value = m.id;
    option.disabled = Boolean(m.disabled);
    if (m.disabled) option.title = m.disabled;
    select.append(option);
  }
  select.value = state.model;
  select.addEventListener("change", async () => {
    if (state.busy) { select.value = state.model; return; }
    state.model = select.value;
    modeBadge(models);
    await restart();
  });
  label.append(select);
  document.querySelector(".chat-foot").prepend(label);
}

function modeBadge(models) {
  const badge = $("mode");
  const chosen = models.find((m) => m.id === state.model);
  badge.textContent = chosen && models.length > 1 ? `Live · ${chosen.label.replace(/ \(.*\)$/, "")}` : "Live";
  freeNote(state.model === "gemini");
}

// Gemini's free tier lets Google use what it's sent to improve its products: said under the chat while it answers.
function freeNote(on) {
  let note = document.querySelector(".model-note");
  if (!on) { note?.remove(); return; }
  if (!note) {
    note = el("p", "model-note", "Answers come from Google's Gemini (free tier). Google may use questions sent to it"
      + " to improve its products, so don't type anything private.");
    document.querySelector(".chat-foot").after(note);
  }
}

async function init() {
  debugSwitch(document.querySelector(".site-header .bar"));
  let reveal;
  const shown = new Promise((resolve) => {
    reveal = () => {
      document.body.classList.remove("loading");
      setTimeout(resolve, 300);  // once the controls have faded in (cortex.css)
    };
  });
  setTimeout(reveal, REVEAL_MS);
  startHero($("particles"), $("heroName"), $("hero"), shown);
  try {
    const info = await api("/api/info");
    const badge = $("mode");
    badge.textContent = info.mode === "live" ? "Live" : "Replay";
    badge.title = info.mode === "live" ? "Answers come from the model now."
      : "Answers are recorded model replies, run again through the agent and its tools.";
    badge.classList.toggle("live", info.mode === "live");
    badge.hidden = false;
    if (info.mode === "live" && info.models?.length) {
      state.model = (info.models.find((m) => !m.disabled) || info.models[0]).id;
      if (info.models.length > 1) modelPicker(info.models);
      modeBadge(info.models);
    }
    const suggest = $("suggest");
    for (const q of info.examples.slice(0, SUGGESTIONS)) {
      const b = el("button", null, q);
      b.type = "button";
      b.addEventListener("click", () => ask(q));
      suggest.append(b);
    }
  } catch (error) {
    await offline();
  }
  await document.fonts.ready;
  reveal();
}

// No backend answered: the page is on a static host (a preview, such as GitHub Pages) or the server is down. The page
// and the hero still work; questions are switched off, and the chat says why.
async function offline() {
  let demo = null;
  try { demo = await api("demo/demo.json"); } catch { /* no demo here either */ }
  if (!demo) {
    addMsg("bot", el("p", null, "This is a preview of the page: the agent isn't connected here yet, so questions are off."));
    box.disabled = true;
    box.placeholder = "Questions are off in this preview";
    send.setAttribute("aria-disabled", "true");
    state.busy = true;
    return;
  }
  state.demo = demo;
  const badge = $("mode");
  badge.textContent = "Demo";
  badge.title = "No agent is connected here: the sample questions play back recorded answers.";
  badge.hidden = false;
  addMsg("bot", el("p", null, "This preview has no agent connected, so it plays back recorded answers to the sample questions below."));
  const suggest = $("suggest");
  for (const conversation of demo.conversations) {
    const q = conversation[0].question;
    const b = el("button", null, q);
    b.type = "button";
    b.addEventListener("click", () => ask(q));
    suggest.append(b);
  }
}

// Demo playback: the recorded turn whose question matches, after the questions asked before it in its conversation
// (so "the first one" plays only after its question), with a pause between progress steps.
const normal = (q) => q.trim().replace(/\s+/g, " ").replace(/[?.!\s]+$/, "").toLowerCase();

async function playDemo(question, turn, bubble) {
  const asked = state.demoAsked || [];
  let found = null;
  for (const conversation of state.demo.conversations) {
    const i = conversation.findIndex((t) => normal(t.question) === normal(question));
    if (i < 0) continue;
    const before = conversation.slice(0, i).map((t) => normal(t.question));
    if (before.every((q, k) => normal(asked[asked.length - before.length + k] || "") === q)) {
      found = conversation[i];
      break;
    }
  }
  if (!found) return;
  state.demoAsked = [...asked, question];
  const pause = (ms) => new Promise((r) => setTimeout(r, ms));
  for (const event of found.events) {
    apply(event, turn, bubble);
    if (event.type === "thinking" || event.type === "tool_started") await pause(550);
  }
}

init();
