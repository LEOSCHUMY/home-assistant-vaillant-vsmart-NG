"""Home Assistant diagnostics for the read-only field inventory."""

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    """Return only the selected field metadata for the requested entry."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None or coordinator.data is None:
        return {"field_inventory": {}}
    return {"field_inventory": coordinator.data.client.inventory()}
