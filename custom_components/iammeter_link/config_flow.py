"""Config flow for IAMMETER-Link integration."""

import logging
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    IAMMETERApiError,
    async_apply_virtual_sn,
    async_bind_virtual_sn_to_site,
    async_create_site,
    async_get_upload_phase_count,
    async_list_sites,
    async_list_virtual_sn,
    async_login,
    async_save_phase_use_types,
)
from .const import (
    CONF_DEVICE_SN,
    CONF_PHASE_COUNT,
    CONF_PLACE_ID,
    CONF_PLACE_NAME,
    CONF_TOKEN,
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
    IAMMETER_REGISTER_URL,
    PHASE_DATA_FIELDS,
    PHASE_SOC_FIELD,
    PHASE_USE_TYPES,
    UNUSED_SENSOR_VALUE,
    USE_TYPE_AC_STORAGE,
    USE_TYPE_GRID,
    USE_TYPE_INVERTER,
    USE_TYPE_LOAD,
)

_LOGGER = logging.getLogger(__name__)

APPLY_NEW_SN = "__apply_new_sn__"
PLACE_ACTION_CREATE = "create"
PLACE_ACTION_EXISTING = "existing"

ENERGY_INPUTS_BY_USE_TYPE = {
    USE_TYPE_GRID: (
        ("grid_import_energy", "import_energy"),
        ("grid_feedin_energy", "export_energy"),
    ),
    USE_TYPE_INVERTER: (("inverter_generation_energy", "import_energy"),),
    USE_TYPE_LOAD: (("load_consumption_energy", "import_energy"),),
    USE_TYPE_AC_STORAGE: (
        ("storage_charge_energy", "import_energy"),
        ("storage_discharge_energy", "export_energy"),
    ),
}


def _phase_use_type_key(index):
    """Return the config key for a phase use type."""
    return f"phase_{index}_use_type"


def _phase_field_key(index, field):
    """Return the normalized config key for a phase data field."""
    return f"phase_{index}_{field}"


def _phase_energy_input_key(index, field):
    """Return the UI key for a use-type-specific energy field."""
    return f"phase_{index}_{field}"


def _sensor_entity_selector():
    """Return an entity picker limited to sensor entities."""
    return selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))


def _password_selector():
    """Return a password input selector."""
    text_selector_type = getattr(selector, "TextSelectorType", None)
    if text_selector_type is not None:
        return selector.TextSelector(
            selector.TextSelectorConfig(type=text_selector_type.PASSWORD)
        )

    return selector.TextSelector(selector.TextSelectorConfig(type="password"))


def _existing_sensor_entity(hass, entity_id):
    """Return true when the value can be pre-selected in the entity picker."""
    return (
        isinstance(entity_id, str)
        and entity_id.startswith("sensor.")
        and hass.states.get(entity_id) is not None
    )


def _add_sensor_field(schema, hass, key, default_value):
    """Add a sensor selector field with a safe default when possible."""
    if _existing_sensor_entity(hass, default_value):
        schema[vol.Optional(key, default=default_value)] = _sensor_entity_selector()
    else:
        schema[vol.Optional(key)] = _sensor_entity_selector()


def _phase_use_types_from_virtual_sn(virtual_sn):
    """Extract phase use type defaults from the virtual SN response."""
    phase_use_types = {}
    for phase in virtual_sn.get("phaseUseTypes") or []:
        try:
            index = int(phase.get("index"))
            use_type = int(phase.get("useType"))
        except (TypeError, ValueError):
            continue
        if use_type in PHASE_USE_TYPES:
            phase_use_types[index] = use_type
    return phase_use_types


def _phase_count_from_use_types(phase_use_types):
    """Return a valid default phase count from saved use types."""
    if not phase_use_types:
        return 1
    return max(1, min(3, max(phase_use_types) + 1))


def _valid_phase_count(value):
    """Return a valid phase count."""
    try:
        return max(1, min(3, int(value)))
    except (TypeError, ValueError):
        return 1


def _valid_use_type(value):
    """Return a valid phase use type."""
    try:
        use_type = int(value)
    except (TypeError, ValueError):
        return USE_TYPE_GRID
    if use_type not in PHASE_USE_TYPES:
        return USE_TYPE_GRID
    return use_type


