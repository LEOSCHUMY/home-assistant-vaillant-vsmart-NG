"""Regression tests for homestatus-driven HVAC action and legacy fallback."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.climate.const import HVACAction
import pytest
from vaillant_netatmo_api_ng import ApiException, HomeStatus, RoomStatus, SystemMode

from custom_components.vaillant_vsmart_ng.boiler_status import resolve_boiler_statuses
from custom_components.vaillant_vsmart_ng.climate import VaillantClimate
from custom_components.vaillant_vsmart_ng.entity import VaillantCoordinator


def topology(legacy=True):
    """Build one known thermostat with two repeated home room records."""
    room = SimpleNamespace(id="room", module_ids=["thermostat"])
    homes = [SimpleNamespace(id="home", rooms=[room, room], record={})]
    module = SimpleNamespace(
        id="thermostat", type="NAThermVaillant", boiler_status=legacy,
        therm_program_list=[], measured=SimpleNamespace(temperature=19.7),
    )
    devices = [SimpleNamespace(id="device", modules=[module], system_mode=SystemMode.WINTER)]
    statuses = {"home": {"room": RoomStatus("room", 19.8, 20.0, True)}}
    return homes, devices, statuses


@pytest.mark.parametrize("value", [False, True])
def test_module_id_matching_ignores_order_and_unrelated_modules(value):
    """Accept explicit False, and never use another module's state."""
    homes, devices, statuses = topology()
    homes[0].rooms.insert(0, SimpleNamespace(id="other-room", module_ids=["other"]))
    readings = {"home": {"other": not value, "thermostat": value}}
    assert resolve_boiler_statuses(homes, devices, statuses, readings) == {"thermostat": value}


def test_cross_home_ambiguity_is_not_resolved_by_order():
    """A thermostat claimed by two homes cannot use either home's reading."""
    homes, devices, statuses = topology()
    homes.append(SimpleNamespace(id="another-home", rooms=homes[0].rooms))
    assert resolve_boiler_statuses(
        homes, devices, statuses, {"home": {"thermostat": True}}
    ) == {}


def test_unreachable_room_or_failed_home_does_not_use_module_readings():
    """A failed optional endpoint cannot reuse earlier valid states."""
    homes, devices, statuses = topology()
    readings = {"home": {"thermostat": True}}
    assert resolve_boiler_statuses(homes, devices, {}, readings) == {}
    statuses["home"]["room"] = RoomStatus("room", 19.8, 20.0, False)
    assert resolve_boiler_statuses(homes, devices, statuses, readings) == {}


@pytest.mark.parametrize(
    ("current", "legacy", "expected"),
    [(True, False, HVACAction.HEATING), (False, True, HVACAction.IDLE),
     (None, True, HVACAction.HEATING), (None, False, HVACAction.IDLE)],
)
def test_hvac_action_prefers_current_boolean_and_falls_back_only_when_absent(
    current, legacy, expected
):
    """Reproduce both observed transitions with the legacy endpoint reversed."""
    _, devices, _ = topology(legacy)
    coordinator = MagicMock()
    coordinator.data = SimpleNamespace(
        devices={"device": devices[0]}, modules={"thermostat": devices[0].modules[0]},
        boiler_statuses={} if current is None else {"thermostat": current},
    )
    climate = VaillantClimate(coordinator, "device", "thermostat")
    assert climate.hvac_action == expected


@pytest.mark.parametrize("mode", [SystemMode.FROSTGUARD, SystemMode.SUMMER])
def test_off_modes_keep_precedence(mode):
    """The new data source must not override system OFF modes."""
    _, devices, _ = topology()
    devices[0].system_mode = mode
    coordinator = MagicMock()
    coordinator.data = SimpleNamespace(
        devices={"device": devices[0]}, modules={"thermostat": devices[0].modules[0]},
        boiler_statuses={"thermostat": True},
    )
    assert VaillantClimate(coordinator, "device", "thermostat").hvac_action == HVACAction.OFF


