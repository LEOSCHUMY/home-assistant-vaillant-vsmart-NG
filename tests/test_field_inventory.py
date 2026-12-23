"""Check the passive diagnostic report and unchanged API calls."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from vaillant_netatmo_api_ng import ThermostatClient

from custom_components.vaillant_vsmart_ng.const import DOMAIN
from custom_components.vaillant_vsmart_ng.diagnostics import async_get_config_entry_diagnostics
from custom_components.vaillant_vsmart_ng.field_inventory import InventoryClient


async def test_passive_inventory(monkeypatch):
    """Normal polling uses one call, preserves response, and records only field types."""
    client = InventoryClient(None, None)
    homes = {"status": "ok", "body": {"homes": [
        {"id": "private", "name": "private", "schedules": [{"type": "private"}],
         "anticipation": False, "rooms": [], "modules": []}]}}
    post = AsyncMock(return_value=homes)
    monkeypatch.setattr(ThermostatClient, "_post", post)
    await client.async_get_homes_data()
    post.assert_awaited_once()
    assert client.inventory() == {"homesdata": {
        "homes.schedules.type": ["string"], "homes.anticipation": ["boolean"]}}
    status = {"status": "ok", "body": {"data": {"home": {
        "rooms": [{"heating_power_request": 0}, {"heating_power_request": None}],
        "modules": [{"water_pressure": 1.2, "boiler_error": {"private": "private"}}],
        "private": {"humidity": 80}}}}}
    post.return_value = status
    assert await client._async_get_home_status_response("private") is status
    assert post.await_count == 2
    assert client.inventory()["homestatus"] == {
        "data.home.rooms.heating_power_request": ["integer", "null"],
        "data.home.modules.water_pressure": ["number"],
        "data.home.modules.boiler_error": ["object"]}
    legacy = {"status": "ok", "body": {"devices": [{"system_mode": "private"}]}}
    old = AsyncMock(return_value=legacy)
    monkeypatch.setattr(ThermostatClient, "_old_post", old)
    assert await client._old_post("api/getthermostatsdata") is legacy
    old.assert_awaited_once()
    assert client.inventory()["getthermostatsdata"] == {"devices.system_mode": ["string"]}


async def test_entry_isolation_and_exclusions():
    """Exclude failures, writes, arbitrary keys, values and other entries."""
    client = InventoryClient(None, None)
    client._observe("api/homesdata", {"status": "error", "body": {"humidity": 0}})
    client._observe("api/sethomedata", {"status": "ok", "body": {"humidity": 0}})
    client._observe("api/homesdata", None)
    assert client.inventory() == {}
    client._observe("api/homesdata", {"status": "ok", "body": {
        "homes": [{"therm_mode": "private", "username": "private"}]}})
    coordinator = SimpleNamespace(data=SimpleNamespace(client=client))
    hass = SimpleNamespace(data={DOMAIN: {"one": coordinator}})
    for key, expected in [("two", {}), ("one", {"homesdata": {"homes.therm_mode": ["string"]}})]:
        result = await async_get_config_entry_diagnostics(hass, SimpleNamespace(entry_id=key))
        assert result == {"field_inventory": expected}
