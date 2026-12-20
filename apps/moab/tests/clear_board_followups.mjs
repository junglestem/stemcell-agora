// Clear stays inside the server's batch limits, a failed drop is not treated as success,
// and a steering reply that lands after Clear does not redraw the board.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const shellPath = join(dirname(fileURLToPath(import.meta.url)), "../static/shell/shell.js");
const shell = readFileSync(shellPath, "utf8");

function element(tag) {
  const listeners = new Map();
  const node = {
    tag,
    className: "",
    textContent: "",
    value: "",
    hidden: false,
    dataset: {},
    children: [],
    parent: null,
    removed: 0,
    append(...nodes) {
      for (const child of nodes) {
        if (child) child.parent = node;
        node.children.push(child);
      }
    },
    appendChild(child) {
      if (child) child.parent = node;
      node.children.push(child);
      return child;
    },
    remove() {
      node.removed += 1;
      if (node.parent) node.parent.children = node.parent.children.filter((child) => child !== node);
    },
    replaceWith(next) {
      if (!node.parent) return;
      const kids = node.parent.children;
      const index = kids.indexOf(node);
      if (index >= 0) {
        if (next) next.parent = node.parent;
        kids.splice(index, 1, next);
      }
    },
    replaceChildren() { node.children = []; },
    setAttribute() {},
    removeAttribute() {},
    getAttribute() { return null; },
    querySelector() { return null; },
    querySelectorAll(selector) {
      const want = selector.startsWith(".") ? selector.slice(1) : "";
      const found = [];
      const walk = (current) => {
        const names = String(current.className || "").split(/\s+/);
        if (want && names.includes(want)) found.push(current);
        for (const child of current.children || []) walk(child);
      };
      for (const child of node.children) walk(child);
      return found;
    },
    addEventListener(type, fn) {
      const list = listeners.get(type) || [];
      list.push(fn);
      listeners.set(type, list);
    },
    dispatchEvent(event) {
      for (const fn of listeners.get(event.type) || []) fn(event);
    },
  };
  return node;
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
  for (let i = 0; i < 8; i += 1) await new Promise((resolve) => setImmediate(resolve));
}

function bodyBytes(body) {
  return new TextEncoder().encode(typeof body === "string" ? body : JSON.stringify(body)).length;
}

