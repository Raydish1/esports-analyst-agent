// The owner's page of every question the live app answered (server: devpage.py). The list is on the left; choosing a
// question opens its conversation at that question, each turn with its answer and what the agent did, drawn by the Debug
// panel (debug.js) from the same events. The address keeps the choice (#<conversation>/<turn>), so a question can be
// linked to and Back works. Built with textContent only (and markdown.js's render): visitors wrote these texts.

import { debugPanel } from "./debug.js";
import { jagify } from "./jag.js";
import { render } from "./markdown.js";

const $ = (id) => document.getElementById(id);
const main = $("main"), login = $("login"), rows = $("rows"), detail = $("detail");
let questions = [];
let open = null;  // the conversation on the right: { id, node }

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

class LoggedOut extends Error {}

async function get(path) {
  const response = await fetch(path);
  if (response.status === 401) throw new LoggedOut();
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `The server answered ${response.status}.`);
  return response.json();
}

function askPassword() {
  main.hidden = true;
  login.hidden = false;
  $("password").focus();
}

const day = (q) => new Date(q.asked_at).toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" });
const time = (q) => (q.approximate ? "by " : "") + new Date(q.asked_at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });

function meta(q, when) {
  const line = el("div", "dev-meta");
  const at = el("span", null, when);
  if (q.approximate) at.title = "This question's own time wasn't saved, only when its conversation last changed.";
  line.append(at, el("span", null, `${q.steps ?? 0} step${q.steps === 1 ? "" : "s"}, ${q.seconds} s`));
  if (q.models.length) line.append(el("span", null, q.models.join(", ")));
  for (const f of q.flags) line.append(el("span", `dev-flag ${f.kind}`, f.text));
  return line;
}

const address = (q) => `#${q.conversation}/${q.turn}`;

function list() {
  const words = $("search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = questions.filter((q) => (!$("flagged").checked || q.flags.length)
    && words.every((w) => q.question.toLowerCase().includes(w)));
  $("count").textContent = !questions.length ? "No questions yet."
    : shown.length === questions.length ? `${questions.length} questions` : `${shown.length} of ${questions.length} questions`;
  rows.replaceChildren();
  let last = null;
  for (const q of shown) {
    if (day(q) !== last) rows.append(el("h2", "dev-day", last = day(q)));
    const row = el("a", "dev-row");
    row.href = address(q);
    row.append(el("span", "dev-q", q.question), meta(q, time(q)));
    rows.append(row);
  }
  mark();
}

function mark() {
  for (const row of rows.querySelectorAll(".dev-row")) {
    row.setAttribute("aria-current", String(row.getAttribute("href") === location.hash));
  }
}

function turnBlock(t) {
  const block = el("article", "dev-turn");
  block.id = `turn-${t.turn}`;
  block.append(el("h2", null, t.question), meta(t, `${day(t)}, ${time(t)}`));
  const answer = t.events.find((e) => e.type === "answer");
  const said = el("div", "dev-answer");
  for (const note of answer.notes) said.append(el("p", "status note", note));
  if (answer.problem) said.append(el("p", "problem", answer.problem), el("p", "status bad", answer.outcome));
  if (answer.text) said.append(render(answer.text));
  for (const group of answer.suggestions) {
    said.append(el("p", "status", `Choices offered for ${group.name}: ${group.options.map((o) => o.label).join(", ")}`));
  }
  block.append(said);
  if (t.cards) block.append(el("p", "dev-cards", t.cards));
  const work = el("details");
  work.open = true;
  const panel = debugPanel(t.question);
  for (const event of t.events) panel.apply(event);
  work.append(el("summary", null, "What the agent did"), panel.node);
  block.append(work);
  return block;
}

async function show() {
  mark();
  const [id, turn] = location.hash.slice(1).split("/");
  main.classList.toggle("open", Boolean(id));
  if (!id) {
    open = null;
    detail.replaceChildren(el("p", "dev-empty", "Choose a question to see what the agent did."));
    return;
  }
  if (open?.id !== id) {
    const here = open = { id };
    detail.replaceChildren(el("p", "dev-empty", "Loading…"));
    const back = el("button", "dev-back", "All questions");
    back.type = "button";
    back.addEventListener("click", () => { location.hash = ""; });
    try {
      const found = await get(`/api/dev/conversations/${encodeURIComponent(id)}`);
      if (open !== here) return;  // another was chosen meanwhile
      const n = found.turns.length;
      detail.replaceChildren(back, el("p", "dev-about", `Conversation ${id}, ${n} question${n === 1 ? "" : "s"}`
        + (found.database ? `, answered from ${found.database}` : "")), ...found.turns.map(turnBlock));
    } catch (e) {
      if (open !== here) return;
      open = null;
      if (e instanceof LoggedOut) return askPassword();
      detail.replaceChildren(back, el("p", "problem", e.message));
      return;
    }
  }
  for (const block of detail.querySelectorAll(".dev-turn")) block.classList.toggle("chosen", block.id === `turn-${turn}`);
  document.getElementById(`turn-${turn}`)?.scrollIntoView({ block: "start", behavior: "instant" });
}

async function load() {
  try {
    questions = (await get("/api/dev/questions")).questions;
  } catch (e) {
    if (e instanceof LoggedOut) return askPassword();
    main.hidden = false;
    $("count").textContent = `Couldn't load the questions. ${e.message}`;
    return;
  }
  login.hidden = true;
  main.hidden = false;
  open = null;  // its conversation may have new questions too
  list();
  await show();
}

login.addEventListener("submit", async (event) => {
  event.preventDefault();
  $("loginMessage").textContent = "";
  try {
    const response = await fetch("/api/dev/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: $("password").value }),
    });
    if (!response.ok) {
      $("loginMessage").textContent = (await response.json().catch(() => ({}))).detail || "Couldn't log in.";
      return;
    }
  } catch {
    $("loginMessage").textContent = "Couldn't reach the server.";
    return;
  }
  $("password").value = "";
  await load();
});
$("search").addEventListener("input", list);
$("flagged").addEventListener("change", list);
$("refresh").addEventListener("click", load);
window.addEventListener("hashchange", show);

jagify();
load();
