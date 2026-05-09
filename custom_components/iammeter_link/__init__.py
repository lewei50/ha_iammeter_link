"""Integration for IAMMETER-Link."""

import asyncio
import logging
from http import HTTPStatus

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_DEVICE_SN,
    CONF_PHASE_COUNT,
    DOMAIN,
    IAMMETER_API_URL,
    PHASE_DATA_FIELDS,
    PHASE_SOC_FIELD,
    SINGLE_PHASE_SENSORS,
    THREE_PHASE_SENSORS,
    UNUSED_SENSOR_VALUE,
    UPLOAD_VERSION,
)

_LOGGER = logging.getLogger(__name__)
SEND_INTERVAL_SECONDS = 60
MIN_SEND_INTERVAL_SECONDS = 10


async def async_setup(hass: HomeAssistant, config: dict):
    """Set up IAMMETER-Link component."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up component from UI configuration."""
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault(entry.entry_id, {})

    device_sn = _config_value(entry, CONF_DEVICE_SN, "IAMMETER-Link")
    hass.config_entries.async_update_entry(entry, title=device_sn)

    await _start_sending_data(hass, entry)

    entry.async_on_unload(entry.add_update_listener(update_listener))
    entry.async_on_unload(lambda: _cancel_sending_task(hass, entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Unload IAMMETER-Link entry."""
    _cancel_sending_task(hass, entry)
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True


async def update_listener(hass: HomeAssistant, entry: ConfigEntry):
    """Re-apply settings when user updates configuration."""
    await _start_sending_data(hass, entry)


def _cancel_sending_task(hass, entry):
    """Cancel the current upload task for an entry."""
    entry_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    task = entry_data.pop("task", None)
    if task:
        task.cancel()


async def _start_sending_data(hass: HomeAssistant, entry: ConfigEntry):
    """Start or restart the data sending task."""
    _cancel_sending_task(hass, entry)
    entry_data = hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})
    session = async_get_clientsession(hass)

    async def send_data_to_iammeter():
        """Periodically get Home Assistant sensor data and send to IAMMETER Cloud."""
        send_interval = SEND_INTERVAL_SECONDS

        while True:
            try:
                sensor_data = _build_sensor_payload(hass, entry)
                async with session.post(IAMMETER_API_URL, json=sensor_data) as response:
                    try:
                        response_data = await response.json(content_type=None)
                    except ValueError:
                        response_data = {"raw": await response.text()}

                    if response.status == HTTPStatus.OK:
                        send_interval = _upload_interval(response_data, send_interval)
                        _LOGGER.info(
                            "Data successfully sent to IAMMETER Cloud: %s, "
                            "next interval: %s seconds",
                            sensor_data,
                            send_interval,
                        )
                    else:
                        _LOGGER.error(
                            "Send failed, status code: %d, data: %s, response: %s",
                            response.status,
                            sensor_data,
                            response_data,
                        )
            except ValueError as exc:
                _LOGGER.warning("Invalid sensor data detected, skipping upload: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _LOGGER.error("Error sending data: %s", exc)

            await asyncio.sleep(send_interval)

    entry_data["task"] = hass.loop.create_task(send_data_to_iammeter())


def _config_value(entry, key, default=None):
    """Return option value first, then entry data, then default."""
    return entry.options.get(key, entry.data.get(key, default))


def _phase_field_key(index, field):
    """Return the normalized config key for a phase data field."""
    return f"phase_{index}_{field}"


def _upload_interval(response_data, current_interval):
    """Return the next upload interval from the server response."""
    if not isinstance(response_data, dict):
        return SEND_INTERVAL_SECONDS

    data = response_data.get("data") or response_data.get("Data") or {}
    if not isinstance(data, dict) or "interval" not in data:
        return SEND_INTERVAL_SECONDS

    try:
        interval = int(data["interval"])
    except (TypeError, ValueError):
        _LOGGER.warning("Ignoring invalid IAMMETER upload interval: %s", data["interval"])
        return current_interval

    if interval < MIN_SEND_INTERVAL_SECONDS:
        _LOGGER.warning("Ignoring too-small IAMMETER upload interval: %s", interval)
        return current_interval

    if interval != current_interval:
        _LOGGER.info("IAMMETER upload interval changed to %s seconds", interval)

    return interval


def _is_unused(value):
    """Return true when a configured sensor field should be uploaded as 0."""
    return value in (None, "", 0, "0", UNUSED_SENSOR_VALUE)


def _read_number(hass, sensor_id):
    """Read a numeric value from a constant value or Home Assistant entity."""
    if _is_unused(sensor_id):
        return 0.0

    if isinstance(sensor_id, (int, float)):
        return float(sensor_id)

    if isinstance(sensor_id, str):
        try:
            return float(sensor_id)
        except ValueError:
            pass

        state = hass.states.get(sensor_id)
        if state and state.state not in (None, "unknown", "unavailable"):
            return float(state.state)

    raise ValueError(f"Unable to read {sensor_id}")


def _build_sensor_payload(hass, entry):
    """Build the IAMMETER upload payload from current Home Assistant states."""
    if CONF_PHASE_COUNT in entry.data or CONF_PHASE_COUNT in entry.options:
        return _build_phase_payload(hass, entry)

    return _build_legacy_payload(hass, entry)


def _build_phase_payload(hass, entry):
    """Build the new HA_LINK1.01 payload."""
    device_sn = _config_value(entry, CONF_DEVICE_SN)
    if not device_sn:
        raise ValueError("Missing virtual SN")

    phase_count = int(_config_value(entry, CONF_PHASE_COUNT, 1))
    phase_count = max(1, min(3, phase_count))
    phase_data = []
    soc_values = []
    has_soc = False

    for index in range(phase_count):
        phase_values = [
            _read_number(hass, _config_value(entry, _phase_field_key(index, field)))
            for field in PHASE_DATA_FIELDS
        ]
        phase_data.append(phase_values)

        soc_sensor = _config_value(entry, _phase_field_key(index, PHASE_SOC_FIELD))
        if _is_unused(soc_sensor):
            soc_values.append(None)
        else:
            soc_values.append(_read_number(hass, soc_sensor))
            has_soc = True

    payload = {
        "method": "uploadsn",
        "version": UPLOAD_VERSION,
        "SN": device_sn,
    }

    if phase_count == 1:
        payload["Data"] = phase_data[0]
    else:
        payload["Datas"] = phase_data

    if has_soc:
        payload["EA"] = {"SOC": soc_values}

    return payload


def _build_legacy_payload(hass, entry):
    """Build a payload for existing entries created by older versions."""
    device_sn = _config_value(entry, CONF_DEVICE_SN)
    meter_type = _config_value(entry, "meter_type", "single")
    if not device_sn:
        raise ValueError("Missing virtual SN")

    payload = {
        "method": "uploadsn",
        "version": UPLOAD_VERSION,
        "SN": device_sn,
    }

    if meter_type == "single":
        payload["Data"] = [
            _read_number(hass, _config_value(entry, sensor))
            for sensor in SINGLE_PHASE_SENSORS
        ]
        return payload

    payload["Datas"] = [
        [_read_number(hass, _config_value(entry, sensor)) for sensor in sensors]
        for sensors in THREE_PHASE_SENSORS.values()
    ]
    return payload
