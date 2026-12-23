"""Read-only inventory of selected response fields for the vSMART and MiGo field trial."""

import asyncio
from copy import deepcopy
from math import isfinite
from time import monotonic

from vaillant_netatmo_api_ng import ThermostatClient

_MIGO_ID = "na_client_android_sdbg"
DIAGNOSTIC_CLIENTS = ("na_client_android_vaillant", _MIGO_ID)
_MIGO_APP = "app_thermostat_sdbg"
_ENDPOINTS = {
    "api/homesdata": "homesdata",
    "syncapi/v1/homestatus": "homestatus",
    "api/getthermostatsdata": "getthermostatsdata",
}
_FIELDS = frozenset("""
    heating_power_request humidity reachable boiler_error ebus_error maintenance
    internal_error water_pressure water_pressure_low wifi_strength rf_strength
    firmware_revision battery_state anticipation therm_heating_type
    therm_setpoint_default_duration therm_mode therm_mode_endtime
    heating_curve heating_curve_slope therm_heating_algorithm pid_algo_period
    simple_heating_algo_deadband high_deadband dhw_setpoint_temperature dhw_temperature_min
    dhw_temperature_max dhw_always_on dhw_control measure_offset_NAVaillant_temperature
    boiler_status system_mode therm_setpoint_mode therm_setpoint_end_time
    therm_measured_temperature therm_setpoint_temperature battery_percent
    rf_status wifi_status firmware dhw dhw_min dhw_max
""".split())
_CONTAINERS = ("data", "homes", "home", "rooms", "modules", "devices",
               "measured", "schedules", "errors", "settings", "config")
_TYPES = {bool: "boolean", int: "integer", float: "number", str: "string",
          list: "array", dict: "object", type(None): "null"}


_NUMBERS = frozenset("""
    water_pressure wifi_strength rf_strength firmware_revision firmware battery_percent
    wifi_status rf_status measure_offset_NAVaillant_temperature heating_power_request
    heating_curve heating_curve_slope pid_algo_period simple_heating_algo_deadband
    high_deadband dhw_setpoint_temperature dhw_temperature_min dhw_temperature_max
    therm_setpoint_default_duration humidity
""".split())
_FLAGS = {
    "anticipation", "ebus_error", "maintenance", "internal_error", "water_pressure_low",
    "boiler_status", "dhw_always_on",
}
_ENUMS = {
    "therm_heating_type": {"radiator", "subfloor", "unknown"},
    "therm_heating_algorithm": {"simple_algo", "pid_algo"},
    "battery_state": {"full", "high", "medium", "low", "very_low", "critical", "max", "poor"},
    "dhw_control": {"water_tank", "instantaneous"},
}
_CODES = {"maintenance", "water_pressure", "boiler_error_internal"}
_READS = {
    "detailed_homesdata": "api/homesdata",
    "getconfigs": "syncapi/v1/getconfigs",
    "getreadonlydevicestate": "syncapi/v1/getreadonlydevicestate",
}


def _safe_value(key, value):
    """Exclude free text, unknown error codes and all nested payloads."""
    if key in _NUMBERS and type(value) in (int, float) and abs(value) <= 10**12 and isfinite(value):
        return value
    if key in _FLAGS and isinstance(value, bool):
        return value
    if key in _ENUMS and isinstance(value, str):
        return value if value in _ENUMS[key] else "unrecognized"
    if key == "boiler_error" and isinstance(value, list):
        known = sorted({item for item in value if isinstance(item, str) and item in _CODES})
        if any(not isinstance(item, str) or item not in _CODES for item in value):
            known.append("unrecognized")
        return known
    return None


def _collect(node, path, result, values, depth=0):
    """Only traverse known containers and emit fixed labels and filtered samples."""
    if depth > 10:
        return
    if isinstance(node, list):
        for item in node:
            _collect(item, path, result, values, depth + 1)
    elif isinstance(node, dict):
        for key in _FIELDS.intersection(node):
            result.setdefault(path + key, set()).add(_TYPES.get(type(node[key]), "other"))
            sample = _safe_value(key, node[key])
            if sample is not None:
                bucket = values.setdefault(path + key, [])
                if sample not in bucket and len(bucket) < 10:
                    bucket.append(sample)
        if path.endswith("schedules.") and "type" in node:
            result.setdefault(path + "type", set()).add(_TYPES.get(type(node["type"]), "other"))
        for key in _CONTAINERS:
            if key in node:
                _collect(node[key], path + key + ".", result, values, depth + 1)


def _summarize(body):
    """Group JSON types and selected raw samples by path, without record IDs."""
    fields, values = {}, {}
    _collect(body, "", fields, values)
    return {
        "fields": {key: sorted(types) for key, types in sorted(fields.items())},
        "values": values,
    }