async def test_coordinator_single_request_and_fresh_fallback_after_failure(hass):
    """Use one snapshot per home; failed next polls must not retain True."""
    homes, devices, statuses = topology(legacy=False)
    client = MagicMock()
    client.async_get_homes_data = AsyncMock(return_value=homes)
    client.async_get_thermostats_data = AsyncMock(return_value=devices)
    client.async_get_measure = AsyncMock(return_value=[])
    client.async_get_home_status_snapshot = AsyncMock(side_effect=[
        HomeStatus(statuses["home"], {"thermostat": True}),
        HomeStatus(statuses["home"], {}),
        ApiException("optional endpoint unavailable", None, None),
    ])
    coordinator = VaillantCoordinator(hass, client)
    first = await coordinator._update_method()
    assert first.boiler_statuses == {"thermostat": True}
    assert first.room_temperatures == {"thermostat": 19.8}
    client.async_get_home_status_snapshot.assert_awaited_once_with("home")
    client.async_get_home_status.assert_not_called()

    second = await coordinator._update_method()
    assert second.boiler_statuses == {}
    assert second.room_temperatures == {"thermostat": 19.8}
    third = await coordinator._update_method()
    assert third.boiler_statuses == {}
    assert third.room_temperatures == {}
    assert first.boiler_statuses == {"thermostat": True}
    coordinator.async_set_updated_data(third)
    climate = VaillantClimate(coordinator, "device", "thermostat")
    assert climate.hvac_action == HVACAction.IDLE
    assert climate.native_current_temperature == 19.7


def test_debug_log_contains_only_indices_and_readings(caplog):
    """Neither account IDs nor module IDs are exposed by source diagnostics."""
    homes, devices, statuses = topology()
    with caplog.at_level("DEBUG", logger="custom_components.vaillant_vsmart_ng.boiler_status"):
        resolve_boiler_statuses(homes, devices, statuses, {"home": {"thermostat": False}})
    assert "source=homestatus" in caplog.text
    assert "selected=False" in caplog.text
    assert "module_id" not in caplog.text
    assert "thermostat'" not in caplog.text


async def test_partial_status_reports_missing_modules_once_and_recovers(hass, caplog):
    """Report partial data without leaking IDs or repeating a persistent warning."""
    homes, devices, statuses = topology()
    client = MagicMock()
    client.async_get_homes_data = AsyncMock(return_value=homes)
    client.async_get_thermostats_data = AsyncMock(return_value=devices)
    client.async_get_measure = AsyncMock(return_value=[])
    partial = HomeStatus(statuses["home"], {}, {}, {"thermostat": {}})
    complete = HomeStatus(statuses["home"], {}, {}, {"device": {}, "thermostat": {}})
    client.async_get_home_status_snapshot = AsyncMock(side_effect=[
        partial, partial, complete, partial, HomeStatus({}, {}, {}, {"device": {}})
    ])
    coordinator = VaillantCoordinator(hass, client)
    for _ in range(5):
        result = await coordinator._update_method()
    assert caplog.text.count("missing_gateway_record") == 2
    assert caplog.text.count("missing_thermostat_record") == 1
    assert result.module_records == {"device": {}}
    assert client.async_get_home_status_snapshot.await_count == 5


async def test_homestatus_validation_logs_only_safe_reasons(hass, caplog):
    """Unknown reasons and diagnostic values never expose private data."""
    from vaillant_netatmo_api_ng.homestatus import InvalidHomeStatusResponse

    homes, devices, _ = topology()
    client = MagicMock()
    client.async_get_homes_data = AsyncMock(return_value=homes)
    client.async_get_thermostats_data = AsyncMock(return_value=devices)
    client.async_get_measure = AsyncMock(return_value=[])
    client.async_get_home_status_snapshot = AsyncMock(side_effect=[
        InvalidHomeStatusResponse("Missing home status body"),
        InvalidHomeStatusResponse("PRIVATE-ID"), ValueError("PRIVATE-ID"),
        SimpleNamespace(rooms={}, boiler_statuses={}, room_records={}, module_records={},
                        diagnostics=("conflicting_module_records", "PRIVATE-ID")),
    ])
    coordinator = VaillantCoordinator(hass, client)
    for _ in range(4):
        result = await coordinator._update_method()
        assert result.module_records == {}
    assert "Missing home status body" in caplog.text
    assert "conflicting_module_records" in caplog.text
    assert "PRIVATE-ID" not in caplog.text


