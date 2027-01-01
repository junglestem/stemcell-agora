// Canvas island entry. window.MoabCanvas.mount(el, payload, handlers) renders a Lang document with the
// OpenUI renderer against server-resolved facts. Lang stays the contract: no values live in it.
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { Renderer } from "@openuidev/react-lang";
import { ControlsContext, DatasetsContext, FactsContext } from "./components.jsx";
import { PrintingContext, renderers } from "./board.jsx";
import { EmptyState } from "./empty-state.jsx";
import { mergeParams } from "./controls.js";
import { buildLibrary } from "./library.jsx";
import { mergeFacts, withReceipt } from "./facts-state.js";

function isEmptyAnswer(payload) {
  return ["unavailable", "zero"].includes(payload.outcome)
    || (payload.outcome === "unsupported" && !payload.needs_selection?.length);
}

// `onRerun(params)` re-runs the view this answer is with the controls' parameters (#238) and resolves to the fresh answer, or `{error}`; it is null when the answer has no saved-view
// binding to re-run. The answer on screen is then the first one and each re-run of it: the controls hold parameters, never a query.
//
// The shell's HTMX poll uses the current controls and discards a response that an interaction superseded.
//
// Board state that language drives (#362, WS10): the conversation can change the board's state (a filter, a period, a layout edit) and hands the island the fresh board with `adopt` (the
// shell's call, `MoabCanvas.adopt`). It is the same swap a control change makes: the payload and the choices it carries replace what is shown, in place, and whatever was in flight (a re-run,
// a refresh) is superseded, since what the viewer just said is the newest word on the board.
function Canvas({ payload: first, onCheckNow, onRerun, onAdopt, onAccepted, poll, mountNode }) {
  const [printing, setPrinting] = useState(false);
  useEffect(() => {
    if (!mountNode.closest("#analytics-results")) return;
    // Commit every card and table row before the browser captures the document.
    const beforePrint = () => flushSync(() => setPrinting(true));
    const afterPrint = () => setPrinting(false);
    window.addEventListener("beforeprint", beforePrint);
    window.addEventListener("afterprint", afterPrint);
    return () => {
      window.removeEventListener("beforeprint", beforePrint);
      window.removeEventListener("afterprint", afterPrint);
    };
  }, [mountNode]);

  const [payload, setPayload] = useState(first);
  const [params, setParams] = useState(first.controls?.params || {});
  const [pending, setPending] = useState(false);
  const latest = useRef(0);
  const [stale, setStale] = useState(false);
  const pollDriver = useRef(null);
  const library = useMemo(() => payload.manifest && buildLibrary(payload.manifest, renderers), [payload.manifest]);
  const [facts, setFacts] = useState(() => withReceipt(payload.facts, Date.now()));
  const families = payload.families || {};
  const series = useMemo(() => withReceipt(payload.series, Date.now()), [payload.series]);
  const logs = useMemo(() => withReceipt(payload.logs, Date.now()), [payload.logs]);
  const datasets = useMemo(() => withReceipt(payload.datasets, Date.now()), [payload.datasets]);
  const [busy, setBusy] = useState({});
  const [failedRender, setFailedRender] = useState(null);
  const reportErrors = useCallback((errors) => {
    if (errors.length) setFailedRender(payload);
  }, [payload]);
  const shown = useRef(first);
  useEffect(() => {
    if (shown.current !== payload) {
      shown.current = payload;
      setFacts(withReceipt(payload.facts, Date.now()));  // a re-run's facts are fresh reads, not a merge into the old ones
    }
  }, [payload]);

  const change = useCallback(
    async (patch) => {
      const next = mergeParams(params, patch);
      const mine = ++latest.current;
      setPending(true);
      let fresh;
      try {
        fresh = await onRerun(next);
      } catch (e) {
        fresh = { error: "Could not re-run this view. Try again." };
      }
      if (mine !== latest.current) return;  // a later change has superseded this one
      setPending(false);
      if (!fresh || fresh.error !== undefined) {
        if (fresh?.error !== "") setStale(true);
        return;
      }
      setPayload(fresh);
      setParams(fresh.controls?.params || {});
      setStale(false);
      // The shell holds this payload for the next paint. A later poll must not be the first write.
      onAccepted?.(fresh);
    },
    [params, onRerun, onAccepted],
  );

  const refresh = (force) => {
    const editing = pending || Object.values(busy).some(Boolean);
    if (editing && !force) return null;
    const seen = latest.current;
    return {
      params,
      accept(fresh, status) {
        // False tells the shell this response was declined, so an older poll
        // cannot replace the filter the canvas already accepted.
        if (editing || seen !== latest.current || status === 403) return false;
        if (!fresh || fresh.error) { setStale(true); return false; }
        setPayload(fresh);
        setParams(fresh.controls?.params || {});
        setStale(false);
        return true;
      },
    };
  };
  useEffect(() => {
    if (!onAdopt) return undefined;
    onAdopt((fresh) => {
      latest.current += 1;
      setPayload(fresh);
      setParams(fresh.controls?.params || {});
      setPending(false);
      setStale(false);
    });
    return () => onAdopt(null);
  }, [onAdopt]);
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  useEffect(() => poll?.(pollDriver.current, (force) => refreshRef.current(force)), [poll]);
  const controls = useMemo(() => ({ params, change: onRerun ? change : null, pending, options: payload.controls?.options || {} }), [params, change, onRerun, pending, payload.controls]);

  const checkNow = useCallback(
    async (key) => {
      latest.current += 1;
      setBusy((b) => ({ ...b, [key]: true }));
      try {
        const fresh = await onCheckNow(key);
        setFacts((f) => mergeFacts(f, fresh, Date.now()));
      } finally {
        setBusy((b) => ({ ...b, [key]: false }));
      }
    },
    [onCheckNow],
  );

  const ctx = useMemo(
    () => ({ facts, families, series, logs, busy, checkNow: payload.can_check_now ? checkNow : null }),
    [facts, families, series, logs, busy, checkNow, payload.can_check_now],
  );

  const empty = stale || isEmptyAnswer(payload) || !library || !payload.lang || failedRender === payload;
  return (<>
    {poll && <span hidden ref={pollDriver} />}
    {empty ? <EmptyState icon="chart" heading="No data" /> : (
      <FactsContext.Provider value={ctx}>
        <DatasetsContext.Provider value={datasets}>
          <ControlsContext.Provider value={controls}>
            <PrintingContext.Provider value={printing}>
              <Renderer response={payload.lang} library={library} isStreaming={false} onError={reportErrors} />
            </PrintingContext.Provider>
            {payload.board_state && (payload.board_state.layout.length || payload.board_state.note) ? (
              <p className="moab-b-layout" role="status">
                {payload.board_state.layout.length ? `Layout changed from the original: ${payload.board_state.layout.join("; ")}. Say “reset the layout” to put it back.` : ""}
                {payload.board_state.note ? ` ${payload.board_state.note}` : ""}
              </p>
            ) : null}
          </ControlsContext.Provider>
        </DatasetsContext.Provider>
      </FactsContext.Provider>
    )}
  </>);
}

// One island per element, so a chat thread can hold many answers; mounting into an element replaces only its own root.
const roots = new WeakMap();
const adopters = new WeakMap();
window.MoabCanvas = {
  isEmptyAnswer,
  mount(el, payload, handlers) {
    this.unmount(el);
    const root = createRoot(el);
    roots.set(el, root);
    const onAdopt = (fn) => (fn ? adopters.set(el, fn) : adopters.delete(el));
    // key forces a fresh island per composition (views are ephemeral).
    root.render(<Canvas key={Date.now()} payload={payload} mountNode={el} onCheckNow={handlers.checkNow} onRerun={handlers.rerun || null} poll={handlers.poll} onAdopt={onAdopt} onAccepted={handlers.accepted || null} />);
  },
  // The conversation changed this board's state (#362, WS10): draw the fresh board in the island that is already there. False when the island is gone (the board was erased).
  adopt(el, payload) {
    const adopt = adopters.get(el);
    if (adopt) adopt(payload);
    return Boolean(adopt);
  },
  unmount(el) {
    const root = roots.get(el);
    if (root) root.unmount();
    roots.delete(el);
    adopters.delete(el);
  },
};
