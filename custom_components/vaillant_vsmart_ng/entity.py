"""Vaillant vSMART entity classes."""
import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta, datetime
import logging
from inspect import iscoroutinefunction
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from vaillant_netatmo_api_ng import (
    ApiException,
    Home,
    HomeStatus,
    Room,
    Device,
    Module,
    NonOkResponseException,
    NonRetryableException,
    Program,
    ThermostatClient,
    RequestBackoffException,
    RequestUnauthorizedException,
    MeasurementScale,
    MeasurementItem,
    MeasurementType,
)

from vaillant_netatmo_api_ng.homestatus import InvalidHomeStatusResponse

from .const import DOMAIN, SUPPORTED_ENERGY_MEASUREMENT_TYPES, SUPPORTED_DURATION_MEASUREMENT_TYPES
from .devices import gateway_device_info, module_device_info
from .room_temperature import resolve_room_temperatures
from .room_setpoint import (
    RoomSetpoint,
    resolve_room_setpoints,
    select_climate_setpoint,
)
from .boiler_status import resolve_boiler_statuses
from .command_errors import describe_error
from .heating_settings import HeatingSettings, resolve_heating_settings
from .home_targeting import target_home, target_room
from .reported_fields import resolve_module_records, resolve_room_records

UPDATE_INTERVAL = timedelta(minutes=5)

# Seconds before each homesdata read that checks a changed setting. The cloud can take
# a few seconds to report a new value; the command itself is sent only once.
READ_BACK_DELAYS = (0, 3, 7, 10)

UNKNOWN_PLACEMENT_ERROR = (
    "Cannot tell which Vaillant home and room to send this command to: "
    "the account's homes data must list the thermostat in exactly one room"
)

_LOGGER: logging.Logger = logging.getLogger(__package__)


# Only predefined messages may enter the log. Never format the response or an ID.
_SAFE_REASONS = {
    "Home status request was not successful", "Missing home status body",
    "Missing home status home object", "Home status does not match requested home",
    "Missing home status rooms list", "Invalid room record", "Room record has no valid ID",
    "Invalid room reachability", "Conflicting duplicate room records",
    "Invalid temperature type", "Non-finite temperature",
}
_SAFE_DIAGNOSTICS = {
    "invalid_room_reading", "missing_room_list", "missing_module_list",
    "invalid_room_record", "invalid_module_record",
    "conflicting_room_records", "conflicting_module_records",
}


def _snapshot_problems(
    home, devices, snapshot: HomeStatus, supported: set[tuple[str, str]]
) -> set[str]:
    """Compare only modules assigned to this home, without logging their IDs."""
    problems = _SAFE_DIAGNOSTICS.intersection(getattr(snapshot, "diagnostics", ()))
    # Remember capabilities only, never previous sensor values.
    def check(subject_id: str, field: str, valid: bool) -> None:
        key = (subject_id, field)
        if valid:
            supported.add(key)
        elif key in supported:
            problems.add(f"missing_{field}")

    conflicts = getattr(snapshot, "reachability_conflicts", ())
    placed = {mid for room in home.rooms for mid in room.module_ids}
    room_records = resolve_room_records([home], {home.id: snapshot})
    for device in devices:
        for module in device.modules:
            if getattr(module, "type", None) != "NAThermVaillant" or module.id not in placed:
                continue
            if device.id not in snapshot.module_records:
                problems.add("missing_gateway_record")
            else:
                gateway = snapshot.module_records[device.id]
                check(device.id, "boiler_error", isinstance(gateway.get("boiler_error"), list))
                check(device.id, "ebus_error", isinstance(gateway.get("ebus_error"), bool))
            if module.id in conflicts:
                problems.add("conflicting_thermostat_reachability")
                if module.id not in snapshot.module_records:
                    continue
            if module.id not in snapshot.module_records:
                problems.add("missing_thermostat_record")
                continue
            thermostat = snapshot.module_records[module.id]
            battery = thermostat.get("battery_state")
            check(module.id, "battery_state", type(battery) is int or
                  (isinstance(battery, str) and bool(battery)))
            if module.id in conflicts:
                continue
            # Mirror the binary sensor's room fallback.
            check(
                module.id, "thermostat_reachability",
                isinstance(thermostat.get("reachable"), bool)
                or isinstance(room_records.get(module.id, {}).get("reachable"), bool),
            )
    return problems


