// Canvas island entry. window.MoabCanvas.mount(el, payload, handlers) renders a Lang document with the
// OpenUI renderer against server-resolved facts. Lang stays the contract: no values live in it.
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Renderer } from "@openuidev/react-lang";
import { ControlsContext, DatasetsContext, FactsContext } from "./components.jsx";
import { renderers } from "./board.jsx";
import { mergeParams } from "./controls.js";
import { buildLibrary } from "./library.jsx";
import { mergeFacts, withReceipt } from "./facts-state.js";
import { REFRESH_MS, startRefresh } from "./refresh.js";

// `onRerun(params)` re-runs the view this answer is with the controls' parameters (#238) and resolves to the fresh answer, or `{error}`; it is null when the answer has no saved-view
// binding to re-run. The answer on screen is then the first one and each re-run of it: the controls hold parameters, never a query.
//
// Live refresh (#344): an answer that can be re-run also re-runs itself, with the parameters its controls hold now, every `refreshMs` while the tab is visible. It is the same
// `onRerun` a control uses (so: the server's own binding, current staged facts, no model call, nothing written); the narrative is the Lang and does not change, the numbers do.
// A refresh never lands over something the viewer did meanwhile (a control change supersedes it) and one that fails keeps the last good render with a quiet note saying so.
//
// Board state that language drives (#362, WS10): the conversation can change the board's state (a filter, a period, a layout edit) and hands the island the fresh board with `adopt` (the
// shell's call, `MoabCanvas.adopt`). It is the same swap a control change makes: the payload and the choices it carries replace what is shown, in place, and whatever was in flight (a re-run,
// a refresh) is superseded, since what the viewer just said is the newest word on the board.
function Canvas({ payload: first, onCheckNow, onRerun, refreshMs = REFRESH_MS, onAdopt }) {
  const [payload, setPayload] = useState(first);
  const [params, setParams] = useState(first.controls?.params || {});
  const [rerun, setRerun] = useState({ pending: false, error: "" });
  const latest = useRef(0);
  const [fetchedAt, setFetchedAt] = useState(() => Date.now());
  const [stale, setStale] = useState(false);
  const refreshing = useRef(false);
  const library = useMemo(() => buildLibrary(payload.manifest, renderers), [payload.manifest]);
  const [facts, setFacts] = useState(() => withReceipt(payload.facts, Date.now()));
  const families = payload.families || {};
  const series = useMemo(() => withReceipt(payload.series, Date.now()), [payload.series]);
  const logs = useMemo(() => withReceipt(payload.logs, Date.now()), [payload.logs]);
  const datasets = useMemo(() => withReceipt(payload.datasets, Date.now()), [payload.datasets]);
  const [busy, setBusy] = useState({});
  const [errors, setErrors] = useState([]);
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
      setRerun({ pending: true, error: "" });
      let fresh;
      try {
        fresh = await onRerun(next);
      } catch (e) {
        fresh = { error: "Could not re-run this view. Try again." };
      }
      if (mine !== latest.current) return;  // a later change has superseded this one
      if (!fresh || fresh.error) {
        setRerun({ pending: false, error: (fresh && fresh.error) || "Could not re-run this view." });
        return;
      }
      setPayload(fresh);
      setParams(fresh.controls?.params || {});
      setRerun({ pending: false, error: "" });
      setFetchedAt(Date.now());
      setStale(false);
    },
    [params, onRerun],
  );

  const refresh = async () => {
    if (rerun.pending || refreshing.current) return undefined;  // a control change is already fetching a fresher answer
    const seen = latest.current;
    refreshing.current = true;
    let fresh;
    try {
      fresh = await onRerun(params, { refresh: true });
    } catch (e) {
      fresh = { error: "Could not refresh this view." };
    } finally {
      refreshing.current = false;
    }
    if (seen !== latest.current) return undefined;  // the viewer changed a control while this was in flight: theirs is the answer on screen
    if (fresh && fresh.error === "") return undefined;  // superseded (the board was wiped): nothing to say
    if (fresh && fresh.status === 403) return "stop";  // signed out: there is no saved view to refresh, and that is not a failure
    if (!fresh || fresh.error) { setStale(true); return undefined; }  // keep the last good render, and say so
    setPayload(fresh);
    setParams(fresh.controls?.params || {});
    setFetchedAt(Date.now());
    setStale(false);
    return undefined;
  };
  useEffect(() => {
    if (!onAdopt) return undefined;
    onAdopt((fresh) => {
      latest.current += 1;
      setPayload(fresh);
      setParams(fresh.controls?.params || {});
      setRerun({ pending: false, error: "" });
      setFetchedAt(Date.now());
      setStale(false);
    });
    return () => onAdopt(null);
  }, [onAdopt]);
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  const live = Boolean(onRerun) && refreshMs > 0;
  useEffect(() => (live ? startRefresh({ tick: () => refreshRef.current(), intervalMs: refreshMs }) : undefined), [live, refreshMs]);
  const controls = useMemo(() => ({ params, change: onRerun ? change : null, pending: rerun.pending, error: rerun.error, options: payload.controls?.options || {} }), [params, change, onRerun, rerun, payload.controls]);

  const checkNow = useCallback(
    async (key) => {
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

  return (
    <FactsContext.Provider value={ctx}>
      <DatasetsContext.Provider value={datasets}>
        <ControlsContext.Provider value={controls}>
          <Renderer response={payload.lang} library={library} isStreaming={false} onError={setErrors} />
          {payload.board_state && (payload.board_state.layout.length || payload.board_state.note) ? (
            <p className="moab-b-layout" role="status">
              {payload.board_state.layout.length ? `Layout changed from the original: ${payload.board_state.layout.join("; ")}. Say “reset the layout” to put it back.` : ""}
              {payload.board_state.note ? ` ${payload.board_state.note}` : ""}
            </p>
          ) : null}
          {stale ? <p className="moab-stale" role="status">Could not refresh just now. Showing the last good data, from {new Date(fetchedAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}.</p> : null}
          {errors.length ? <pre className="moab-errors">{errors.map((e) => e.message || JSON.stringify(e)).join("\n")}</pre> : null}
        </ControlsContext.Provider>
      </DatasetsContext.Provider>
    </FactsContext.Provider>
  );
}

// One island per element, so a chat thread can hold many answers; mounting into an element replaces only its own root.
const roots = new WeakMap();
const adopters = new WeakMap();
window.MoabCanvas = {
  mount(el, payload, handlers) {
    this.unmount(el);
    const root = createRoot(el);
    roots.set(el, root);
    const onAdopt = (fn) => (fn ? adopters.set(el, fn) : adopters.delete(el));
    // key forces a fresh island per composition (views are ephemeral).
    root.render(<Canvas key={Date.now()} payload={payload} onCheckNow={handlers.checkNow} onRerun={handlers.rerun || null} refreshMs={handlers.refreshMs} onAdopt={onAdopt} />);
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
