# System Heartbeat

One clock keeper in [heartbeat.py](../apps/commondata/collector/heartbeat.py)
defines the deployment-wide beat on UTC epoch boundaries. The default is
300 seconds. On Configure → Integrations (#579), the tenant owner can set
System Beat to a whole number from 1 to 3600 seconds, set Max Threads, and
change Run Order by dragging enabled integration cards. Timestamps are
stored in UTC and displayed in the viewer's local time.

## Cadence and Ditto

An integration in auto mode follows the live system heartbeat. The owner
can pin a manual cadence in the integration details, from 1 through 86,400
whole seconds (24 hours). A pin keeps its own phase and can fire between
beats, including on its first poll. A late poll advances the next deadline
from the scheduled phase. The Beat badge shows the effective cadence and
its source. The old Ditto-driven cadence steps and one-hour tuning rail
are retired (#490).

Ditto is always on from the first capture (#491). Each capture reads the
source again and compares eligible observations with the prior value.
Unchanged values write Ditto markers whose payload is resolved from prior
stored data at read time. Changed values are stored in full. Ditto outcomes
leave the poll cadence unchanged.

A cadence edit rebases the integration's ordinary pending deadline. A beat
edit rebases ordinary deadlines across integrations using the saved cadence
and schedule anchors. An earlier partial retry can keep its deadline, and
an active failure backoff keeps its own deadline.

## First ask and subsequent waits

Huey enqueues a dispatch wake each minute. The dispatcher reads fresh
integration state and asks the keeper immediately. The keeper returns
eligibility, a mark and the wait until the next ask. On a cache miss, a yes
can proceed immediately and a no caps the first wait at five seconds. If
the first plan has no target and the answer cache started empty, dispatch
tries discovery again at five seconds from the start of the wake, waiting
only for any time still left.

The dispatcher uses the returned wait for a target within the current wake
and asks again with fresh state. It stores the wait alongside the integration
revision, beat, deadline, partial-retry state and last spent mark. A changed
signature replaces the cached answer, and disabled integrations are removed
from the cache. The keeper owns the schedule math.

An ordinary beat mark has a five-second window on either side, subject to
the stored due time as a lower bound. An integration without a stored due
time can take an open beat. Each integration can spend a mark once. An
ordinary beat deadline that misses its window moves forward to an eligible
beat. Manual pins and partial retries use their own deadlines.

## Final check and invocation

The [scheduler](../apps/commondata/collector/schedule.py) resolves
credentials and binds the poller before the final claim. The claim reloads
the integration and live beat under lock and rechecks eligibility for the
same mark. The keeper check uses the current claim time for an ordinary
launch and the recorded admission time when the cohort is held for
capacity. This lets a queued read keep its mark after the initial window,
subject to the current integration state.

The claim records the run and spent mark provisionally. If the last keeper
check succeeds, it updates the run's start time and clears any active
manual backoff before committing. The scheduler then invokes the bound
poller with the accepted mark. The run records the claim-time start and
the poll's return separately. A failed final check rolls back the
provisional run and mark.

## Read slots

The scheduler reserves due integrations on the same mark and launches
them in saved Run Order up to Max Threads (#570). Each completed read
frees a slot for the next due integration. Reads can extend past the beat
while the remaining integrations wait for capacity. The cap applies
across overlapping dispatch wakes.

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