_RECOVERY_DELAY = 5.0
_REFRESH_BUDGET = 9.0
_RECOVERABLE = {
    "missing_gateway_record", "missing_thermostat_record", "missing_module_list",
    "missing_room_list",
    "conflicting_thermostat_reachability",
}


_READINGS = {
    "wifi_strength", "rf_strength", "water_pressure", "boiler_error", "ebus_error",
    "battery_state", "reachable", "boiler_status", "therm_measured_temperature",
    "therm_setpoint_temperature", "therm_setpoint_mode", "therm_setpoint_end_time",
    "humidity", "heating_power_request",
}


def _disputed_readings(snapshot):
    return {item for item in getattr(snapshot, "disputed_fields", ()) if item[2] in _READINGS}


def _diagnose(home, devices, snapshot, supported):
    """Return log-safe categories and eligible retry reasons separately."""
    issues = _snapshot_problems(home, devices, snapshot, supported)
    reasons = issues & _RECOVERABLE
    for _, _, field in getattr(snapshot, "disputed_fields", ()):
        if field in _READINGS or field == "battery_percent":
            issues.add(f"disputed_{field}")
            if field in _READINGS:
                reasons.add(f"disputed_{field}")
    return issues, reasons


def _expired(first, second, key):
    """Only allow loss of a past deadline on an explicit return to schedule."""
    before, after = first.rooms.get(key), second.rooms.get(key)
    return (before is not None and after is not None
            and before.setpoint_mode == "manual" and after.setpoint_mode == "home"
            and after.setpoint_end_time is None and before.setpoint_end_time is not None
            and 0 < before.setpoint_end_time <= time.time())


def _improved(first, second, reasons, remaining):
    """Require a resolved gap or a restored reading, not just a missing diagnostic."""
    if reasons <= remaining:
        return False
    if first is None or reasons & _RECOVERABLE:
        return True
    for kind, key, name in _disputed_readings(first) - _disputed_readings(second):
        records = second.room_records if kind == "room" else second.module_records
        if records.get(key, {}).get(name) is not None:
            return True
    return False


def _preserves_readings(first: HomeStatus, second: HomeStatus) -> bool:
    """Never trade existing readings for a lower diagnostic count."""
    if not first.boiler_statuses.keys() <= second.boiler_statuses.keys():
        return False
    for old, new in ((first.module_records, second.module_records),
                     (first.room_records, second.room_records)):
        for key, fields in old.items():
            if key not in new:
                return False
            expired = old is first.room_records and _expired(first, second, key)
            if any(value is not None and new[key].get(name) is None
                   and not (expired and name == "therm_setpoint_end_time")
                   for name, value in fields.items()):
                return False
    for key, room in first.rooms.items():
        if key not in second.rooms or any(
            value is not None and getattr(second.rooms[key], name) is None
            and not (name == "setpoint_end_time" and _expired(first, second, key))
            for name, value in vars(room).items()
        ):
            return False
    return True


class VaillantData:
    """Class holding data which coordinator provides to the entity."""

    def __init__(self, client: ThermostatClient, homes: list[Home], devices: list[Device],
                 measurements: dict[tuple[str, str, MeasurementType], MeasurementItem],
                 room_temperatures: dict[str, float] | None = None,
                 boiler_statuses: dict[str, bool] | None = None,
                 room_setpoints: dict[str, RoomSetpoint] | None = None,
                 home_statuses: dict[str, HomeStatus] | None = None,
                 heating_settings: dict[str, HeatingSettings] | None = None) -> None:
        """Initialize."""

        self.client = client
        self.homes = {home.id: home for home in homes}
        self.devices = {device.id: device for device in devices}
        self.modules = {
            module.id: module for device in devices for module in device.modules
        }
        self.programs = {
            program.id: program
            for device in devices
            for module in device.modules
            for program in module.therm_program_list
        }
        self.measurements = measurements
        # Keyed by thermostat module ID; no dependency on rooms[0] ordering.
        self.room_temperatures = room_temperatures if room_temperatures is not None else {}
        self.boiler_statuses = boiler_statuses if boiler_statuses is not None else {}
        self.room_setpoints = room_setpoints if room_setpoints is not None else {}
        # homestatus by home ID; a home whose read failed at this refresh is absent.
        self.home_statuses = home_statuses if home_statuses is not None else {}
        # Raw homestatus records by module ID (room_records: the module's room).
        self.reachability_conflicts = {
            mid for snapshot in self.home_statuses.values()
            for mid in getattr(snapshot, "reachability_conflicts", ())
        }
        self.module_records = resolve_module_records(self.home_statuses)
        self.room_records = resolve_room_records(homes, self.home_statuses)
        # Settings by home ID. async_change_setting replaces them between refreshes.
        self.heating_settings = (
            heating_settings if heating_settings is not None
            else resolve_heating_settings(homes)
        )


