// Live refresh (#344): the timer behind an open visual. Pure scheduling, no React and no DOM beyond the two injectable hooks, so it runs under node:test.
//
// Every `intervalMs` it calls `tick`. While the tab is hidden a due tick is not run but remembered, and runs the moment the tab is visible again (a tab left in the background
// for an hour refreshes once on return, never in a burst). A tick that is still running is never overlapped. `tick` may resolve to "stop" to end the timer for good (the view
// has nothing to refresh: not signed in, say). `start` returns the function that stops everything.

export const REFRESH_MS = 5 * 60 * 1000;  // the collector's cadence: facts are restaged about this often, so polling faster only re-reads the same rows

export function startRefresh({
  tick,
  intervalMs = REFRESH_MS,
  hidden = () => typeof document !== "undefined" && document.visibilityState === "hidden",
  onVisible = (fn) => { document.addEventListener("visibilitychange", fn); return () => document.removeEventListener("visibilitychange", fn); },
  setTimer = (fn, ms) => setInterval(fn, ms),
  clearTimer = (id) => clearInterval(id),
}) {
  let due = false, running = false, stopped = false;

  async function run() {
    if (stopped || running) return;
    if (hidden()) { due = true; return; }
    due = false;
    running = true;
    let outcome;
    try { outcome = await tick(); } catch (e) { outcome = undefined; }  // a failed tick is the tick's to report; the timer carries on
    running = false;
    if (outcome === "stop") stop();
  }

  const timer = setTimer(run, intervalMs);
  const unsubscribe = onVisible(() => { if (due && !hidden()) run(); });

  function stop() {
    stopped = true;
    clearTimer(timer);
    if (typeof unsubscribe === "function") unsubscribe();
  }
  return stop;
}