class InventoryClient(ThermostatClient):
    """Observe ordinary polling and allow bounded diagnostics on demand."""

    def __init__(self, client, token_store, *, client_id=None):
        """Keep sanitized samples and a per-entry cooldown in memory."""
        super().__init__(client, token_store)
        self._migo = client_id == _MIGO_ID
        self._fields = {}
        self._values = {}
        self._next_read = 0.0
        self._optional = {}
        self._lock = asyncio.Lock()

    def _observe(self, path, response):
        if path not in _ENDPOINTS or not isinstance(response, dict):
            return
        body = response.get("body")
        if response.get("status") == "ok" and isinstance(body, dict):
            source = _ENDPOINTS[path]
            samples = {}
            _collect(body, "", self._fields.setdefault(source, {}), samples)
            self._values[source] = samples

    async def _post(self, path, data=None, json=None):
        """Observe homesdata and homestatus during ordinary polling."""
        # Match #49 on base homesdata only. Preserve the library defaults
        # for homestatus, legacy reads and every control request.
        if self._migo and path == "api/homesdata" and isinstance(json, dict):
            json = {**json, "app_type": _MIGO_APP, "app_identifier": _MIGO_APP}
        response = await super()._post(path, data=data, json=json)
        self._observe(path, response)
        return response

    async def _old_post(self, path, data=None, json=None):
        """Observe legacy thermostat readings without changing their handling."""
        response = await super()._old_post(path, data=data, json=json)
        self._observe(path, response)
        return response

    def inventory(self):
        """Return a detached snapshot without account, device or room identifiers."""
        return {
            endpoint: {key: sorted(fields[key]) for key in sorted(fields)}
            for endpoint, fields in sorted(self._fields.items())
        }

    def selected_values(self):
        """Return the latest successful samples per endpoint in raw API units."""
        return deepcopy(self._values)

    async def async_optional_reads(self, homes):
        """Allow one diagnostic batch per 30 minutes per loaded entry."""
        if len(homes) != 1 or not isinstance(homes[0], str) or not homes[0].strip():
            return {"status": "skipped_no_unique_home"}
        async with self._lock:
            if monotonic() < self._next_read:
                return {"cached": True, "results": deepcopy(self._optional)}
            self._next_read = monotonic() + 1800
            self._optional = {}
            for name in _READS:
                result = await self._read(name, homes[0])
                self._optional[name] = result
                if result["status"] in ("http_401", "http_403", "http_429", "timeout", "transport_error"):
                    break
            return {"cached": False, "results": deepcopy(self._optional)}

    async def _read(self, name, home_id):
        """Use fixed read endpoints with existing authentication and no retry loop."""
        params = {} if name == "getreadonlydevicestate" else {"home_id": home_id}
        if name == "detailed_homesdata":
            params["detailed_config"] = True
        try:
            async with asyncio.timeout(5):
                response = await self._client.post(
                    "https://app.netatmo.net/" + _READS[name], json=params,
                    auth=self._auth, timeout=5, follow_redirects=False,
                )
                # As in #49, only the two MiGo sync reads support GET on 405.
                if self._migo and response.status_code == 405 and name != "detailed_homesdata":
                    response = await self._client.get(
                        "https://app.netatmo.net/" + _READS[name], params=params,
                        headers={"content-type": "application/json"}, auth=self._auth,
                        timeout=5, follow_redirects=False,
                    )
            if response.status_code != 200:
                return {"status": f"http_{response.status_code}"}
            payload = response.json()
        except TimeoutError:
            return {"status": "timeout"}
        except ValueError:
            return {"status": "invalid_response"}
        except Exception:
            # Never include transport exceptions, URLs with parameters or response bodies.
            return {"status": "transport_error"}
        if not isinstance(payload, dict):
            return {"status": "invalid_response"}
        if payload.get("status", "ok") != "ok" or payload.get("error") or payload.get("errors"):
            return {"status": "api_error"}
        body = payload.get("body")
        if not isinstance(body, (dict, list)):
            return {"status": "invalid_response"}
        if isinstance(body, dict) and (body.get("error") or body.get("errors")):
            return {"status": "api_error"}
        if name == "detailed_homesdata":
            records = body.get("homes") if isinstance(body, dict) else None
            if not isinstance(records, list):
                return {"status": "invalid_response"}
            homes = [h for h in records if isinstance(h, dict) and h.get("id") == home_id]
            if len(homes) != 1:
                return {"status": "unmatched_home"}
            body = {"homes": homes}
        if name == "getconfigs":
            home = body.get("home") if isinstance(body, dict) else None
            if not isinstance(home, dict) or home.get("id", home_id) != home_id:
                return {"status": "unmatched_home"}
            body = {"home": home}
        return {"status": "ok", **_summarize(body)}
