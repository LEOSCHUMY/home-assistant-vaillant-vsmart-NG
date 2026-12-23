"""One-shot, read-only vSMART and MiGo diagnostics for the field trial."""

from homeassistant.const import CONF_CLIENT_ID

from .const import DOMAIN
from .field_inventory import DIAGNOSTIC_CLIENTS


async def async_get_config_entry_diagnostics(hass, entry):
    """Run optional reads only for a user-requested download on a supported account."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None or coordinator.data is None:
        return {"field_inventory": {}}
    data = coordinator.data
    client = data.client
    report = {"field_inventory": client.inventory()}
    if entry.data.get(CONF_CLIENT_ID) not in DIAGNOSTIC_CLIENTS:
        return report
    report["selected_values"] = client.selected_values()
    report["optional_reads"] = await client.async_optional_reads(list(data.homes))
    return report