async def test_partial_fields_learn_recover_and_warn_once_per_condition(hass, caplog):
    """No stale readings, extra calls, or duplicate warnings as other fields change."""
    homes, devices, statuses = topology()
    client = MagicMock()
    client.async_get_homes_data = AsyncMock(return_value=homes)
    client.async_get_thermostats_data = AsyncMock(return_value=devices)
    client.async_get_measure = AsyncMock(return_value=[])

    def snapshot(gateway, thermostat, room=None):
        return HomeStatus(statuses["home"], {}, {"room": room or {}}, {
            "device": {"water_pressure": 1.4, "wifi_strength": 51, **gateway},
            "thermostat": thermostat,
        })

    empty = snapshot({}, {})
    valid = snapshot({"boiler_error": [], "ebus_error": False},
                     {"battery_state": 0, "reachable": False})
    fallback = snapshot({}, {"battery_state": "high"}, {"reachable": False})
    invalid = snapshot({"boiler_error": "PRIVATE", "ebus_error": 0},
                       {"battery_state": True, "reachable": 1})
    client.async_get_home_status_snapshot = AsyncMock(
        side_effect=[empty, valid, fallback, empty, invalid, valid, empty]
    )
    coordinator = VaillantCoordinator(hass, client)
    for _ in range(2):
        await coordinator._update_method()
    assert "homestatus partial" not in caplog.text
    result = await coordinator._update_method()
    assert result.module_records["device"] == {"water_pressure": 1.4, "wifi_strength": 51}
    assert "missing_thermostat_reachability" not in caplog.text
    assert "missing_battery_state" not in caplog.text
    for _ in range(4):
        await coordinator._update_method()
    for field in ("boiler_error", "ebus_error", "battery_state", "thermostat_reachability"):
        assert caplog.text.count(f"missing_{field}") == 2
    assert "PRIVATE" not in caplog.text
    assert client.async_get_home_status_snapshot.await_count == 7


def test_field_support_is_device_specific_and_missing_records_take_precedence():
    """An unsupported device must not inherit another device's fields."""
    from custom_components.vaillant_vsmart_ng.entity import _snapshot_problems

    homes, devices, _ = topology()
    home = homes[0]
    seen = set()
    full = HomeStatus({}, {}, {}, {"device": {"ebus_error": True},
                                   "thermostat": {"battery_state": "high"}})
    assert not _snapshot_problems(home, devices, full, seen)
    assert _snapshot_problems(home, devices, HomeStatus({}, {}), seen) == {
        "missing_gateway_record", "missing_thermostat_record",
    }
    devices[0].id = "other"
    devices[0].modules[0].id = "second"
    home.rooms[0].module_ids = ["second"]
    other = HomeStatus({}, {}, {}, {"other": {}, "second": {}})
    assert not _snapshot_problems(home, devices, other, seen)


@pytest.mark.parametrize("rejected", [False, True])
async def test_one_recovery_per_incident(hass, monkeypatch, rejected):
    """Rearm only after a healthy read."""
    from vaillant_netatmo_api_ng.homestatus import InvalidHomeStatusResponse

    monkeypatch.setattr("custom_components.vaillant_vsmart_ng.entity._RECOVERY_DELAY", 0)
    homes, devices, statuses = topology()
    complete = HomeStatus(statuses["home"], {}, {}, {"device": {}, "thermostat": {}})
    bad = InvalidHomeStatusResponse("Missing home status body") if rejected else HomeStatus(
        statuses["home"], {}, {}, {"thermostat": {}}
    )
    client = MagicMock()
    client.async_get_homes_data = AsyncMock(return_value=homes)
    client.async_get_thermostats_data = AsyncMock(return_value=devices)
    client.async_get_measure = AsyncMock(return_value=[])
    client.async_get_home_status_snapshot = AsyncMock(side_effect=[bad, bad, complete, bad])
    read = client.async_get_home_status_snapshot_once = AsyncMock(side_effect=[TimeoutError(), complete])
    coordinator = VaillantCoordinator(hass, client)
    for count in (1, 1, 1, 2):
        data = await coordinator._update_method()
        assert read.await_count == count
    assert data.module_records == complete.module_records