def _place_id(value):
    """Normalize place id values returned by IAMMETER Cloud."""
    if value in (None, "", 0, "0"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _sn_label(virtual_sn):
    """Build a human-readable virtual SN label."""
    sn = virtual_sn.get("sn") or virtual_sn.get("SN") or ""
    name = virtual_sn.get("name") or "Virtual SN"
    place_name = virtual_sn.get("placeName")
    if place_name:
        return f"{sn} - {name} ({place_name})"
    return f"{sn} - {name} (not bound)"


def _site_label(site):
    """Build a human-readable site label."""
    site_id = site.get("id") or site.get("Id")
    name = site.get("name") or site.get("Name") or f"Site {site_id}"
    return f"{name} ({site_id})"


def _timezone_value(hass):
    """Return IAMMETER TimeZone value from the Home Assistant time zone."""
    time_zone_name = getattr(hass.config, "time_zone", None)
    try:
        tzinfo = ZoneInfo(time_zone_name) if time_zone_name else None
    except ZoneInfoNotFoundError:
        tzinfo = None

    now = datetime.now(tzinfo).astimezone(tzinfo) if tzinfo else datetime.now().astimezone()
    utc_offset = now.utcoffset()
    if utc_offset is None:
        return "0"

    hours = utc_offset.total_seconds() / 3600
    if hours.is_integer():
        return str(int(hours))

    return f"{hours:.2f}".rstrip("0").rstrip(".")


def _timezone_name(hass):
    """Return the Home Assistant time zone name for IAMMETER Cloud."""
    return getattr(hass.config, "time_zone", None)


def _phase_count_options(locked_phase_count=None):
    """Return phase count options, limited when cloud history locks the count."""
    options = {1: "1 phase", 2: "2 phases", 3: "3 phases"}
    if locked_phase_count:
        return {locked_phase_count: options[locked_phase_count]}
    return options


def _phase_count_notice(locked_phase_count=None):
    """Return a user-facing notice when phase count cannot be changed."""
    if not locked_phase_count:
        return ""
    label = _phase_count_options(locked_phase_count)[locked_phase_count]
    return (
        f"This Virtual SN already has uploaded data, so the phase count is "
        f"locked to {label}."
    )


def _description_placeholders(cloud_error="", locked_phase_count=None):
    """Return placeholders used by config and options flow translations."""
    return {
        "register_url": IAMMETER_REGISTER_URL,
        "cloud_error": (
            f"IAMMETER Cloud returned: {cloud_error}" if cloud_error else ""
        ),
        "phase_count_notice": _phase_count_notice(locked_phase_count),
    }


def _set_cloud_error(errors, placeholders, error):
    """Display the original IAMMETER Cloud error message in the form."""
    errors["base"] = "cannot_connect"
    placeholders["cloud_error"] = f"IAMMETER Cloud returned: {error}"


async def _async_uploaded_phase_count(hass, token, sn):
    """Return the uploaded phase count when Cloud has existing data."""
    if not token or not sn:
        return None

    session = async_get_clientsession(hass)
    try:
        phase_count = await async_get_upload_phase_count(session, token, sn)
    except IAMMETERApiError as err:
        _LOGGER.debug(
            "Unable to detect uploaded phase count for SN %s: %s",
            sn,
            err,
        )
        return None

    _LOGGER.info("Detected uploaded phase count for SN %s: %s", sn, phase_count)
    return phase_count


def _build_data_schema(hass, phase_count, phase_use_types, configured_values=None):
    """Build the data item selection schema."""
    configured_values = configured_values or {}
    schema = {}

    for index in range(phase_count):
        use_type = phase_use_types.get(index, USE_TYPE_GRID)
        for field in ("voltage", "current", "power"):
            key = _phase_field_key(index, field)
            _add_sensor_field(schema, hass, key, configured_values.get(key))

        for input_field, normalized_field in ENERGY_INPUTS_BY_USE_TYPE[use_type]:
            input_key = _phase_energy_input_key(index, input_field)
            default_key = _phase_field_key(index, normalized_field)
            _add_sensor_field(schema, hass, input_key, configured_values.get(default_key))

        if use_type == USE_TYPE_AC_STORAGE:
            soc_key = _phase_field_key(index, PHASE_SOC_FIELD)
            _add_sensor_field(schema, hass, soc_key, configured_values.get(soc_key))

    return vol.Schema(schema)


def _build_data_config(user_input, phase_count, phase_use_types):
    """Normalize selected data item fields for storage and upload."""
    data = {CONF_PHASE_COUNT: phase_count}

    for index in range(phase_count):
        use_type = phase_use_types.get(index, USE_TYPE_GRID)
        data[_phase_use_type_key(index)] = use_type

        for field in (*PHASE_DATA_FIELDS, PHASE_SOC_FIELD):
            data[_phase_field_key(index, field)] = UNUSED_SENSOR_VALUE

        for field in ("voltage", "current", "power"):
            key = _phase_field_key(index, field)
            data[key] = user_input.get(key) or UNUSED_SENSOR_VALUE

        for input_field, normalized_field in ENERGY_INPUTS_BY_USE_TYPE[use_type]:
            input_key = _phase_energy_input_key(index, input_field)
            data[_phase_field_key(index, normalized_field)] = (
                user_input.get(input_key) or UNUSED_SENSOR_VALUE
            )

        if use_type == USE_TYPE_AC_STORAGE:
            soc_key = _phase_field_key(index, PHASE_SOC_FIELD)
            data[soc_key] = user_input.get(soc_key) or UNUSED_SENSOR_VALUE

    return data


def _configured_phase_data(entry):
    """Return stored phase-related configuration from entry data and options."""
    data = {}
    for key, value in entry.data.items():
        if key.startswith("phase_") or key == CONF_PHASE_COUNT:
            data[key] = value
    for key, value in entry.options.items():
        if key.startswith("phase_") or key == CONF_PHASE_COUNT:
            data[key] = value
    return data


class IAMMETERConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """IAMMETER config flow handler."""

    def __init__(self):
        self._username = None
        self._token = None
        self._user_id = None
        self._virtual_sns = []
        self._sites = []
        self._selected_virtual_sn = {}
        self._sn = None
        self._place_id = None
        self._place_name = None
        self._phase_count = 1
        self._phase_use_types = {}
        self._locked_phase_count = None

    async def async_step_user(self, user_input=None):
        """Step 1: Sign in with IAMMETER credentials."""
        errors = {}
        placeholders = _description_placeholders()

        if user_input is not None:
            session = async_get_clientsession(self.hass)
            try:
                login_data = await async_login(
                    session, user_input[CONF_USERNAME], user_input["password"]
                )
            except IAMMETERApiError as err:
                _set_cloud_error(errors, placeholders, err)
            except KeyError:
                errors["base"] = "invalid_auth"
            else:
                if not login_data.get(CONF_TOKEN):
                    errors["base"] = "invalid_auth"
                else:
                    try:
                        self._virtual_sns = await async_list_virtual_sn(
                            session, login_data[CONF_TOKEN]
                        )
                    except IAMMETERApiError as err:
                        _set_cloud_error(errors, placeholders, err)
                    else:
                        self._username = user_input[CONF_USERNAME]
                        self._token = login_data[CONF_TOKEN]
                        self._user_id = login_data.get("id")
                        return await self.async_step_virtual_sn()


        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): str,
                    vol.Required("password"): _password_selector(),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_virtual_sn(self, user_input=None):
        """Step 2: Select an existing virtual SN or apply for one."""
        errors = {}
        placeholders = _description_placeholders()
        sn_options = {
            virtual_sn.get("sn") or virtual_sn.get("SN"): _sn_label(virtual_sn)
            for virtual_sn in self._virtual_sns
            if virtual_sn.get("sn") or virtual_sn.get("SN")
        }
        sn_options[APPLY_NEW_SN] = "Apply for a new Virtual SN"

        if user_input is not None:
            choice = user_input["virtual_sn_choice"]
            session = async_get_clientsession(self.hass)
            applied_new_sn = choice == APPLY_NEW_SN

            try:
                if applied_new_sn:
                    virtual_sn = await async_apply_virtual_sn(session, self._token)
                else:
                    virtual_sn = next(
                        item
                        for item in self._virtual_sns
                        if (item.get("sn") or item.get("SN")) == choice
                    )
            except IAMMETERApiError as err:
                _set_cloud_error(errors, placeholders, err)
            except StopIteration:
                _set_cloud_error(
                    errors, placeholders, "The selected Virtual SN was not found."
                )
            else:
                self._selected_virtual_sn = virtual_sn
                self._sn = virtual_sn.get("sn") or virtual_sn.get("SN")
                _LOGGER.info(
                    "Selected IAMMETER Virtual SN: choice=%s sn=%s placeId=%s "
                    "phaseUseTypes=%s raw=%s",
                    "apply" if applied_new_sn else "existing",
                    self._sn,
                    virtual_sn.get("placeId") or virtual_sn.get(CONF_PLACE_ID),
                    virtual_sn.get("phaseUseTypes"),
                    virtual_sn,
                )
                if not self._sn:
                    _set_cloud_error(
                        errors,
                        placeholders,
                        "IAMMETER Cloud did not return a Virtual SN.",
                    )
                    return self.async_show_form(
                        step_id="virtual_sn",
                        data_schema=vol.Schema(
                            {
                                vol.Required("virtual_sn_choice"): vol.In(
                                    sn_options
                                )
                            }
                        ),
                        errors=errors,
                        description_placeholders=placeholders,
                    )
                await self.async_set_unique_id(self._sn)
                self._abort_if_unique_id_configured()

                if applied_new_sn:
                    self._phase_use_types = {}
                    self._phase_count = 1
                else:
                    self._phase_use_types = _phase_use_types_from_virtual_sn(virtual_sn)
                    self._phase_count = _phase_count_from_use_types(
                        self._phase_use_types
                    )
                self._place_id = _place_id(
                    virtual_sn.get("placeId") or virtual_sn.get(CONF_PLACE_ID)
                )
                self._place_name = virtual_sn.get("placeName") or virtual_sn.get(
                    CONF_PLACE_NAME
                )
                self._locked_phase_count = None
                if self._place_id is not None and not applied_new_sn:
                    self._locked_phase_count = await _async_uploaded_phase_count(
                        self.hass, self._token, self._sn
                    )
                    if self._locked_phase_count:
                        self._phase_count = self._locked_phase_count
                elif applied_new_sn:
                    _LOGGER.info(
                        "Apply Virtual SN path ignores saved phaseUseTypes/history "
                        "so the user can choose phase count: sn=%s placeId=%s",
                        self._sn,
                        self._place_id,
                    )

                if self._place_id is not None:
                    return await self.async_step_phase_count()
                return await self.async_step_place()

        return self.async_show_form(
            step_id="virtual_sn",
            data_schema=vol.Schema(
                {vol.Required("virtual_sn_choice"): vol.In(sn_options)}
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_place(self, user_input=None):
        """Step 3: Bind an unbound virtual SN to a site."""
        errors = {}
        placeholders = _description_placeholders()
        place_options = {
            PLACE_ACTION_CREATE: "Automatically create a new place",
            PLACE_ACTION_EXISTING: "Add to an existing place",
        }

        if user_input is not None:
            session = async_get_clientsession(self.hass)
            if user_input["place_action"] == PLACE_ACTION_CREATE:
                try:
                    site_data = await async_create_site(
                        session,
                        self._token,
                        self._sn,
                        country_id="227",
                        time_zone=_timezone_value(self.hass),
                        time_zone_name=_timezone_name(self.hass),
                    )
                except IAMMETERApiError as err:
                    _set_cloud_error(errors, placeholders, err)
                else:
                    _LOGGER.info(
                        "Created IAMMETER place for Virtual SN %s: %s",
                        self._sn,
                        site_data,
                    )
                    self._place_id = _place_id(
                        site_data.get("placeId")
                        or site_data.get(CONF_PLACE_ID)
                        or site_data.get("id")
                        or site_data.get("Id")
                    )
                    self._place_name = (
                        site_data.get("placeName")
                        or site_data.get(CONF_PLACE_NAME)
                        or site_data.get("Name")
                    )
                    return await self.async_step_phase_count()
            else:
                try:
                    self._sites = await async_list_sites(session, self._token)
                except IAMMETERApiError as err:
                    _set_cloud_error(errors, placeholders, err)
                else:
                    if not self._sites:
                        errors["base"] = "no_sites"
                    else:
                        return await self.async_step_existing_site()

        return self.async_show_form(
            step_id="place",
            data_schema=vol.Schema({vol.Required("place_action"): vol.In(place_options)}),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_existing_site(self, user_input=None):
        """Step 4: Select an existing site and bind the virtual SN to it."""
        errors = {}
        placeholders = _description_placeholders()
        site_options = {
            int(site.get("id") or site.get("Id")): _site_label(site)
            for site in self._sites
            if site.get("id") or site.get("Id")
        }

        if user_input is not None:
            self._place_id = int(user_input[CONF_PLACE_ID])
            session = async_get_clientsession(self.hass)
            try:
                await async_bind_virtual_sn_to_site(
                    session, self._token, self._sn, self._place_id
                )
            except IAMMETERApiError as err:
                _set_cloud_error(errors, placeholders, err)
            else:
                _LOGGER.info(
                    "Bound IAMMETER Virtual SN %s to existing place %s",
                    self._sn,
                    self._place_id,
                )
                selected_site = next(
                    (
                        site
                        for site in self._sites
                        if int(site.get("id") or site.get("Id")) == self._place_id
                    ),
                    {},
                )
                self._place_name = selected_site.get("name") or selected_site.get("Name")
                return await self.async_step_phase_count()

        return self.async_show_form(
            step_id="existing_site",
            data_schema=vol.Schema({vol.Required(CONF_PLACE_ID): vol.In(site_options)}),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_phase_count(self, user_input=None):
        """Step 5: Select how many phases will be uploaded."""
        if user_input is not None:
            if self._locked_phase_count:
                self._phase_count = self._locked_phase_count
            else:
                self._phase_count = _valid_phase_count(user_input[CONF_PHASE_COUNT])
            return await self.async_step_phase_use_types()

        return self.async_show_form(
            step_id="phase_count",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PHASE_COUNT, default=self._phase_count
                    ): vol.In(_phase_count_options(self._locked_phase_count))
                }
            ),
            description_placeholders=_description_placeholders(
                locked_phase_count=self._locked_phase_count
            ),
        )

    async def async_step_phase_use_types(self, user_input=None):
        """Step 6: Select each configured phase use type."""
        errors = {}
        placeholders = _description_placeholders()

        if user_input is not None:
            self._phase_use_types = {
                index: _valid_use_type(user_input[_phase_use_type_key(index)])
                for index in range(self._phase_count)
            }
            phases = [
                {"index": index, "useType": use_type}
                for index, use_type in self._phase_use_types.items()
            ]

            session = async_get_clientsession(self.hass)
            try:
                await async_save_phase_use_types(
                    session, self._token, self._sn, phases
                )
            except IAMMETERApiError as err:
                _set_cloud_error(errors, placeholders, err)
            else:
                _LOGGER.info(
                    "Saved IAMMETER phase use types for SN %s: %s",
                    self._sn,
                    phases,
                )
                return await self.async_step_data_config()

        schema = {
            vol.Required(
                _phase_use_type_key(index),
                default=self._phase_use_types.get(index, USE_TYPE_GRID),
            ): vol.In(PHASE_USE_TYPES)
            for index in range(self._phase_count)
        }
        return self.async_show_form(
            step_id="phase_use_types",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_data_config(self, user_input=None):
        """Step 7: Configure Home Assistant sensor entities."""
        if user_input is not None:
            entry_data = {
                CONF_USERNAME: self._username,
                CONF_TOKEN: self._token,
                CONF_USER_ID: self._user_id,
                CONF_DEVICE_SN: self._sn,
                CONF_PLACE_ID: self._place_id,
                CONF_PLACE_NAME: self._place_name,
            }
            entry_data.update(
                _build_data_config(
                    user_input, self._phase_count, self._phase_use_types
                )
            )

            return self.async_create_entry(title=self._sn, data=entry_data)

        return self.async_show_form(
            step_id="data_config",
            data_schema=_build_data_schema(
                self.hass, self._phase_count, self._phase_use_types
            ),
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: config_entries.ConfigEntry):
        """Return options flow handler."""
        return IAMMETEROptionsFlowHandler(entry)


class IAMMETEROptionsFlowHandler(config_entries.OptionsFlow):
    """IAMMETER options flow handler."""

    def __init__(self, entry: config_entries.ConfigEntry):
        self.entry = entry
        self._phase_count = _valid_phase_count(
            entry.options.get(CONF_PHASE_COUNT, entry.data.get(CONF_PHASE_COUNT, 1))
        )
        self._phase_use_types = {
            index: _valid_use_type(
                entry.options.get(
                    _phase_use_type_key(index),
                    entry.data.get(_phase_use_type_key(index), USE_TYPE_GRID),
                )
            )
            for index in range(self._phase_count)
        }
        self._locked_phase_count = None
        self._phase_count_lock_checked = False

    async def _async_detect_phase_count_lock(self):
        """Detect whether existing Cloud data locks the phase count."""
        if self._phase_count_lock_checked:
            return

        self._phase_count_lock_checked = True
        locked_phase_count = await _async_uploaded_phase_count(
            self.hass,
            self.entry.data.get(CONF_TOKEN),
            self.entry.data.get(CONF_DEVICE_SN),
        )
        if locked_phase_count:
            self._locked_phase_count = locked_phase_count
            self._phase_count = locked_phase_count

    async def async_step_init(self, user_input=None):
        """Options entry point: select how many phases will be uploaded."""
        await self._async_detect_phase_count_lock()

        if user_input is not None:
            if self._locked_phase_count:
                self._phase_count = self._locked_phase_count
            else:
                self._phase_count = _valid_phase_count(user_input[CONF_PHASE_COUNT])
            self._phase_use_types = {
                index: self._phase_use_types.get(index, USE_TYPE_GRID)
                for index in range(self._phase_count)
            }
            return await self.async_step_phase_use_types()

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PHASE_COUNT, default=self._phase_count
                    ): vol.In(_phase_count_options(self._locked_phase_count))
                }
            ),
            description_placeholders=_description_placeholders(
                locked_phase_count=self._locked_phase_count
            ),
        )

    async def async_step_phase_use_types(self, user_input=None):
        """Options step: select phase use types."""
        errors = {}
        placeholders = _description_placeholders()

        if user_input is not None:
            self._phase_use_types = {
                index: _valid_use_type(user_input[_phase_use_type_key(index)])
                for index in range(self._phase_count)
            }
            phases = [
                {"index": index, "useType": use_type}
                for index, use_type in self._phase_use_types.items()
            ]

            token = self.entry.data.get(CONF_TOKEN)
            sn = self.entry.data.get(CONF_DEVICE_SN)
            if token and sn:
                session = async_get_clientsession(self.hass)
                try:
                    await async_save_phase_use_types(session, token, sn, phases)
                except IAMMETERApiError as err:
                    _set_cloud_error(errors, placeholders, err)
                else:
                    _LOGGER.info(
                        "Updated IAMMETER phase use types for SN %s: %s",
                        sn,
                        phases,
                    )
                    return await self.async_step_data_config()
            else:
                return await self.async_step_data_config()

        schema = {
            vol.Required(
                _phase_use_type_key(index),
                default=self._phase_use_types.get(index, USE_TYPE_GRID),
            ): vol.In(PHASE_USE_TYPES)
            for index in range(self._phase_count)
        }
        return self.async_show_form(
            step_id="phase_use_types",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_data_config(self, user_input=None):
        """Options step: update Home Assistant sensor entities."""
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data=_build_data_config(
                    user_input, self._phase_count, self._phase_use_types
                ),
            )

        return self.async_show_form(
            step_id="data_config",
            data_schema=_build_data_schema(
                self.hass,
                self._phase_count,
                self._phase_use_types,
                _configured_phase_data(self.entry),
            ),
        )
