// Drives the Analytics context writer in shell.js with delayed saves.
// Two selections that are in flight together complete newest-first, which is the
// order a database lock can commit them. The sources applied here are what a fresh board would reopen.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const shellPath = join(dirname(fileURLToPath(import.meta.url)), "../static/shell/shell.js");
const shell = readFileSync(shellPath, "utf8");

function element() {
  const listeners = new Map();
  return {
    dataset: {},
    textContent: "",
    value: "",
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

async function drain() {
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
}

// One fresh page. `choose` is the selection on screen (an empty list is ABOS).
function loadPage() {
  const pending = [];
  const applied = [];
  let keys = [];
  const elements = new Map();
  for (const id of ["ask", "question", "thread", "status", "clear-board", "selected-context", "context-tiles", "query-history"]) {
    elements.set(id, element());
  }
  elements.get("ask").dataset = { context: "/monitor/analytics/context", historyBaseline: "abos", historyLimit: "20" };
  elements.get("selected-context").textContent = '["abos"]';
  elements.get("query-history").textContent = "{}";

  const sandbox = {
    Event,
    console,
    setImmediate,
    queueMicrotask,
  };
  vm.createContext(sandbox);
  sandbox.window = sandbox;
  sandbox.document = {
    getElementById: (id) => elements.get(id) || null,
    querySelector: (selector) => (selector === 'meta[name="csrf-token"]' ? { content: "token" } : null),
    querySelectorAll: () => [],
  };
  sandbox.fetch = (_url, options) => {
    const body = JSON.parse(options.body);
    let resolve;
    const promise = new Promise((done) => { resolve = done; });
    pending.push({ body, resolve });
    return promise;
  };
  sandbox.MoabSelection = { keys: () => keys };
  vm.runInContext(shell, sandbox, { filename: shellPath });

  return {
    pending,
    applied,
    choose(next) {
      keys = next;
      elements.get("context-tiles").dispatchEvent(new Event("contextchange"));
    },
    succeed(index) {
      const entry = pending[index];
      applied.push(entry.body.sources);
      entry.resolve({ ok: true, status: 200, json: async () => ({ sources: entry.body.sources }) });
    },
    fail(index) {
      pending[index].resolve({ ok: false, status: 500, json: async () => ({}) });
    },
  };
}

// Complete a newer in-flight save first when the writer allowed two at once.
// Otherwise the earlier save has to finish before the next one is sent.
async function settle(page) {
  if (page.pending.length >= 2) {
    page.succeed(1);
    page.succeed(0);
    await drain();
    return;
  }
  page.succeed(0);
  await drain();
  if (page.pending.length < 2) throw new Error("the later selection was never saved");
  page.succeed(1);
  await drain();
}

const ordering = loadPage();
ordering.choose(["homeassistant"]);
ordering.choose([]);
await settle(ordering);

const failedOlder = loadPage();
failedOlder.choose(["homeassistant"]);
failedOlder.choose(["github"]);
if (failedOlder.pending.length >= 2) {
  failedOlder.fail(0);
  failedOlder.succeed(1);
  await drain();
} else {
  failedOlder.fail(0);
  await drain();
  if (failedOlder.pending.length < 2) throw new Error("the later selection was never saved after the earlier save failed");
  failedOlder.succeed(1);
  await drain();
}
const beforeAbos = failedOlder.pending.length;
failedOlder.choose([]);
await drain();
if (failedOlder.pending.length > beforeAbos) {
  failedOlder.succeed(failedOlder.pending.length - 1);
  await drain();
}

const result = { ordering: ordering.applied, failedOlder: failedOlder.applied };
const expected = {
  ordering: [["homeassistant"], ["abos"]],
  failedOlder: [["github"], ["abos"]],
};
if (JSON.stringify(result) !== JSON.stringify(expected)) {
  console.error(JSON.stringify({ got: result, expected }));
  process.exit(1);
}
console.log(JSON.stringify(result));
