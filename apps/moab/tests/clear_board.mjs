// Clear drops the boards drawn in the conversation and does not post a new context selection.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const shellPath = join(dirname(fileURLToPath(import.meta.url)), "../static/shell/shell.js");
const shell = readFileSync(shellPath, "utf8");

function element(tag) {
  const listeners = new Map();
  return {
    tag,
    className: "",
    textContent: "",
    value: "",
    hidden: false,
    dataset: {},
    children: [],
    append(...nodes) { this.children.push(...nodes); },
    appendChild(node) { this.children.push(node); return node; },
    remove() {},
    replaceWith() {},
    replaceChildren() { this.children = []; },
    setAttribute() {},
    removeAttribute() {},
    getAttribute() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener(type, fn) {
      const list = listeners.get(type) || [];
      list.push(fn);
      listeners.set(type, list);
    },
    dispatchEvent(event) {
      for (const fn of listeners.get(event.type) || []) fn(event);
    },
  };
}

function listen(target) {
  const listeners = new Map();
  target.addEventListener = (type, fn) => {
    const list = listeners.get(type) || [];
    list.push(fn);
    listeners.set(type, list);
  };
  target.dispatchEvent = (event) => {
    for (const fn of listeners.get(event.type) || []) fn(event);
  };
  return target;
}

async function drain() {
  for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
}

const posts = [];
let releaseClear = null;
let nextToken = "signed-a";
let nextShape = "board";
const selected = ["homeassistant"];

const elements = new Map();
for (const id of ["ask", "question", "thread", "status", "clear-board", "selected-context", "context-tiles", "query-history", "pinned-result"]) {
  elements.set(id, element(id));
}
elements.get("ask").dataset = {
  url: "/monitor/analytics/ask/query",
  clear: "/monitor/analytics/ask/clear",
  context: "/monitor/analytics/context",
  historyBaseline: "abos",
  historyLimit: "20",
};
elements.get("selected-context").textContent = '["homeassistant"]';
elements.get("query-history").textContent = "{}";
elements.get("pinned-result").hidden = true;

const sandbox = listen({
  Event,
  console,
  Date,
  Promise,
  JSON,
  Intl,
  TextEncoder,
  setImmediate,
  queueMicrotask,
  crypto: { randomUUID: () => "board-1" },
});
vm.createContext(sandbox);
sandbox.window = sandbox;
sandbox.document = listen({
  getElementById: (id) => elements.get(id) || null,
  createElement: (tag) => element(tag),
  createTextNode: (text) => ({ textContent: text }),
  querySelector: (selector) => (selector === 'meta[name="csrf-token"]' ? { content: "token" } : null),
  querySelectorAll: () => [],
});
sandbox.MoabCanvas = { adopt() {}, mount() {}, unmount() {} };
sandbox.MoabSelection = { keys: () => selected.slice(), nameOf: (key) => key };
sandbox.fetch = (url, options) => {
  const body = JSON.parse(options.body);
  const entry = { url, body, keepalive: Boolean(options.keepalive) };
  posts.push(entry);
  if (String(url).endsWith("/clear")) {
    return new Promise((resolve) => {
      releaseClear = () => resolve({ ok: true, status: 200, json: async () => ({ cleared: body.boards.length }) });
    });
  }
  const token = nextToken;
  const shape = nextShape;
  return Promise.resolve({
    ok: true,
    status: 200,
    json: async () => ({ shape, feedback_token: token, board_ref: shape === "board" ? `ref-${token}` : "", source: "integration" }),
  });
};

vm.runInContext(shell, sandbox, { filename: shellPath });

function submit(text) {
  elements.get("question").value = text;
  elements.get("ask").dispatchEvent(new sandbox.Event("submit"));
}

submit("Show nodes");
await drain();
nextToken = "signed-b";
submit("Show storage");
await drain();
nextShape = "stack";
nextToken = "not-a-board";
submit("What is a node?");
await drain();

const beforeClear = posts.length;
elements.get("clear-board").dispatchEvent(new sandbox.Event("click"));
await drain();
submit("Show nodes again");
await drain();
if (posts.length !== beforeClear + 1) {
  console.error(JSON.stringify({ error: "the next question was sent before Clear finished dropping board state", posts }));
  process.exit(1);
}
if (!posts[posts.length - 1].url.endsWith("/clear")) {
  console.error(JSON.stringify({ error: "Clear did not post the boards", posts }));
  process.exit(1);
}
releaseClear();
await drain();

const cleared = posts.find((entry) => entry.url.endsWith("/clear"));
const clearAt = posts.findIndex((entry) => entry.url.endsWith("/clear"));
const askedAgain = posts.filter((entry) => entry.url.endsWith("/query"));
const steerSeqs = posts.slice(0, clearAt).filter((entry) => entry.body.write_seq).map((entry) => entry.body.write_seq);
const result = {
  selection: selected,
  contextPosts: posts.filter((entry) => entry.url.endsWith("/context")).length,
  clearedBoards: cleared.body.boards.map((board) => board.board),
  clearSeq: cleared.body.write_seq,
  steerSeqs,
  keepalive: cleared.keepalive,
  asks: askedAgain.length,
  askedWhileClearing: true,
};
const expectedBoards = ["ref-signed-a", "ref-signed-b"];
if (JSON.stringify(result.clearedBoards) !== JSON.stringify(expectedBoards)) {
  console.error(JSON.stringify({ error: "Clear posted the wrong boards", result }));
  process.exit(1);
}
if (!steerSeqs.length || steerSeqs.some((seq) => !(result.clearSeq > seq))) {
  console.error(JSON.stringify({ error: "Clear was not a newer write than the steer already sent", result }));
  process.exit(1);
}
if (!result.keepalive || result.contextPosts !== 0 || result.selection[0] !== "homeassistant" || !result.askedWhileClearing) {
  console.error(JSON.stringify({ error: "Clear changed the selection or did not hold the next question", result }));
  process.exit(1);
}
console.log(JSON.stringify(result));
