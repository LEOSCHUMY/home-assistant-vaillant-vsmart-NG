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

A refresh needs no extra request for these entities. They use the responses that every
refresh (about five minutes) already reads: `homesdata`, `getthermostatsdata` and, once per
home, `homestatus`. Only a changed setting is read back separately, see [Settings](#settings).

The library also offers `getreadonlydevicestate`, the detailed `homesdata` and
`getconfigs`. The integration does not call them, because no entity uses them yet. On the
installations tested so far, `getreadonlydevicestate` returned no field that the other
responses lack.

### Optional recovery with API 0.7.3

With the single-read API installed, a rejected or incomplete snapshot can trigger one
additional read per home after a shared five-second wait. Recovery has a two-second
timeout and must fit within nine seconds from refresh start. Measurement rate limiting
suppresses the extra read. The regular polling interval stays unchanged.

Each reason is tried once until no recoverable reason remains. After two distinct
reasons, only fresh structural gaps, rejected snapshots or thermostat reachability
conflicts qualify. A retry never mixes two snapshots. A better response may retain
minor diagnostics. Expired manual deadlines may disappear on return to schedule.

Look for `disputed_rf_strength` or `disputed_wifi_strength` in partial warnings and
match them to `homestatus recovery` outcomes. Only known field names are logged.
`battery_percent` conflicts are diagnostic only. The released 0.7.2 API keeps normal
polling without recovery.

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
reports missing gateway or thermostat records by role. Library 0.7.2 also reports
conflicting duplicates or malformed room data. Within a coordinator session, valid fields establish support per home and device.
If a record is present but a previously supported field is absent or invalid,
the log reports `missing_boiler_error`, `missing_ebus_error`, `missing_battery_state`
or `missing_thermostat_reachability`. A valid room flag still provides connectivity
when the thermostat flag is absent. Conflicting copies produce
`conflicting_thermostat_reachability` and an unknown state until a consistent reading returns.
A missing record produces only its role warning. Each category is logged once
per home until it clears or the snapshot becomes unavailable. These messages contain no payloads or account identifiers.

For field testing, export the History CSV for the fault indicators, pressure,
Wi-Fi and RF signals, battery state and both connectivity sensors. Compare recorded
state transitions with the warning timestamps, allowing for UTC in CSV exports.
A missing source can produce `unavailable`. A missing value in a present record
can produce `unknown`. An unavailable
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
| Thermostat reachable | module `reachable`, else the room's | Disputed flags yield unknown and log `conflicting_thermostat_reachability` |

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

## Settings

| Entity | Source | Command | Device |
| --- | --- | --- | --- |
| Heating anticipation (switch) | home `anticipation` | `api/sethomedata`, with the home ID and `anticipation` only | The home's gateway |
| Temperature offset (number, °C) | room `measure_offset_NAVaillant_temperature` | `api/setroommeasureoffset`, with the home and room IDs | The room's thermostat |

Both values come from the regular `homesdata` response. There is one switch for each home
and one number for each room, also when a home has several gateways or a room several
thermostats. The rules above apply: `false` and `0` are valid, an entity is created once
its field has been reported, and a field that goes missing later makes the state unknown.
If `homesdata` no longer lists the home or room, the entity is unavailable.

For temperature offsets, each room waits two seconds after the last edit. For example,
if you enter 0.1, 0.2 and 0.3 °C in quick succession, only 0.3 °C is sent. A new edit
does not cancel a command already in progress. Heating anticipation has no such delay.

After the delay, or immediately for heating anticipation:

1. The command is sent once. An application error on HTTP 200 counts as a failure.
2. `homesdata` is read at once, and up to three more times after 3, 7 and 10 seconds,
   until it reports the new value. The command is not sent again.
3. The entity shows only values that `homesdata` reported. If the new one is still missing
   after the last read, the action ends with an error that says so. The next regular
   refresh shows the actual value.

Changes run one at a time. These reads update only the two settings, so a room temperature
corrected by a new offset follows with a regular refresh.

The number accepts −5 to 5 °C in steps of 0.1 °C, the range of the official vSMART and MiGo
apps, and is shown as an input box. The offset is a temperature difference, so it is always
in °C, also when Home Assistant uses °F.

## Not implemented

Other heating and hot water settings, quick actions and schedule changes.