class VaillantCoordinator(DataUpdateCoordinator[VaillantData]):
    """Class to manage fetching data from the API."""

    def __init__(self, hass: HomeAssistant, client: ThermostatClient) -> None:
        """Initialize."""

        self._attempted: dict[str, set[str]] = {}
        self._partial_status: dict[str, set[str]] = {}
        self._supported_fields: dict[str, set[tuple[str, str]]] = {}
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_method=self._update_method,
            update_interval=UPDATE_INTERVAL,
        )

        self._client = client
        self._setting_lock = asyncio.Lock()
        self._settings_reads = 0

    async def _update_method(self) -> VaillantData:
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """

        deadline = asyncio.get_running_loop().time() + _REFRESH_BUDGET
        settings_reads = self._settings_reads
        try:
            homes = await self._client.async_get_homes_data()
            devices = await self._client.async_get_thermostats_data()

            # Homestatus is optional: failure must not affect boiler controls
            # or other entities. Legacy temperatures and boiler states remain fallback.
            candidates = {}
            allow_recovery = True
            partial_status = {}
            home_statuses = {}
            for home in homes:
                if not home.id or not any(room.module_ids for room in home.rooms):
                    continue
                try:
                    snapshot = await self._client.async_get_home_status_snapshot(home.id)
                    problems, reasons = _diagnose(
                        home, devices, snapshot, self._supported_fields.setdefault(home.id, set())
                    )
                    if not reasons:
                        self._attempted.pop(home.id, None)
                    else:
                        candidates[home.id] = (home, reasons)
                    if problems:
                        partial_status[home.id] = problems
                        new = problems.difference(self._partial_status.get(home.id, ()))
                        if new:
                            _LOGGER.warning("Vaillant homestatus partial: %s", ", ".join(sorted(new)))
                    home_statuses[home.id] = snapshot
                except (ApiException, ValueError) as ex:
                    if isinstance(ex, NonRetryableException):
                        allow_recovery = False
                    reason = type(ex).__name__
                    if isinstance(ex, InvalidHomeStatusResponse) and str(ex) in _SAFE_REASONS:
                        reason += f": {ex}"
                        if str(ex) != "Home status request was not successful":
                            candidates[home.id] = (home, {"rejected_snapshot"})
                    _LOGGER.warning(
                        "Vaillant homestatus unavailable (%s); legacy fallback available",
                        reason,
                    )
            date_begin = datetime.now() - timedelta(days=1)
            measurements = {}
            for device in devices:
                for module in device.modules:
                    for measurement_type in (
                        SUPPORTED_ENERGY_MEASUREMENT_TYPES
                        + SUPPORTED_DURATION_MEASUREMENT_TYPES
                    ):
                        try:
                            measurements[(device.id, module.id, measurement_type)] = (
                                await self._client.async_get_measure(
                                    device.id,
                                    module.id,
                                    measurement_type,
                                    MeasurementScale.DAY,
                                    date_begin,
                                )
                            )
                        except RequestUnauthorizedException:
                            raise
                        except ApiException as ex:
                            if isinstance(ex, RequestBackoffException):
                                allow_recovery = False
                            _LOGGER.warning(
                                "Unable to fetch %s measurements (%s)",
                                measurement_type,
                                type(ex).__name__,
                            )
                            measurements[(device.id, module.id, measurement_type)] = []

            self._attempted = {h.id: self._attempted[h.id] for h in homes if h.id in self._attempted}
            if allow_recovery:
                await self._recover_status(candidates, devices, home_statuses, partial_status, deadline)
            statuses_by_home = {key: value.rooms for key, value in home_statuses.items()}
            boiler_statuses_by_home = {key: value.boiler_statuses for key, value in home_statuses.items()}
            self._partial_status = partial_status
            room_temperatures = resolve_room_temperatures(
                homes, devices, statuses_by_home
            )
            boiler_statuses = resolve_boiler_statuses(
                homes, devices, statuses_by_home, boiler_statuses_by_home
            )
            room_setpoints = resolve_room_setpoints(homes, devices, statuses_by_home)

            # Diagnostic only: the climate entity uses precisely this lookup.
            # Log numeric temperatures and positional indices, never IDs,
            # account metadata, credentials, or complete API payloads.
            if _LOGGER.isEnabledFor(logging.DEBUG):
                thermostat_index = 0
                for device in devices:
                    for module in device.modules:
                        if getattr(module, "type", None) != "NAThermVaillant":
                            continue
                        legacy_temperature = getattr(
                            getattr(module, "measured", None), "temperature", None
                        )
                        status_temperature = room_temperatures.get(module.id)
                        source = (
                            "homestatus"
                            if status_temperature is not None
                            else "getthermostatsdata_fallback"
                        )
                        chosen_temperature = (
                            status_temperature
                            if status_temperature is not None
                            else legacy_temperature
                        )
                        _LOGGER.debug(
                            "Vaillant room temperature source: thermostat_index=%d "
                            "source=%s homestatus_temperature=%s "
                            "legacy_temperature=%s selected_temperature=%s",
                            thermostat_index,
                            source,
                            status_temperature,
                            legacy_temperature,
                            chosen_temperature,
                        )
                        room_setpoint = room_setpoints.get(module.id)
                        selected = select_climate_setpoint(room_setpoint, module)
                        _LOGGER.debug(
                            "Vaillant setpoint source: thermostat_index=%d "
                            "mode_source=%s selected_mode=%s "
                            "target_source=%s selected_target=%s "
                            "homestatus_mode=%s homestatus_target=%s",
                            thermostat_index,
                            selected.mode_source,
                            selected.mode,
                            selected.temperature_source,
                            selected.temperature,
                            getattr(room_setpoint, "mode", None),
                            getattr(room_setpoint, "temperature", None),
                        )
                        thermostat_index += 1

            return VaillantData(
                self._client, homes, devices, measurements, room_temperatures,
                boiler_statuses, room_setpoints, home_statuses,
                # A setting changed during this refresh was read back after homes.
                self.data.heating_settings
                if self._settings_reads != settings_reads else None,
            )
        except RequestUnauthorizedException as ex:
            raise ConfigEntryAuthFailed from ex
        except ApiException as ex:
            _LOGGER.exception(ex)
            raise UpdateFailed(f"Error communicating with API: {ex}") from ex

    async def _recover_status(self, candidates, devices, snapshots, partial, deadline):
        """Share one delay and a hard refresh deadline across eligible homes."""
        read = getattr(self._client, "async_get_home_status_snapshot_once", None)
        if not candidates or not iscoroutinefunction(read):
            return
        loop = asyncio.get_running_loop()
        if deadline - loop.time() < _RECOVERY_DELAY + 0.5:
            return
        # Remember each attempted reason until a poll has no recoverable issue.
        # Alternating conflicts cannot keep replaying. Reserve capacity for a gap.
        pending = {}
        for key, (home, reasons) in candidates.items():
            tried = self._attempted.get(key, set())
            fresh = reasons - tried
            if fresh and (fresh & (_RECOVERABLE | {"rejected_snapshot"})
                          or len(tried) < 2):
                pending[key] = (home, reasons)
        if not pending:
            return
        await asyncio.sleep(_RECOVERY_DELAY)
        for key in sorted(pending):
            if deadline - loop.time() < 0.5:
                break
            home, reasons = pending[key]
            label = ", ".join(sorted(reasons))
            self._attempted.setdefault(key, set()).update(reasons)
            try:
                async with asyncio.timeout_at(deadline):
                    second = await read(key)
                supported = self._supported_fields.get(key, set()).copy()
                issues, remaining = _diagnose(home, devices, second, supported)
                first = snapshots.get(key)
                if (
                    issues & _RECOVERABLE
                    or not _improved(first, second, reasons, remaining)
                    or (first is not None and not _preserves_readings(first, second))
                ):
                    _LOGGER.warning("Vaillant homestatus recovery [%s]: no improvement", label)
                    continue
                snapshots[key] = second
                self._supported_fields[key] = supported
                if issues:
                    partial[key] = issues
                else:
                    partial.pop(key, None)
                if not remaining:
                    self._attempted.pop(key, None)
                _LOGGER.warning(
                    "Vaillant homestatus recovery [%s]: recovered; remaining=%s",
                    label, ", ".join(sorted(issues)) or "none",
                )
            except NonRetryableException as ex:
                _LOGGER.warning("Vaillant homestatus recovery [%s] stopped (%s)", label, type(ex).__name__)
                break
            except (ApiException, ValueError, TimeoutError) as ex:
                _LOGGER.warning("Vaillant homestatus recovery [%s] failed (%s)", label, type(ex).__name__)

    async def async_change_setting(
        self,
        name: str,
        send: Callable[[ThermostatClient], Awaitable[None]],
        is_applied: Callable[[], bool],
    ) -> None:
        """Send one settings command, then read homesdata until it reports the change.

        The command is never sent again and the number of reads is limited. Entities
        only ever show values that homesdata reported. Changes run one at a time, so
        that each check sees its own command.
        """

        async with self._setting_lock:
            try:
                await send(self._client)
            # "from None": the library's exceptions can include raw responses and account
            # IDs, which a traceback would show.
            except (NonOkResponseException, NonRetryableException) as ex:
                _LOGGER.error("Unable to change %s: %s", name, describe_error(ex))
                raise HomeAssistantError(
                    f"Unable to change {name}: the cloud rejected the command"
                ) from None
            except (ApiException, ValueError) as ex:
                _LOGGER.error("No valid answer changing %s: %s", name, describe_error(ex))
                raise HomeAssistantError(
                    f"No valid answer to the command to change {name}. It may have been "
                    "applied: check the value after the next refresh before repeating it"
                ) from None

            for delay in READ_BACK_DELAYS:
                await asyncio.sleep(delay)
                try:
                    homes = await self._client.async_get_homes_data()
                except ApiException as ex:
                    # The library has already repeated the read where that can help.
                    _LOGGER.warning("Unable to check %s: %s", name, describe_error(ex))
                    break
                except (NonOkResponseException, KeyError, ValueError) as ex:
                    _LOGGER.debug("Unable to check %s: %s", name, describe_error(ex))
                    continue
                self._settings_reads += 1
                self.data.heating_settings = resolve_heating_settings(homes)
                self.async_update_listeners()
                if is_applied():
                    return

        raise HomeAssistantError(
            f"The cloud accepted the command to change {name}, but the new value is not "
            "confirmed yet. Check it after the next refresh before repeating it"
        )


class VaillantDeviceEntity(CoordinatorEntity[VaillantData]):
    """Base class for Vaillant device entities."""

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[VaillantData],
        device_id: str,
    ) -> None:
        """Initialize."""

        super().__init__(coordinator)

        self._device_id = device_id

    @property
    def _client(self) -> ThermostatClient:
        """Return the instance of the client which enables HTTP communication with the API."""

        return self.coordinator.data.client

    @property
    def _home(self) -> Home:
        """Return the home that receives this device's commands."""

        home = target_home(
            self.coordinator.data.homes.values(),
            [module.id for module in self._device.modules],
        )
        if home is None:
            raise HomeAssistantError(UNKNOWN_PLACEMENT_ERROR)
        return home

    @property
    def _device(self) -> Device:
        """Return the device which this entity represents."""

        return self.coordinator.data.devices[self._device_id]

    @property
    def unique_id(self) -> str:
        """Return a unique ID to use for this entity."""

        return self._device.id

    @property
    def has_entity_name(self) -> bool:
        """Return if entity is using new entity naming conventions."""

        return True

    @property
    def device_info(self) -> dict[str, Any]:
        """Return all device info available for this entity."""

        return gateway_device_info(self._device)


