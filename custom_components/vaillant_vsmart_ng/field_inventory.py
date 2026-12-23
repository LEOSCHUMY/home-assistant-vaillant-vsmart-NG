"""Passive inventory of selected response fields for the vSMART field trial."""

from vaillant_netatmo_api_ng import ThermostatClient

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
    heating_curve_slope therm_heating_algorithm pid_algo_period
    simple_heating_algo_deadband dhw_setpoint_temperature dhw_temperature_min
    dhw_temperature_max dhw_always_on dhw_control measure_offset_NAVaillant_temperature
    boiler_status system_mode therm_setpoint_mode therm_setpoint_end_time
    therm_measured_temperature therm_setpoint_temperature battery_percent
    rf_status wifi_status firmware dhw dhw_min dhw_max
""".split())
_CONTAINERS = ("data", "homes", "home", "rooms", "modules", "devices",
               "measured", "schedules", "errors", "settings", "config")
_TYPES = {bool: "boolean", int: "integer", float: "number", str: "string",
          list: "array", dict: "object", type(None): "null"}


def _collect(node, path, result, depth=0):
    """Only traverse known containers and emit fixed labels, never payload values."""
    if depth > 10:
        return
    if isinstance(node, list):
        for item in node:
            _collect(item, path, result, depth + 1)
    elif isinstance(node, dict):
        for key in _FIELDS.intersection(node):
            result.setdefault(path + key, set()).add(_TYPES.get(type(node[key]), "other"))
        if path.endswith("schedules.") and "type" in node:
            result.setdefault(path + "type", set()).add(_TYPES.get(type(node["type"]), "other"))
        for key in _CONTAINERS:
            if key in node:
                _collect(node[key], path + key + ".", result, depth + 1)


class InventoryClient(ThermostatClient):
    """Observe successful reads for this entry since setup, without extra requests."""

    def __init__(self, client, token_store):
        """Keep only aggregated field names and JSON types in memory."""
        super().__init__(client, token_store)
        self._fields = {}

    def _observe(self, path, response):
        if path not in _ENDPOINTS or not isinstance(response, dict):
            return
        body = response.get("body")
        if response.get("status") == "ok" and isinstance(body, dict):
            _collect(body, "", self._fields.setdefault(_ENDPOINTS[path], {}))

    async def _post(self, path, data=None, json=None):
        """Observe homesdata and homestatus during ordinary polling."""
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
