# System Heartbeat

The deployment has one UTC beat. It defaults to 300 seconds and the tenant owner
can set it from 1 to 3600 seconds in the integration configuration sidecar.

## Cadence

Auto uses a whole multiple of the beat. The lower rail is one beat and the upper
rail is the number of whole beats that fit in 3600 seconds. A 300-second beat
allows 12× and a 200-second beat allows 18×. Changing the beat resyncs pending
polls to the new grid and preserves the saved multiple and Ditto count.

Each complete capture is a ditto when all of its observations are classified as
dittos by the Ditto engine and no record is retired. The collector counts
consecutive ditto captures per integration.

| Observation | Cadence adjustment |
| --- | --- |
| A change with zero preceding dittos | Decrease the multiple by one |
| One or two consecutive dittos | Hold the multiple |
| Three or more consecutive dittos | Increase the multiple by one on each ditto |

A change ends the run of dittos. Event-shaped records append by design and
contribute zero dittos. Failures still feed integration health and server waits
still gate polling independently of the Ditto count.

A manual pin uses the owner's seconds up to one day. It can fire off grid,
including its first poll, and can exceed the automatic ceiling. The existing
Beat badge shows the effective seconds and highlights manual pins.

## Keeper and dispatch

The keeper decides whether each integration can fire and returns the number of
seconds until its next ask. The dispatcher caches that wait and asks again
from the current integration state to resync. A cache miss can use the initial
five-second wait. An ordinary grid
mark has a five-second window on either side and a yes is spent once per mark.
Dispatch checks the current integration and keeper answer again when it opens
each poll. A throttle or reset sets a server floor; the call guard checks that
floor without early tolerance.

The single collector process sizes the Huey thread pool from the number of
enabled integrations at startup, with a hard cap of 16. Dispatch coordinates
polls that share a mark so a slow network read does not shift the other starts.