class VaillantModuleEntity(CoordinatorEntity[VaillantData]):
    """Base class for Vaillant module entities."""

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[VaillantData],
        device_id: str,
        module_id: str,
    ) -> None:
        """Initialize."""

        super().__init__(coordinator)

        self._device_id = device_id
        self._module_id = module_id

    @property
    def _client(self) -> ThermostatClient:
        """Return the instance of the client which enables HTTP communication with the API."""

        return self.coordinator.data.client

    @property
    def _home(self) -> Home:
        """Return the home that receives this module's commands."""

        home = target_home(self.coordinator.data.homes.values(), [self._module_id])
        if home is None:
            raise HomeAssistantError(UNKNOWN_PLACEMENT_ERROR)
        return home

    @property
    def _room(self) -> Room:
        """Return the room that receives this module's commands."""

        room = target_room(self.coordinator.data.homes.values(), self._module_id)
        if room is None:
            raise HomeAssistantError(UNKNOWN_PLACEMENT_ERROR)
        return room

    @property
    def _device(self) -> Device:
        """Return the device which this entity represents."""

        return self.coordinator.data.devices[self._device_id]

    @property
    def _module(self) -> Module:
        """Return the module which this entity represents."""

        return self.coordinator.data.modules[self._module_id]

    @property
    def unique_id(self) -> str:
        """Return a unique ID to use for this entity."""

        return self._module.id

    @property
    def has_entity_name(self) -> bool:
        """Return if entity is using new entity naming conventions."""

        return True

    @property
    def device_info(self) -> dict[str, Any]:
        """Return all device info available for this entity."""

        return module_device_info(
            self.hass, self.coordinator.config_entry.entry_id, self._device, self._module
        )


