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
    assert reports["detailed_homesdata"]["values"] == {"homes.modules.heating_curve_slope": [12]}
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


async def test_migo_request_scope(monkeypatch):
    """Match the MiGo base read while preserving other clients and commands."""
    post = AsyncMock(return_value={"status": "ok", "body": {"homes": []}})
    monkeypatch.setattr(ThermostatClient, "_post", post)
    for client_id, app in [
        ("na_client_android_sdbg", "app_thermostat_sdbg"),
        ("na_client_android_vaillant", "app_thermostat_vaillant"),
        ("unknown_sdbg", "app_thermostat_vaillant"),
    ]:
        client = InventoryClient(None, None, client_id=client_id)
        await client.async_get_homes_data()
        assert post.await_args.kwargs["json"] == {
            "app_type": app, "app_identifier": app, "sync_measurements": True}
        await client._async_get_home_status_response("home")
        assert post.await_args.kwargs["json"]["app_type"] == "app_thermostat_vaillant"
        await client._post("api/sethomedata", json={"unchanged": True})
        assert post.await_args.kwargs["json"] == {"unchanged": True}
    assert post.await_count == 9


async def test_migo_download_and_sync_fallback():
    """Only MiGo sync reads can retry as GET, within the same diagnostic batch."""
    post = AsyncMock(side_effect=[_reply({}, 405) for _ in range(3)])
    get = AsyncMock(side_effect=[
        _reply({"body": {"home": {"id": "private", "modules": [{"dhw_always_on": True}]}}}),
        _reply({"body": {"modules": [{"id": "private", "water_pressure": 1.3}]}})])
    client = InventoryClient(SimpleNamespace(post=post, get=get), None,
                             client_id="na_client_android_sdbg")
    client._observe("syncapi/v1/homestatus", {"status": "ok", "body": {
        "home": {"rooms": [{"heating_power_request": 0, "humidity": 60}]}}})
    entry = SimpleNamespace(entry_id="entry", data={"client_id": "na_client_android_sdbg"})
    data = SimpleNamespace(client=client, homes={"private": object()})
    hass = SimpleNamespace(data={DOMAIN: {"entry": SimpleNamespace(data=data)}})
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert set(report) == {"field_inventory", "selected_values", "optional_reads"}
    assert report["selected_values"]["homestatus"]["home.rooms.heating_power_request"] == [0]
    assert report["field_inventory"]["homestatus"]["home.rooms.humidity"] == ["integer"]
    assert "private" not in repr(report)
    reads = report["optional_reads"]["results"]
    assert reads["detailed_homesdata"] == {"status": "http_405"}
    assert reads["getconfigs"]["fields"] == {"home.modules.dhw_always_on": ["boolean"]}
    assert reads["getreadonlydevicestate"]["values"] == {"modules.water_pressure": [1.3]}
    assert post.await_count == 3
    assert [call.kwargs["params"] for call in get.await_args_list] == [{"home_id": "private"}, {}]
    assert all(call.kwargs["follow_redirects"] is False for call in get.await_args_list)
    assert (await async_get_config_entry_diagnostics(hass, entry))["optional_reads"]["cached"]
    assert get.await_count == 2


async def test_vsmart_and_unknown_clients_never_use_migo_fallback():
    """A 405 stays a 405 on Vaillant and unknown IDs get no optional reads."""
    post = AsyncMock(return_value=_reply({}, 405))
    get = AsyncMock()
    client = InventoryClient(SimpleNamespace(post=post, get=get), None,
                             client_id="na_client_android_vaillant")
    data = SimpleNamespace(client=client, homes={"home": object()})
    hass = SimpleNamespace(data={DOMAIN: {"entry": SimpleNamespace(data=data)}})
    entry = SimpleNamespace(entry_id="entry", data={"client_id": "unknown_sdbg"})
    assert await async_get_config_entry_diagnostics(hass, entry) == {"field_inventory": {}}
    post.assert_not_awaited()
    entry.data["client_id"] = "na_client_android_vaillant"
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert post.await_count == 3
    assert report["optional_reads"]["results"]["getconfigs"]["status"] == "http_405"
    get.assert_not_awaited()


def test_advanced_settings_raw_samples():
    """Keep raw configuration codes, zero and false without guessing units."""
    from custom_components.vaillant_vsmart_ng.field_inventory import _summarize

    settings = {
        "heating_curve_slope": 12, "pid_algo_period": 2, "simple_heating_algo_deadband": 0,
        "therm_heating_algorithm": "pid_algo", "dhw_always_on": False,
        "dhw_setpoint_temperature": 45, "dhw_temperature_min": 35, "dhw_temperature_max": 65,
    }
    report = _summarize({"homes": [{"therm_heating_type": "radiator", "modules": [settings]}]})
    assert report["values"] == {
        "homes.therm_heating_type": ["radiator"],
        **{"homes.modules." + key: [value] for key, value in settings.items()},
    }


def test_advanced_settings_privacy():
    """Mask unknown strings and reject mismatched or non-finite values."""
    from custom_components.vaillant_vsmart_ng.field_inventory import _summarize

    report = _summarize({"therm_heating_algorithm": "private", "therm_heating_type": "private",
                         "pid_algo_period": True, "dhw_always_on": 1, "boiler_status": "private",
                         "heating_curve_slope": float("inf"), "humidity": {"id": "private"}})
    assert report["values"] == {"therm_heating_algorithm": ["unrecognized"],
                                "therm_heating_type": ["unrecognized"]}
    assert "private" not in repr(report)


def test_boiler_status_tracks_latest_sample():
    """Report each source separately, without retaining a previous firing state."""
    client = InventoryClient(None, None)
    for active in (True, False):
        client._observe("syncapi/v1/homestatus", {"status": "ok", "body": {"home": {
            "modules": [{"boiler_status": active}]}}})
        client._observe("api/getthermostatsdata", {"status": "ok", "body": {"devices": [
            {"modules": [{"boiler_status": active}]}]}})
        values = client.selected_values()
        assert values["homestatus"]["home.modules.boiler_status"] == [active]
        assert values["getthermostatsdata"]["devices.modules.boiler_status"] == [active]
