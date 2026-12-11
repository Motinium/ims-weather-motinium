import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.sensor import (
    SensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_MODE,
    CONF_MONITORED_CONDITIONS,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_CITY,
    CONF_IMAGES_PATH,
    CONF_LANGUAGE,
    CONF_UPDATE_INTERVAL,
    DEFAULT_LANGUAGE,
    DEFAULT_NAME,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    ENTRY_NAME,
    ENTRY_WEATHER_COORDINATOR,
    FORECAST_MODE_HOURLY,
    IMS_PLATFORM,
    IMS_PLATFORMS,
    PLATFORMS,
    UPDATE_LISTENER,
)
from .weather_update_coordinator import WeatherUpdateCoordinator

CONF_FORECAST = "forecast"
CONF_HOURLY_FORECAST = "hourly_forecast"

_LOGGER = logging.getLogger(__name__)
ATTRIBUTION = "Powered by IMS Weather"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up IMS Weather as config entry."""
    name = _get_config_value(entry, CONF_NAME, DEFAULT_NAME)
    city = _get_config_value(entry, CONF_CITY)
    forecast_mode = _get_config_value(entry, CONF_MODE, FORECAST_MODE_HOURLY)
    images_path = _get_config_value(entry, CONF_IMAGES_PATH)
    language = _get_config_value(entry, CONF_LANGUAGE, DEFAULT_LANGUAGE)
    ims_entity_platform = _get_config_value(entry, IMS_PLATFORM, [IMS_PLATFORMS[1]])
    # Never below a minute: the form accepts any integer, and a zero or
    # negative interval would have the coordinator polling IMS back to back.
    ims_scan_int = max(
        1, _get_config_value(entry, CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
    )
    conditions = _get_config_value(entry, CONF_MONITORED_CONDITIONS)

    # Extract list of int from forecast days/ hours string if present
    # _LOGGER.warning('forecast_days_type: ' + str(type(forecast_days)))
    is_legacy_city = False
    if isinstance(city, int | str):
        is_legacy_city = True

    city_id = city if is_legacy_city else city["lid"]

    hass.data.setdefault(DOMAIN, {})

    # A fresh coordinator for every setup, bound to this entry. Home Assistant
    # shuts a coordinator down when its entry unloads or fails to set up, so
    # the per-location cache these used to be kept in handed later setups a
    # dead one: after IMS was unreachable at setup the retries never loaded,
    # even once IMS was back, and an entry added again in its place failed
    # with "called when config entry state is NOT_LOADED".
    weather_coordinator = WeatherUpdateCoordinator(
        city_id,
        language,
        timedelta(minutes=ims_scan_int),
        hass,
        monitored_conditions=conditions,
        config_entry=entry,
    )
    await weather_coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = {
        ENTRY_NAME: name,
        ENTRY_WEATHER_COORDINATOR: weather_coordinator,
        CONF_CITY: city,
        CONF_LANGUAGE: language,
        CONF_MODE: forecast_mode,
        CONF_IMAGES_PATH: images_path,
        CONF_UPDATE_INTERVAL: ims_scan_int,
        IMS_PLATFORM: ims_entity_platform,
        CONF_MONITORED_CONDITIONS: conditions,
    }

    platforms = _platforms_from_selection(ims_entity_platform)

    await hass.config_entries.async_forward_entry_setups(entry, platforms)

    update_listener = entry.add_update_listener(async_update_options)
    hass.data[DOMAIN][entry.entry_id][UPDATE_LISTENER] = update_listener

    # Register the debug service
    async def handle_debug_get_coordinator_data(call) -> None:
        # Every loaded entry, looked up when called: the service is registered
        # once, and a coordinator captured here would be the first entry's
        # forever, including after that entry was reloaded or removed.
        for entry_data in hass.data.get(DOMAIN, {}).values():
            data = entry_data[ENTRY_WEATHER_COORDINATOR].data
            _LOGGER.info("Coordinator data: %s", data)
            hass.bus.async_fire("custom_component_debug_event", {"data": data})

    if not hass.services.has_service(DOMAIN, "debug_get_coordinator_data"):
        hass.services.async_register(
            DOMAIN, "debug_get_coordinator_data", handle_debug_get_coordinator_data
        )
    return True


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update options."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    ims_entity_prevplatform = entry_data[IMS_PLATFORM]

    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, _platforms_from_selection(ims_entity_prevplatform)
    )

    _LOGGER.info(f"Unloading IMS Weather. Successful: {unload_ok}")

    if unload_ok:
        update_listener = entry_data[UPDATE_LISTENER]
        update_listener()

        hass.data[DOMAIN].pop(entry.entry_id)

        has_other_entries = any(
            config_entry.entry_id != entry.entry_id
            for config_entry in hass.config_entries.async_entries(DOMAIN)
        )
        if not has_other_entries and hass.services.has_service(
            DOMAIN, "debug_get_coordinator_data"
        ):
            hass.services.async_remove(DOMAIN, "debug_get_coordinator_data")

    return unload_ok


def _get_config_value(config_entry: ConfigEntry, key: str, default=None) -> Any:
    """Read a setting: the options first, then the original entry data.

    The fall-through to ``data`` matters. The digest page of the options flow
    saves only its own keys, so on an entry whose main settings were never
    edited the options held thresholds and nothing else. Stopping at the
    options then returned no city, and setup crashed on it.
    """
    for source in (config_entry.options, config_entry.data):
        val = source.get(key)
        if val is not None:
            return val
    _LOGGER.debug("Key %s is not set in the config entry; using the default", key)
    return default


def service_device_info(config_entry: ConfigEntry | None) -> DeviceInfo | None:
    """The device every entity of one entry hangs off, or None without an entry.

    IMS is a forecast for a place, not hardware, so the device is a service:
    Home Assistant then lists the entry's entities on one page and lets them
    be given an area together. It is named after the entry, so two locations
    stay apart.
    """
    if config_entry is None:
        return None
    return DeviceInfo(
        identifiers={(DOMAIN, config_entry.entry_id)},
        name=_get_config_value(config_entry, CONF_NAME, DEFAULT_NAME),
        manufacturer="Israel Meteorological Service",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://ims.gov.il",
    )


def _platforms_from_selection(ims_entity_platform: list[str] | None) -> list:
    """Convert config selection to platform list."""
    if not ims_entity_platform:
        return [PLATFORMS[1]]

    # If both platforms
    if (IMS_PLATFORMS[0] in ims_entity_platform) and (
        IMS_PLATFORMS[1] in ims_entity_platform
    ):
        return PLATFORMS
    # If only sensor
    if IMS_PLATFORMS[0] in ims_entity_platform:
        return [PLATFORMS[0], PLATFORMS[2]]
    # If only weather
    if IMS_PLATFORMS[1] in ims_entity_platform:
        return [PLATFORMS[1]]

    return [PLATFORMS[1]]


def _filter_domain_configs(elements, domain):
    return list(filter(lambda elem: elem["platform"] == domain, elements))


@dataclass(kw_only=True, frozen=True)
class ImsSensorEntityDescription(SensorEntityDescription):
    """Describes IMS Weather sensor entity."""

    field_name: str | None = None
    forecast_mode: str | None = None


class ImsEntity(CoordinatorEntity[WeatherUpdateCoordinator]):
    """Define a generic Ims entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WeatherUpdateCoordinator,
        description: ImsSensorEntityDescription,
    ) -> None:
        """Initialize."""
        super().__init__(coordinator)

        self._attr_extra_state_attributes: dict[str, Any] = {}
        self._attr_device_info = service_device_info(coordinator.config_entry)
        self._attr_unique_id = (
            f"{description.key}_{coordinator.city}_{coordinator.language}"
        )

        if isinstance(self, BinarySensorEntity):
            self.entity_id = f"binary_sensor.{description.key}"
        else:
            self.entity_id = f"sensor.{description.key}"
        self._attr_translation_key = f"{description.key}_{coordinator.language}"
        self.entity_description = description

    @callback
    def _handle_coordinator_update(self) -> None:
        """Respond to a DataUpdateCoordinator update."""
        self._update_from_latest_data()
        self.async_write_ha_state()

    @callback
    def _update_from_latest_data(self) -> None:
        """Update the entity from the latest data."""
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        self._update_from_latest_data()