class VaillantProgramEntity(CoordinatorEntity[VaillantData]):
    """Base class for Vaillant program entities."""

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[VaillantData],
        device_id: str,
        module_id: str,
        program_id: str,
    ) -> None:
        """Initialize."""

        super().__init__(coordinator)

        self._device_id = device_id
        self._module_id = module_id
        self._program_id = program_id

    @property
    def _client(self) -> ThermostatClient:
        """Return the instance of the client which enables HTTP communication with the API."""

        return self.coordinator.data.client

    @property
    def _device(self) -> Device:
        """Return the device which this entity represents."""

        return self.coordinator.data.devices[self._device_id]

    @property
    def _module(self) -> Module:
        """Return the module which this entity represents."""

        return self.coordinator.data.modules[self._module_id]

    @property
    def _program(self) -> Program:
        """Return the program which this entity represents."""

        return self.coordinator.data.programs[self._program_id]

    @property
    def unique_id(self) -> str:
        """Return a unique ID to use for this entity."""

        return self._program.id

    @property
    def has_entity_name(self) -> bool:
        """Return if entity is using new entity naming conventions."""

        return True

    @property
    def device_info(self) -> dict[str, Any]:
        """Return all device info available for this entity."""

        return module_device_info(
            self.hass, self.coordinator.config_entry.entry_id, self._device, self._module
        )


