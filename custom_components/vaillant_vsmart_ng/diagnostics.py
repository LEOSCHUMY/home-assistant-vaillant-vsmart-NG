"""One-shot, read-only vSMART diagnostics for the field trial."""

from homeassistant.const import CONF_CLIENT_ID

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    """Run optional reads only for a user-requested vSMART entry download."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None or coordinator.data is None:
        return {"field_inventory": {}}
    data = coordinator.data
    client = data.client
    report = {"field_inventory": client.inventory()}
    if entry.data.get(CONF_CLIENT_ID) != "na_client_android_vaillant":
        return report
    report["selected_values"] = client.selected_values()
    report["optional_reads"] = await client.async_optional_reads(list(data.homes))
    return report
