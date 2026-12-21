// The Debug switch and panel: with the switch on, each question gets a panel in the chat that fills in as the
// agent's events arrive, not after the answer. It shows the question as the turn took it, the worked examples
// retrieved, each step (its time and tokens, its thinking, its tool calls with their SQL and rows, any refusal),
// every check that looked at an answer with the message it sent the model, the name corrections, and the final
// answer. A step's thinking shows as the model writes it (thinking_delta events, live mode on Ollama), and the step's
// block replaces it when the step ends. With the switch off the page is as without it. Built with textContent only
// (and markdown.js's render).

import { callBlock } from "./how.js";
import { render } from "./markdown.js";

const KEY = "cortex.debug";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

// The switch, remembered per browser. Storage can be missing or refuse (a private window): then it starts off.
export function debugOn() {
  try { return localStorage.getItem(KEY) === "on"; } catch { return false; }
}

export function debugSwitch(header) {
  const button = el("button", "debug-switch");
  button.type = "button";
  button.setAttribute("role", "switch");
  button.title = "Show the agent's steps, checks and thinking as it works";
  button.append(el("span", "debug-knob"), el("span", "debug-label", "Debug"));
  const set = (on) => {
    button.setAttribute("aria-checked", String(on));
    document.body.classList.toggle("debug-on", on);
  };
  set(debugOn());
  button.addEventListener("click", () => {
    const on = button.getAttribute("aria-checked") !== "true";
    set(on);
    try { localStorage.setItem(KEY, on ? "on" : "off"); } catch { /* not remembered */ }
  });
  header.append(button);
}

function tokens(t) {
  if (!t || (t.prompt == null && t.output == null)) return "";
  const n = (x) => (x == null ? "?" : Number(x).toLocaleString());
  return ` · ${n(t.prompt)} tokens in, ${n(t.output)} out`;
}

function checkBox(check) {
  const sent = String(check.action || "").startsWith("sent back");
  const box = el("div", `check dbg-check${sent ? " sent" : ""}`);
  box.append(el("strong", null, `${check.check}: ${check.action || "fired"}`));
  if (check.message) {
    box.append(el("div", "dbg-sub", "Message to the model"));
    box.append(el("p", "dbg-message", check.message));
  }
  if (check.details) box.append(el("pre", "dbg-details", JSON.stringify(check.details, null, 1)));
  return box;
}

function stepBlock(step) {
  const block = el("section", "how-step dbg-step");
  block.append(el("h4", null, `Step ${step.step}` + (step.seconds ? ` · ${step.seconds} s` : "") + tokens(step.tokens)
    + (step.model ? ` · ${step.model}` : "")));
  if (step.thought) block.append(el("p", "thought", step.thought));
  if (step.thinking && step.thinking.length > (step.thought || "").length) {
    const full = el("details", "dbg-thinking");
    full.append(el("summary", null, `Full thinking (${step.thinking.length.toLocaleString()} characters)`));
    full.append(el("pre", null, step.thinking));
    block.append(full);
  }
  for (const call of step.calls) {
    const node = callBlock(call);
    if (call.refusal) {
      const why = el("div", "check dbg-check sent");
      why.append(el("strong", null, `Refused before it ran: ${call.refusal.check}`));
      why.append(el("pre", "dbg-details", JSON.stringify(call.refusal.detail)));
      node.insertBefore(why, node.children[1] || null);
    }
    block.append(node);
  }
  if (!step.calls.length) block.append(el("p", "status", step.suggested ? "Asked which player was meant." : "Wrote an answer."));
  for (const check of step.all_checks || []) block.append(checkBox(check));
  for (const swap of step.name_swaps || []) {
    block.append(el("p", "status", `Name corrected in the answer: ${swap.from} → ${swap.to}` +
      (swap.times > 1 ? ` (${swap.times} times)` : "")));
  }
  return block;
}

// One question's panel. apply(event) takes each event of the question's stream as it arrives.
export function debugPanel(question) {
  const panel = el("section", "debug-panel");
  panel.append(el("div", "dbg-title", "Debug"), el("p", "dbg-question", question));
  const head = el("div", "dbg-head");
  const steps = el("div", "dbg-steps");
  const live = el("p", "dbg-live", "Waiting to start");
  const end = el("div", "dbg-end");
  panel.append(head, steps, live, end);
  let started = Date.now();
  let writing = null;  // the step whose thinking is coming in: { step, block, box, text }

  // A piece of a step's thinking: the first opens a live block for the step, the rest add to it, following the end
  // unless the reader has scrolled up in it
  const thought = (event) => {
    if (!writing || writing.step !== event.step) {
      const block = el("section", "how-step dbg-step");
      block.append(el("h4", null, `Step ${event.step} · thinking as it's written`));
      const box = el("pre", "dbg-details dbg-stream");
      const text = document.createTextNode("");
      box.append(text);
      block.append(box);
      steps.append(block);
      writing = { step: event.step, block, box, text };
    }
    const following = writing.box.scrollHeight - writing.box.scrollTop - writing.box.clientHeight < 24;
    writing.text.appendData(event.text);
    if (following) writing.box.scrollTop = writing.box.scrollHeight;
  };

  let ended = false;  // an error can come from the stream and again from the page: show it once
  const apply = (event) => {
    if (ended) return;
    if (event.type === "answer" || event.type === "error") ended = true;
    const at = `${((Date.now() - started) / 1000).toFixed(1)} s`;
    switch (event.type) {
      case "queued":
        live.textContent = event.ahead > 0 ? `Queued: ${event.ahead} ahead` : "Next in line";
        break;
      case "started":
        started = Date.now();
        live.textContent = "Started";
        break;
      case "settled": {
        const p = el("div", "dbg-row");
        p.append(el("strong", null, `Taken as (${event.how}): `), document.createTextNode(event.text));
        head.append(p);
        break;
      }
      case "examples": {
        const p = el("div", "dbg-row");
        p.append(el("strong", null, "Worked examples retrieved: "));
        const list = event.examples || [];
        p.append(document.createTextNode(list.length
          ? list.map((e) => `${e.id} (${e.shape}${e.similarity != null ? `, ${Number(e.similarity).toFixed(2)}` : ""})`).join(", ")
          : event.skipped || "none above the threshold"));
        head.append(p);
        break;
      }
      case "thinking": live.textContent = `Step ${event.step}, ${at}: the model is thinking (${event.label})`; break;
      case "thinking_delta": thought(event); break;
      case "tool_started": live.textContent = `Step ${event.step}, ${at}: running ${event.tool} (${event.label})`; break;
      case "step": {
        const block = stepBlock(event);
        if (writing && writing.step === event.step) writing.block.replaceWith(block);  // the live thinking, done
        else steps.append(block);
        writing = null;
        live.textContent = `Step ${event.step} done at ${at}`;
        break;
      }
      case "answer": {
        live.remove();
        const box = el("div", "dbg-answer");
        const meta = [`Outcome: ${event.outcome || "none"}`];
        if (event.steps != null) meta.push(`${event.steps} step${event.steps === 1 ? "" : "s"}`);
        if (event.model_seconds != null) meta.push(`${event.model_seconds} s of model time`);
        box.append(el("div", "dbg-title", "Final answer"), el("p", "status", meta.join(" · ")));
        for (const note of event.notes || []) box.append(el("p", "status note", note));
        if (event.problem) box.append(el("p", "status bad", event.problem));
        if (event.text) box.append(render(event.text));
        end.append(box);
        break;
      }
      case "error":
        live.remove();
        end.append(el("p", "status bad", `Error: ${event.message}`));
        break;
    }
  };
  return { node: panel, apply };
}