async def test_conflict_recovery_does_not_drop_good_fields(hass, monkeypatch):
    """Keep the original snapshot when a replacement drops Wi-Fi."""
    monkeypatch.setattr("custom_components.vaillant_vsmart_ng.entity._RECOVERY_DELAY", 0)
    homes, devices, statuses = topology()
    first = SimpleNamespace(
        rooms=statuses["home"], boiler_statuses={}, room_records={},
        module_records={"device": {"wifi_strength": 51}, "thermostat": {"reachable": True}},
        diagnostics=("conflicting_module_records",),
        disputed_fields={("module", "thermostat", "rf_strength")},
    )
    second = HomeStatus(statuses["home"], {}, {}, {
        "device": {}, "thermostat": {"reachable": True, "rf_strength": 57}
    })
    client = MagicMock()
    client.async_get_homes_data = AsyncMock(return_value=homes)
    client.async_get_thermostats_data = AsyncMock(return_value=devices)
    client.async_get_measure = AsyncMock(return_value=[])
    client.async_get_home_status_snapshot = AsyncMock(return_value=first)
    client.async_get_home_status_snapshot_once = AsyncMock(return_value=second)
    data = await VaillantCoordinator(hass, client)._update_method()
    client.async_get_home_status_snapshot_once.assert_awaited_once_with("home")
    assert data.module_records == first.module_records


async def test_recovery_disabled_without_one_shot_api(hass, monkeypatch):
    """The released library must never receive a second ordinary read."""
    monkeypatch.setattr("custom_components.vaillant_vsmart_ng.entity._RECOVERY_DELAY", 0)
    homes, devices, _ = topology()
    client = SimpleNamespace(
        async_get_homes_data=AsyncMock(return_value=homes),
        async_get_thermostats_data=AsyncMock(return_value=devices),
        async_get_measure=AsyncMock(return_value=[]),
        async_get_home_status_snapshot=AsyncMock(return_value=HomeStatus({}, {})),
    )
    await VaillantCoordinator(hass, client)._update_method()
    client.async_get_home_status_snapshot.assert_awaited_once_with("home")


async def test_exhausted_budget_skips_recovery_without_consuming_attempt(hass):
    """A slow refresh leaves the incident eligible for the next poll."""
    client = SimpleNamespace(async_get_home_status_snapshot_once=AsyncMock())
    coordinator = VaillantCoordinator(hass, client)
    await coordinator._recover_status({"home": None}, [], {}, {}, deadline=0)
    client.async_get_home_status_snapshot_once.assert_not_awaited()
    assert not coordinator._attempted


def _conflict(field):
    return SimpleNamespace(
        rooms={}, room_records={}, boiler_statuses={},
        module_records={"device": {}, "thermostat": {}},
        diagnostics=("conflicting_module_records",),
        disputed_fields={("module", "PRIVATE-ID", field), ("module", "PRIVATE-ID", "PRIVATE-FIELD")},
    )


def _recovery_client(hass, monkeypatch, regular, recovery):
    monkeypatch.setattr("custom_components.vaillant_vsmart_ng.entity._RECOVERY_DELAY", 0)
    homes, devices, _ = topology()
    client = SimpleNamespace(
        async_get_homes_data=AsyncMock(return_value=homes),
        async_get_thermostats_data=AsyncMock(return_value=devices),
        async_get_measure=AsyncMock(return_value=[]),
        async_get_home_status_snapshot=AsyncMock(side_effect=regular),
        async_get_home_status_snapshot_once=AsyncMock(side_effect=recovery),
    )
    return VaillantCoordinator(hass, client), client


@pytest.mark.parametrize("field", ["rf_strength", "wifi_strength", "battery_percent"])
async def test_partial_recovery_retains_safe_diagnostics(hass, monkeypatch, caplog, field):
    """Recover a missing response while recording residual conflicts privately."""
    partial = _conflict(field)
    coordinator, _ = _recovery_client(hass, monkeypatch, [HomeStatus({}, {})], [partial])
    data = await coordinator._update_method()
    assert data.home_statuses["home"] is partial
    assert "conflicting_module_records" in coordinator._partial_status["home"]
    assert f"disputed_{field}" in caplog.text
    assert "PRIVATE" not in caplog.text


