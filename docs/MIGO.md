# Reported fields and MiGo support

vSMART and MiGo accounts use the same Netatmo cloud, the same setup flow and the same
`ThermostatClient`. This document describes which entities the integration derives from
the fields the API reports, and what is specific to MiGo.

## Ecosystem profile

The integration passes `profile_for_client_id(client_id)` to the library. A client ID that
contains `sdbg` (the MiGo user prefix) selects the MiGo profile, which changes the
`app_identifier` of the `homesdata` request. Everything else, including every command, is
the same for both.

## Requests

These entities need no request of their own. They use the responses that every refresh
(about five minutes) already reads: `homesdata`, `getthermostatsdata` and, once per home,
`homestatus`.

The library also offers `getreadonlydevicestate`, the detailed `homesdata` and
`getconfigs`. The integration does not call them, because no entity uses them yet. On the
installations tested so far, `getreadonlydevicestate` returned no field that the other
responses lack.

## When an entity exists and when it is available

Each entity is created only once its own field has been reported with a valid value. `0`,
`false` and an empty error list are valid values.

| Situation | Result |
| --- | --- |
| The field has never been reported | No entity. The field is checked at every refresh, so the entity appears later without a reload. |
| `homestatus` could not be read at this refresh | The entity is unavailable and recovers with the next successful read. |
| The field is missing or invalid in a successful response, after it was reported | The state is unknown. |

After a restart of Home Assistant the entities stay registered, and are unavailable until
their field is reported again.

## Diagnosing intermittent gaps

A rejected snapshot logs a fixed validation reason when known. A partial snapshot
reports missing gateway or thermostat records by role. Newer clients can also report
conflicting duplicates or malformed room data. Within a coordinator session, valid fields establish support per home and device.
If a record is present but a previously supported field is absent or invalid,
the log reports `missing_boiler_error`, `missing_ebus_error`, `missing_battery_state`
or `missing_thermostat_reachability`. A valid room flag still provides connectivity.
A missing record produces only its role warning. Each category is logged once
per home until it clears or the snapshot becomes unavailable. These messages contain no payloads or account identifiers.

Check actual entity state transitions as well as history graphs. An unavailable
fault sensor does not mean a fault was detected. No previous fault state is reused.

## Entities

| Entity | Source | Notes |
| --- | --- | --- |
| Water pressure | module `water_pressure` | bar |
| WiFi / RF signal | module `wifi_strength` / `rf_strength` | Raw value without a unit, because the unit is not verified. Disabled by default. |
| Gateway / thermostat firmware | module `firmware_revision`, else `getthermostatsdata` | Disabled by default |
| Battery state | module `battery_state` | The battery percentage sensor is unchanged. |
| Heating power request | room `heating_power_request` | 0–100 %. Not seen yet on the installations tested. |
| Room humidity | room `humidity` | Not seen yet on the installations tested. |
| Room temperature | Same value as the climate entity | `homestatus`, else `getthermostatsdata` |
| Boiler status | Same value as the climate entity | `homestatus`, else `getthermostatsdata` |
| Boiler error, maintenance, low water pressure, internal error | module `boiler_error` | The raw codes are in the `errors` attribute. |
| eBus error | module `ebus_error` | |
| Gateway reachable | module `reachable` | `homestatus`, else `homesdata`. The tested MiGo account reports it only in `homesdata`. |
| Thermostat reachable | module `reachable`, else the room's | With a client reporting conflicts, disputed flags yield unknown and log `conflicting_thermostat_reachability` |

Room values of a room that `homestatus` reports as unreachable are not used. A module or
room for which `homestatus` returns conflicting records counts as not readable.

### MiGo only

These are derived from the home mode and the schedules in `homesdata`, and have only been
checked on MiGo. They are not created for vSMART accounts.

| Entity | Source | Notes |
| --- | --- | --- |
| Boiler mode | home `therm_mode` and the room modes of `homestatus` | `normal`, `dhw_only`, `frost_guard`; home frost guard takes priority, then any thermostat room in `hg`. Normal requires a mode for every thermostat room, otherwise unknown |
| Away | home `therm_mode` | |
| Scheduled hot water | active event schedule and home `therm_mode` | Whether the current slot enables hot water; off during Away; unknown if the slot is on and the home mode is missing |

## Not implemented

Everything here is read-only. Heating and hot water settings, quick actions and schedule
changes are not part of it.
