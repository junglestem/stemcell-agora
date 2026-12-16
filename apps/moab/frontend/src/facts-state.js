// Client-side fact state. Each fact remembers WHEN THE BROWSER RECEIVED IT (`_receivedAt`), so its displayed age is
// server age + time since receipt, per fact. There is no shared clock: a check-now response touches only the facts it
// returns, and an untouched fact keeps aging (and keeps its stale badge) whatever else is refreshed.

export function withReceipt(facts, now) {
  return Object.fromEntries(Object.entries(facts || {}).map(([key, fact]) => [key, { ...fact, _receivedAt: now }]));
}

// Merge a (possibly partial, possibly empty) check-now response. Only returned facts get a new receipt time.
export function mergeFacts(previous, fresh, now) {
  if (!fresh || Object.keys(fresh).length === 0) return previous; // error / empty response: nothing changes
  return { ...previous, ...withReceipt(fresh, now) };
}

// Age (seconds) of a server-reported age as of `now`, measured from this fact's own receipt.
export function displayAge(serverAgeSeconds, receivedAt, now) {
  if (serverAgeSeconds == null) return null;
  return serverAgeSeconds + Math.max(0, now - receivedAt) / 1000;
}