async def test_conflict_then_gap_and_rearm(hass, monkeypatch, caplog):
    """A failed signal retry cannot consume a later gap or block rearming."""
    rf = _conflict("rf_strength")
    gap = HomeStatus({}, {})
    normal = HomeStatus({}, {}, {}, {"device": {}, "thermostat": {}})
    coordinator, client = _recovery_client(
        hass, monkeypatch, [rf, rf, gap, normal, rf], [TimeoutError(), normal, TimeoutError()]
    )
    coordinator._supported_fields["home"] = {("thermostat", "battery_state")}
    for count in (1, 1, 2, 2, 3):
        data = await coordinator._update_method()
        assert client.async_get_home_status_snapshot_once.await_count == count
        if count == 2:
            assert data.home_statuses["home"] is normal
            assert "missing_battery_state" in coordinator._partial_status["home"]
    assert "recovery [disputed_rf_strength] failed" in caplog.text
    assert "PRIVATE" not in caplog.text


async def test_alternating_signals_do_not_loop(hass, monkeypatch):
    """Limit retries across alternating signal conflicts, ignoring battery metadata."""
    coordinator, client = _recovery_client(
        hass, monkeypatch, [_conflict("battery_percent")] +
        [_conflict("rf_strength"), _conflict("wifi_strength")] * 3, [TimeoutError(), TimeoutError()]
    )
    for count in (0, 1, 2, 2, 2, 2, 2):
        await coordinator._update_method()
        assert client.async_get_home_status_snapshot_once.await_count == count


async def test_measurement_backoff_prevents_retry(hass, monkeypatch):
    """A measurement 429 vetoes the optional read for the entire refresh."""
    from vaillant_netatmo_api_ng import RequestBackoffException

    coordinator, client = _recovery_client(hass, monkeypatch, [HomeStatus({}, {})], [])
    client.async_get_measure.side_effect = RequestBackoffException("rate limited", None, None)
    await coordinator._update_method()
    client.async_get_measure.assert_awaited()
    client.async_get_home_status_snapshot_once.assert_not_awaited()
    assert not coordinator._attempted


@pytest.mark.parametrize("end,mode,accept", [(99, "home", True), (101, "home", False),
                                              (99, "manual", False), (99, None, False)])
def test_only_expired_manual_deadline_may_disappear(monkeypatch, end, mode, accept):
    """Check both typed and raw readings when a manual override ends."""
    from custom_components.vaillant_vsmart_ng.entity import _preserves_readings

    monkeypatch.setattr("custom_components.vaillant_vsmart_ng.entity.time", SimpleNamespace(time=lambda: 100))
    before = HomeStatus({"r": RoomStatus("r", 20, 20, True, "manual", end)}, {},
                        {"r": {"therm_setpoint_end_time": end}})
    after = HomeStatus({"r": RoomStatus("r", 20, 19, True, mode, None)}, {}, {"r": {}})
    assert _preserves_readings(before, after) is accept


@pytest.mark.parametrize("case", ["gateway", "unchanged", "omitted", "resolved"])
async def test_mixed_gap_and_signal_recovery(hass, monkeypatch, caplog, case):
    """Retain a restored gateway even with disputed RF, without false recoveries."""
    first = _conflict("rf_strength")
    second = _conflict("rf_strength")
    if case == "gateway":
        del first.module_records["device"]
        second.module_records["device"] = {"water_pressure": 1.4, "ebus_error": False}
    if case in {"omitted", "resolved"}:
        second.disputed_fields = set()
        second.diagnostics = ()
    if case == "resolved":
        second.module_records["PRIVATE-ID"] = {"rf_strength": 0}
    coordinator, _ = _recovery_client(hass, monkeypatch, [first], [second])
    data = await coordinator._update_method()
    accepted = case in {"gateway", "resolved"}
    assert data.home_statuses["home"] is (second if accepted else first)
    assert ("no improvement" in caplog.text) is not accepted
    if case == "gateway":
        assert data.module_records["device"]["water_pressure"] == 1.4
        assert data.module_records["device"]["ebus_error"] is False
        assert "disputed_rf_strength" in coordinator._partial_status["home"]
        assert "missing_gateway_record" not in coordinator._partial_status["home"]