function boot({ dataset, onQuery, onClear }) {
  const posts = [];
  const adopted = [];
  const elements = new Map();
  for (const id of ["ask", "question", "thread", "status", "clear-board", "selected-context", "query-history", "pinned-result"]) {
    elements.set(id, element(id));
  }
  elements.get("ask").dataset = {
    url: "/monitor/analytics/ask/query",
    clear: "/monitor/analytics/ask/clear",
    historyBaseline: "abos",
    historyLimit: "20",
    ...dataset,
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
  sandbox.window = sandbox;
  sandbox.document = listen({
    getElementById: (id) => elements.get(id) || null,
    createElement: (tag) => element(tag),
    createTextNode: (text) => ({ textContent: text, children: [] }),
    querySelector: (selector) => (selector === 'meta[name="csrf-token"]' ? { content: "token" } : null),
    querySelectorAll: () => [],
  });
  sandbox.MoabCanvas = {
    adopt() { adopted.push("adopt"); },
    mount() {},
    unmount() {},
  };
  sandbox.MoabSelection = { keys: () => ["homeassistant"], nameOf: (key) => key };
  sandbox.fetch = (url, options) => {
    const body = JSON.parse(options.body);
    const entry = { url, body, raw: options.body, keepalive: Boolean(options.keepalive) };
    posts.push(entry);
    if (String(url).endsWith("/clear")) return onClear(entry);
    return onQuery(entry, posts);
  };
  vm.createContext(sandbox);
  vm.runInContext(shell, sandbox, { filename: shellPath });
  return {
    posts,
    adopted,
    status: elements.get("status"),
    thread: elements.get("thread"),
    submit(text) {
      elements.get("question").value = text;
      elements.get("ask").dispatchEvent(new sandbox.Event("submit"));
    },
    clickClear() {
      elements.get("clear-board").dispatchEvent(new sandbox.Event("click"));
    },
  };
}

function ok(data) {
  return Promise.resolve({ ok: true, status: 200, json: async () => data });
}

const report = {};

// The counted case removes the messages, so they are no longer in the tree. Count removals directly.
{
  const byteBudget = 20000;
  let n = 0;
  let removed = 0;
  const page = boot({
    dataset: { clearLimit: "2", clearBytes: String(byteBudget) },
    onQuery: () => {
      n += 1;
      return ok({ shape: "board", feedback_token: `signed-${n}`, board_ref: `ref-${n}`, source: "integration" });
    },
    onClear: () => ok({ cleared: 1 }),
  });
  const thread = page.thread;
  const original = thread.querySelectorAll;
  thread.querySelectorAll = function (selector) {
    const nodes = original.call(thread, selector);
    for (const node of nodes) {
      const drop = node.remove;
      node.remove = () => { removed += 1; drop.call(node); };
    }
    return nodes;
  };
  page.submit("one");
  await drain();
  page.submit("two");
  await drain();
  page.submit("three");
  await drain();
  page.clickClear();
  await drain();
  const clears = page.posts.filter((entry) => entry.url.endsWith("/clear"));
  page.submit("four");
  await drain();
  const clearAt = page.posts.findIndex((entry) => entry.url.endsWith("/clear"));
  report.counted = {
    sizes: clears.map((entry) => entry.body.boards.length),
    bytes: clears.map((entry) => bodyBytes(entry.raw)),
    byteBudget,
    questionAfter: page.posts.slice(clearAt + clears.length).some((entry) => entry.url.endsWith("/query")),
    removed,
  };
}

// Two refs do not fit in one body, so Clear sends them as two posts.
{
  const one = bodyBytes({ boards: [{ board: "ref-a" }], write_seq: 9007199254740991 });
  let n = 0;
  const refs = ["ref-a", "ref-b"];
  const page = boot({
    dataset: { clearLimit: "40", clearBytes: String(one) },
    onQuery: () => {
      const ref = refs[n];
      n += 1;
      return ok({ shape: "board", feedback_token: `signed-${n}`, board_ref: ref, source: "integration" });
    },
    onClear: () => ok({ cleared: 1 }),
  });
  page.submit("one");
  await drain();
  page.submit("two");
  await drain();
  page.clickClear();
  await drain();
  const clears = page.posts.filter((entry) => entry.url.endsWith("/clear"));
  report.split = {
    sizes: clears.map((entry) => entry.body.boards.length),
    bytes: clears.map((entry) => bodyBytes(entry.raw)),
    byteBudget: one,
  };
}

// A refused drop leaves the conversation on screen and does not send the question that was waiting on it.
{
  let releaseClear = null;
  const page = boot({
    dataset: { clearLimit: "40", clearBytes: "20000" },
    onQuery: () => ok({ shape: "board", feedback_token: "signed-a", board_ref: "ref-a", source: "integration" }),
    onClear: () => new Promise((resolve) => {
      releaseClear = () => resolve({ ok: false, status: 400, json: async () => ({ error: "Send the cleared boards." }) });
    }),
  });
  page.submit("Show nodes");
  await drain();
  const before = page.posts.length;
  page.clickClear();
  await drain();
  page.submit("Show nodes again");
  await drain();
  if (page.posts.length !== before + 1) {
    report.failure = { posts: page.posts.length - before, remaining: 0, status: page.status.textContent, questionAfter: true };
  } else {
    releaseClear();
    await drain();
    report.failure = {
      posts: page.posts.slice(before).filter((entry) => entry.url.endsWith("/clear")).length,
      remaining: page.thread.querySelectorAll(".msg").length,
      status: page.status.textContent,
      questionAfter: page.posts.slice(before).some((entry) => entry.url.endsWith("/query")),
    };
  }
}

// The steering response is released only after Clear has been accepted.
{
  let releaseSteer = null;
  let queries = 0;
  const page = boot({
    dataset: { clearLimit: "40", clearBytes: "20000" },
    onQuery: () => {
      queries += 1;
      if (queries === 1) return ok({ shape: "board", feedback_token: "signed-a", board_ref: "ref-a", source: "integration" });
      return new Promise((resolve) => {
        releaseSteer = () => resolve({
          ok: true,
          status: 200,
          json: async () => ({
            shape: "board", feedback_token: "signed-b", board_ref: "ref-b", source: "integration",
            steer: { status: "steered", reply: "Narrowed." },
          }),
        });
      });
    },
    onClear: () => ok({ cleared: 1 }),
  });
  page.submit("Show nodes");
  await drain();
  page.submit("Only the first");
  await drain();
  page.clickClear();
  await drain();
  if (releaseSteer) releaseSteer();
  await drain();
  const cleared = page.posts.find((entry) => entry.url.endsWith("/clear"));
  const steer = page.posts.find((entry) => entry.body && entry.body.steer);
  report.delayed = {
    adopted: page.adopted.length,
    cleared: cleared.body.boards.map((board) => board.board),
    steerSeq: steer.body.write_seq,
    clearSeq: cleared.body.write_seq,
  };
}

const expected = {
  countedSizes: [2, 1],
  splitSizes: [1, 1],
};
const problems = [];
if (JSON.stringify(report.counted.sizes) !== JSON.stringify(expected.countedSizes)) problems.push("count split");
if (report.counted.bytes.some((nbytes) => nbytes > report.counted.byteBudget)) problems.push("count bytes");
if (!report.counted.questionAfter || report.counted.removed < 1) problems.push("count success");
if (JSON.stringify(report.split.sizes) !== JSON.stringify(expected.splitSizes)) problems.push("byte split");
if (report.split.bytes.some((nbytes) => nbytes > report.split.byteBudget)) problems.push("byte budget");
if (report.failure.posts !== 1 || report.failure.remaining < 1 || report.failure.questionAfter) problems.push("failure treated as success");
if (!String(report.failure.status).includes("could not be cleared")) problems.push("failure not surfaced");
if (report.delayed.adopted !== 0) problems.push("delayed steer redrew the board");
if (JSON.stringify(report.delayed.cleared) !== JSON.stringify(["ref-a"])) problems.push("delayed clear boards");
if (!(report.delayed.clearSeq > report.delayed.steerSeq)) problems.push("delayed clear was not newer");
if (problems.length) {
  console.error(JSON.stringify({ problems, report }));
  process.exit(1);
}
console.log(JSON.stringify(report));
