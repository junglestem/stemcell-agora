# Home Assistant

Home Assistant data visible to the collector credential. The collector reads configuration, current entity states, history, logbook activity, registered services and event types, loaded components, calendars and calendar events, API status, and discovery information. History and logbook cover the previous 24 hours. Calendar events cover the next 24 hours.

This pack's Mecro home is operations. No wider operations term already defines an entity state or the instance configuration, so those terms are defined on these pages. The device registry is not staged. A physical device can expose several entities, and device-related readings are the state rows.

Secret-like attribute keys are redacted at staging. The value is replaced with a presence marker. The read catalog does not project attribute keys other than `friendly_name` and `unit_of_measurement`.

Preferred label: Home Assistant
Synonyms: home automation, smart home

## Outside the read catalog

The configuration payload also carries components, coordinates, elevation, and the other unit-system members. A state object also carries `last_updated` and the rest of `attributes`. Those stay on the payload and are not projected.

The pinned example for `GET /api/config` includes `location_name`, `time_zone`, `unit_system.length`, and `version`. It does not show a top-level `state` field. The read catalog projects `state` from the configuration object.

## How a term is certified

Bottom-up, each page is drafted from the staged payload, the vendor documentation pinned under `raw/`, and the read catalog. Top-down, a field cites Schema.org where a term exists. These pages are drafts. Nothing here certifies an ontology version.