class VaillantMeasurementEntity(CoordinatorEntity[VaillantData]):
    """Base class for Vaillant measurement entities."""

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[VaillantData],
        device_id: str,
        module_id: str,
        measurement_type: MeasurementType,
    ) -> None:
        """Initialize."""

        super().__init__(coordinator)

        self._device_id = device_id
        self._module_id = module_id
        self._measurement_type = measurement_type

    @property
    def _client(self) -> ThermostatClient:
        """Return the instance of the client which enables HTTP communication with the API."""

        return self.coordinator.data.client

    @property
    def _device(self) -> Device:
        """Return the device which this entity represents."""

        return self.coordinator.data.devices[self._device_id]

    @property
    def _module(self) -> Module:
        """Return the module which this entity represents."""

        return self.coordinator.data.modules[self._module_id]

    @property
    def _measurement(self) -> MeasurementItem | None:
        """Return the measurement which this entity represents."""

        measurements = self.coordinator.data.measurements.get(
            (self._device_id, self._module_id, self._measurement_type), []
        )
        if not measurements:
            return None

        return measurements[-1]

    @property
    def unique_id(self) -> str:
        """Return a unique ID to use for this entity."""

        return f"{self._module.id}_{self._measurement_type}"

    @property
    def has_entity_name(self) -> bool:
        """Return if entity is using new entity naming conventions."""

        return True

    @property
    def device_info(self) -> dict[str, Any]:
        """Return all device info available for this entity."""

        return module_device_info(
            self.hass, self.coordinator.config_entry.entry_id, self._device, self._module
        )
