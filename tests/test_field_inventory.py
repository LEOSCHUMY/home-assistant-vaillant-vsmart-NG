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
        result = await async_get_config_entry_diagnostics(hass, SimpleNamespace(entry_id=key, data={}))
        assert result == {"field_inventory": expected}


def _reply(body, code=200):
    """Simulate a response without a network connection."""
    return SimpleNamespace(status_code=code, json=lambda: body)


async def test_selected_values_and_privacy():
    """Limit the samples to known diagnostic types and enums."""
    client = InventoryClient(None, None)
    client._observe("syncapi/v1/homestatus", {"status": "ok", "body": {"home": {
        "modules": [{"id": "private", "water_pressure": 1.4, "ebus_error": False,
                     "battery_state": "full", "wifi_strength": 0, "firmware_revision": 234,
                     "boiler_error": ["maintenance", "private", {"id": "private"}],
                     "dhw_control": "private", "rf_strength": float("nan")}],
        "rooms": [{"therm_measured_temperature": 18.6, "heating_power_request": 0,
                   "measure_offset_NAVaillant_temperature": -2, "name": "private"}]}}})
    values = client.selected_values()["homestatus"]
    assert values == {
        "home.modules.water_pressure": [1.4], "home.modules.ebus_error": [False],
        "home.modules.battery_state": ["full"], "home.modules.wifi_strength": [0],
        "home.modules.firmware_revision": [234],
        "home.modules.boiler_error": [["maintenance", "unrecognized"]],
        "home.modules.dhw_control": ["unrecognized"],
        "home.rooms.heating_power_request": [0],
        "home.rooms.measure_offset_NAVaillant_temperature": [-2],
    }
    values.clear()
    assert client.selected_values()["homestatus"]


async def test_download_reads_settings_once(monkeypatch):
    """One user-initiated batch, no control requests, no unfiltered records."""
    import asyncio

    from custom_components.vaillant_vsmart_ng import field_inventory

    clock = [1000]
    monkeypatch.setattr(field_inventory, "monotonic", lambda: clock[0])
    answers = [
        _reply({"status": "ok", "body": {"homes": [
            {"id": "private", "modules": [{"heating_curve_slope": 12}]},
            {"id": "other", "modules": [{"water_pressure": 99}]}]}}),
        _reply({"body": {"home": {"id": "private", "modules": [{"dhw_control": "water_tank"}]}}}),
        _reply({"body": {"data": {"modules": [{"id": "private", "ebus_error": True}]}}}),
    ]
    post = AsyncMock(side_effect=answers * 2)
    client = InventoryClient(SimpleNamespace(post=post), None)
    entry = SimpleNamespace(entry_id="entry", data={"client_id": "na_client_android_vaillant"})
    data = SimpleNamespace(client=client, homes={"private": object()})
    hass = SimpleNamespace(data={DOMAIN: {"entry": SimpleNamespace(data=data)}})
    assert not post.called
    first, second = await asyncio.gather(
        async_get_config_entry_diagnostics(hass, entry),
        async_get_config_entry_diagnostics(hass, entry))
    assert "private" not in repr(first)
    assert first["optional_reads"]["cached"] is False
    assert second["optional_reads"]["cached"] is True
    reports = first["optional_reads"]["results"]
    assert reports["detailed_homesdata"]["fields"] == {"homes.modules.heating_curve_slope": ["integer"]}
    assert reports["getconfigs"]["values"] == {"home.modules.dhw_control": ["water_tank"]}
    assert reports["getreadonlydevicestate"]["values"] == {"data.modules.ebus_error": [True]}
    assert [call.args[0] for call in post.await_args_list] == [
        "https://app.netatmo.net/api/homesdata", "https://app.netatmo.net/syncapi/v1/getconfigs",
        "https://app.netatmo.net/syncapi/v1/getreadonlydevicestate"]
    assert [call.kwargs["json"] for call in post.await_args_list] == [
        {"home_id": "private", "detailed_config": True}, {"home_id": "private"}, {}]
    clock[0] += 1801
    await client.async_optional_reads(["private"])
    assert post.await_count == 6


async def test_failed_reads_and_rate_limit():
    """Preserve passive data, reject unrelated homes and stop on rate limiting."""
    post = AsyncMock(side_effect=[
        _reply({"body": {"homes": [{"id": "private", "anticipation": True}]}}),
        _reply({"body": {"errors": ["private"]}}),
        _reply({}, 429)])
    client = InventoryClient(SimpleNamespace(post=post), None)
    assert await client.async_optional_reads(["one", "two"]) == {"status": "skipped_no_unique_home"}
    assert not post.called
    results = (await client.async_optional_reads(["home"]))["results"]
    assert results == {"detailed_homesdata": {"status": "unmatched_home"},
                       "getconfigs": {"status": "api_error"},
                       "getreadonlydevicestate": {"status": "http_429"}}
    for reply, status in [(_reply({}, 429), "http_429"), (TimeoutError("private"), "timeout"),
                          (RuntimeError("private"), "transport_error")]:
        post = AsyncMock(side_effect=[reply])
        client = InventoryClient(SimpleNamespace(post=post), None)
        assert (await client.async_optional_reads(["home"]))["results"] == {
            "detailed_homesdata": {"status": status}}
        assert (await client.async_optional_reads(["home"]))["cached"]
        assert post.await_count == 1
