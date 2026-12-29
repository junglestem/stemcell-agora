# System Heartbeat

One clock keeper, implemented in [heartbeat.py](../apps/commondata/collector/heartbeat.py),
defines the deployment-wide beat on UTC epoch boundaries. The default is 300
seconds. The tenant owner can set System Beat to a whole number from 1 to 3600
seconds on Configure → Integrations. The same page exposes Max Threads and the
run order of enabled integrations. Timestamps are stored in UTC and displayed
in the viewer's local time.

## Integration cadence

An integration follows the live beat unless the owner pins a cadence in its
integration details. A manual pin accepts whole seconds from 1 through 86,400
(24 hours). It keeps its own phase and can fire between beats, including on
its first poll. A late poll advances the next deadline from the scheduled
phase. The Beat badge shows the effective seconds and identifies the cadence
as auto or manual. Auto means one live system beat. Ditto observations have
no effect on cadence.

A cadence edit rebases the integration's ordinary pending deadline. A beat
edit rebases ordinary deadlines across integrations using the saved cadence
and schedule anchors. An earlier partial retry can keep its deadline, and
an active failure backoff keeps its own deadline.

## Keeper and dispatch

Huey enqueues a dispatch wake each minute. The asker reads fresh integration
state and gets a yes or no, a mark, and the number of seconds until the next
ask. On a cache miss with a no, the first wait is at most five seconds.
An integration already eligible to fire can proceed immediately. The asker
caches the returned wait with the integration revision, beat, deadline,
partial-retry state and last spent mark. A changed signature replaces the
cached answer, and disabled integrations are removed from the cache. The
next ask resyncs from fresh state. The asker keeps no independent schedule.

An ordinary beat mark has a five-second window on either side, subject to
the stored due time as a lower bound. An integration without a stored due
time can take an open beat. Each integration can spend a mark once. An
ordinary beat deadline that misses its window moves forward to an eligible
beat. Manual pins and partial retries use their own deadlines.

The [scheduler](../apps/commondata/collector/schedule.py) prepares credentials
and binds the poller before the final claim. The claim reloads the integration
under lock and checks the keeper again. It commits the spent mark and run
bookkeeping before invoking the poller, including a start-time update after
the final keeper check. If that check fails, the transaction rolls back the
provisional run and mark. The poller receives the accepted mark, while the
run records its actual start and finish separately.

## Read slots

For integrations due on the same mark, the scheduler reserves the group and
launches reads in saved run order up to Max Threads. A freed read slot lets
the next due integration launch. The slot cap applies across overlapping
dispatch wakes. A row held for capacity can keep its accepted mark past the
initial window, subject to revalidation against its admission time and
current integration state.

The collector runs one threaded Huey consumer. At startup it sizes the Huey
worker pool to the smaller of the enabled integration count and Max Threads,
with a minimum of two workers so planning can continue during a read. The
scheduler reads the live Max Threads setting for the separate read-slot cap.
The default cap is 16.

## Server waits

A paced continuation waits until the first beat at or after its server
resume deadline, measured from attempt completion. A stored due time is a
floor, so the five-second early tolerance cannot shorten the wait.

With failure backoff enabled, the wait starts at one cadence and doubles
on consecutive failures up to one day. A positive Retry-After can extend
that wait. The resulting backoff deadline stays at its computed instant and
can fall between beats. With failure backoff disabled, a failed attempt
keeps its ordinary cadence.
