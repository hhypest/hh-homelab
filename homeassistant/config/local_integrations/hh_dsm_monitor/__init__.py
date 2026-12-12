"""Убираем устаревшие действия питания DSM из реестра Home Assistant."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

DOMAIN = "hh_dsm_monitor"
CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Зависимость в manifest.json гарантирует запуск после synology_dsm."""
    for action in ("reboot", "shutdown"):
        if hass.services.has_service("synology_dsm", action):
            hass.services.async_remove("synology_dsm", action)
    return True
