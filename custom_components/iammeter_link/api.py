"""IAMMETER Cloud API helpers."""

import logging
from http import HTTPStatus

import aiohttp

from .const import IAMMETER_CLOUD_API_BASE_URL

_LOGGER = logging.getLogger(__name__)


class IAMMETERApiError(Exception):
    """Raised when IAMMETER Cloud returns an error."""


def _value(response, *keys):
    """Return the first matching response value using common casing variants."""
    if not isinstance(response, dict):
        return None

    for key in keys:
        if key in response:
            return response[key]
    return None


def _response_message(payload, fallback):
    """Return a useful API error message."""
    if isinstance(payload, dict):
        message = _value(payload, "message", "Message", "error", "Error")
        if message:
            return str(message)

        data = _value(payload, "data", "Data")
        if isinstance(data, dict):
            nested_message = _value(
                data,
                "errorMsg",
                "ErrorMsg",
                "message",
                "Message",
                "error",
                "Error",
            )
            if nested_message:
                return str(nested_message)

    if isinstance(payload, str) and payload.strip():
        return payload.strip()
    if fallback:
        return fallback
    return "Request failed"


def _successful_is_false(payload):
    """Return true when a response envelope explicitly marks failure."""
    successful = _value(payload, "successful", "Successful", "success", "Success")
    return successful is False or str(successful).lower() == "false"


def _redact(value):
    """Redact sensitive data before logging API payloads."""
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            if key.lower() in {"password", "token", "refreshtoken"}:
                redacted[key] = "***"
            else:
                redacted[key] = _redact(item)
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


async def _request(session, method, path, token=None, json=None):
    """Make a request to IAMMETER Cloud and validate the common envelope."""
    headers = {}
    if token:
        headers["token"] = token

    url = f"{IAMMETER_CLOUD_API_BASE_URL}{path}"
    _LOGGER.info(
        "IAMMETER API request: %s %s json=%s token=%s",
        method,
        path,
        _redact(json),
        "yes" if token else "no",
    )
    try:
        async with session.request(method, url, headers=headers, json=json) as response:
            try:
                payload = await response.json(content_type=None)
                response_text = ""
            except ValueError:
                payload = None
                response_text = await response.text()

            if response.status != HTTPStatus.OK:
                message = _response_message(response_text or payload, "")
                _LOGGER.warning(
                    "IAMMETER API failed: %s %s status=%s response=%s",
                    method,
                    path,
                    response.status,
                    _redact(payload) if payload is not None else response_text,
                )
                if message:
                    raise IAMMETERApiError(f"HTTP {response.status}: {message}")
                raise IAMMETERApiError(f"HTTP {response.status}")
    except (aiohttp.ClientError, TimeoutError) as exc:
        _LOGGER.warning("IAMMETER API connection error: %s %s error=%s", method, path, exc)
        raise IAMMETERApiError(str(exc)) from exc

    _LOGGER.info(
        "IAMMETER API response: %s %s status=200 response=%s",
        method,
        path,
        _redact(payload),
    )
    if _successful_is_false(payload):
        message = _response_message(payload, "Request failed")
        _LOGGER.warning(
            "IAMMETER API returned unsuccessful response: %s %s message=%s response=%s",
            method,
            path,
            message,
            _redact(payload),
        )
        raise IAMMETERApiError(message)

    return payload


def _response_data(response):
    """Return response data using common casing variants."""
    return _value(response, "data", "Data")


async def async_login(session, username, password):
    """Authenticate with IAMMETER Cloud."""
    response = await _request(
        session,
        "POST",
        "/user/login",
        json={"userName": username, "password": password},
    )
    return _response_data(response) or {}


async def async_list_virtual_sn(session, token):
    """Return virtual SNs owned by the current account."""
    response = await _request(session, "GET", "/virtual-sn/list", token=token)
    return _response_data(response) or []


async def async_apply_virtual_sn(session, token, name="Home Assistant"):
    """Apply for an HA Link virtual SN, or return an existing one."""
    response = await _request(
        session,
        "POST",
        "/virtual-sn/apply",
        token=token,
        json={"name": name, "source": "HA_LINK"},
    )
    return _response_data(response) or {}


async def async_list_sites(session, token):
    """Return place/site options for the current account."""
    response = await _request(session, "GET", "/user/sitelist", token=token)
    return _response_data(response) or []


async def async_create_site(
    session,
    token,
    sn,
    name="Home Assistant",
    country_id="227",
    time_zone="0",
    time_zone_name=None,
):
    """Create a new site and bind the virtual SN to it."""
    payload = {
        "Id": 0,
        "Name": name,
        "SN": sn,
        "CountryId": str(country_id),
        "TimeZone": str(time_zone),
    }
    if time_zone_name:
        payload["TimeZoneName"] = time_zone_name

    response = await _request(
        session,
        "POST",
        "/site/save",
        token=token,
        json=payload,
    )
    return _response_data(response) or {}


async def async_bind_virtual_sn_to_site(session, token, sn, place_id, name=None):
    """Bind a virtual SN to an existing site."""
    response = await _request(
        session,
        "POST",
        "/inverter/save",
        token=token,
        json={
            "Id": "0",
            "GatewayId": place_id,
            "ShortName": sn,
            "Name": name or sn,
        },
    )
    return _response_data(response) or {}


async def async_save_phase_use_types(session, token, sn, phases):
    """Save phase use types for a virtual SN."""
    response = await _request(
        session,
        "POST",
        "/inverter/phases",
        token=token,
        json={"SN": sn, "phases": phases},
    )
    return _response_data(response) or {}


def _phase_count_from_values(values):
    """Infer phase count from the latest meter data values."""
    if not isinstance(values, list) or not values:
        return None

    if all(isinstance(item, list) for item in values):
        return max(1, min(3, len(values)))

    if len(values) >= 5:
        return 1

    return None


async def async_get_upload_phase_count(session, token, sn):
    """Return uploaded phase count for a virtual SN, or None when no data exists."""
    response = await _request(session, "GET", f"/site/meterdata/{sn}", token=token)
    data = _response_data(response) or {}

    if "Data" in data:
        return 1
    if isinstance(data.get("Datas"), list):
        return max(1, min(3, len(data["Datas"])))

    return _phase_count_from_values(_value(data, "values", "Values"))
