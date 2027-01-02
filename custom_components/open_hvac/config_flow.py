"""Pick a controller first so only relevant connection settings are requested."""
from __future__ import annotations

from contextlib import nullcontext
from ftplib import all_errors as FTP_ERRORS
from ipaddress import ip_address
import json
import socket

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
import voluptuous as vol

from . import DOMAIN, ouman
from .drivers.ftp_map import fetch_application_map
from .profiles import (CONTROLLABLE, CONTROL_VERSION, OUFLEX_MODELS, PROFILES, TCP_MODELS, TCP_PROFILES,
                       UDP_PORTS, connection, endpoint, ouflex_map, pasted_map, writes_enabled)

READ_ERRORS = (OSError, ValueError, RuntimeError, ouman.modbus.ModbusError, ouman.c203_rtu.DeviceException)
MAP_ERRORS = (ValueError, KeyError, TypeError, *FTP_ERRORS)
MULTILINE = selector.TextSelector(selector.TextSelectorConfig(multiline=True))
MODBUS_200 = ("EH-201/V", "EH-201/L", "EH-203")


def integer(low, high):
    return vol.All(vol.Coerce(int), vol.Range(min=low, max=high))


def choose(choices, **options):
    """A list of key -> name."""
    return selector.SelectSelector(selector.SelectSelectorConfig(
        options=[{"value": key, "label": name} for key, name in choices.items()],
        mode=selector.SelectSelectorMode.DROPDOWN, **options))


def schema(profile):
    fields = {}
    if profile in UDP_PORTS:
        fields[vol.Required("host")] = str
        fields[vol.Required("port", default=UDP_PORTS[profile])] = integer(1024, 65535)
        if profile == "f1355":
            fields[vol.Required("assume_f1355", default=False)] = bool
    elif profile in TCP_PROFILES:
        fields[vol.Required("host")] = str
        fields[vol.Required("port", default=502)] = integer(1, 65535)
        fields[vol.Required("unit_id", default=1)] = integer(1, 247)
        if profile == "ouflex":
            fields[vol.Optional("map_json", default="")] = MULTILINE
        elif profile == "ouflex_a":
            fields[vol.Required("map_json")] = MULTILINE
        elif profile in TCP_MODELS:
            fields[vol.Required("firmware")] = str
            if profile in MODBUS_200:
                fields[vol.Required("acknowledge_alarms", default=False)] = bool
    else:
        fields[vol.Required("device")] = str
        if profile == "c203_rtu":
            fields[vol.Required("unit_id", default=10)] = integer(1, 247)
            fields[vol.Required("bridge", default=False)] = bool
    return vol.Schema(fields)


def tcp_endpoint(data):
    """Compare connection details, including earlier entries with mixed-case hosts."""
    host = data["host"].strip().removesuffix(".")
    try:
        host = str(ip_address(host))
    except ValueError:
        host = host.casefold()
    return host, data["port"], data["unit_id"]


def control_options(profile, enabled):
    """Only a successful panel comparison grants the current control version."""
    if enabled is True:
        return {"allow_writes": True, "control_version": CONTROL_VERSION[profile]}
    return {"allow_writes": False}


def controller_map(host):
    """The point map that an Ouflex controller describes itself, read over FTP."""
    return pasted_map(json.dumps(fetch_application_map(host), ensure_ascii=False))


def check_connection(data):
    if data["profile"] in UDP_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("0.0.0.0", data["port"]))
    else:
        ouman.poll(data)


async def ask_controls(flow, step, data, user_input, *, default, lock=None):
    """Require a fresh panel match for enabling. Disabling never needs a connection."""
    if user_input is not None and user_input.get("allow_writes") is not True:
        return False
    profile, errors = data["profile"], {}
    try:
        async with lock or nullcontext():
            choices = await flow.hass.async_add_executor_job(ouman.comparable, data)
    except READ_ERRORS:
        choices = None
    if not choices:
        if not default:
            return None
        # A previous grant must remain revocable even after a controller swap.
        return flow.async_show_form(
            step_id=step, errors={"base": "identity_failed"},
            data_schema=vol.Schema({vol.Required("allow_writes", default=False): bool}),
            description_placeholders={"model": PROFILES[profile].split(" · ")[0]})
    if user_input is not None:
        if (user_input.get("confirmed") is not True or "panel_value" not in user_input
                or user_input.get("setting") not in choices):
            errors["base"] = "confirm_panel"
        else:
            try:
                async with lock or nullcontext():
                    value = await flow.hass.async_add_executor_job(
                        ouman.reading, data, user_input["setting"])
            except READ_ERRORS:
                errors["base"] = "identity_failed"
            else:
                if value == user_input["panel_value"]:
                    return True
                errors["base"] = "panel_mismatch"
    fields = {vol.Required("allow_writes", default=default): bool,
              vol.Optional("confirmed", default=False): bool}
    fields[vol.Optional("setting", default=next(iter(choices)))] = choose(choices)
    fields[vol.Optional("panel_value")] = vol.Coerce(float)
    form = vol.Schema(fields)
    if user_input is not None:
        form = flow.add_suggested_values_to_schema(form, user_input)
    model = PROFILES[profile].split(" · ")[0]
    return flow.async_show_form(step_id=step, errors=errors, data_schema=form,
                                description_placeholders={"model": model})


class OpenHVACFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _tcp_key = None

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry):
        return config_entry.data["profile"] in (*CONTROLLABLE, *OUFLEX_MODELS)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OuflexOptions() if config_entry.data["profile"] in OUFLEX_MODELS else ControlOptions()

    def is_matching(self, other_flow):
        return self._tcp_key is not None and self._tcp_key == other_flow._tcp_key

    @callback
    def _tcp_configured(self):
        return any(entry.data.get("profile") in TCP_PROFILES and tcp_endpoint(entry.data) == self._tcp_key
                   for entry in self._async_current_entries(include_ignore=False))

    async def _claim_connection(self, data):
        """Only use a TCP address to prevent duplicate connections, not as the device ID."""
        uid = await self.hass.async_add_executor_job(endpoint, data)
        if self.profile in TCP_PROFILES:
            self._tcp_key = tcp_endpoint(data)
            if self._tcp_configured():
                return self.async_abort(reason="already_configured")
            if self.hass.config_entries.flow.async_has_matching_flow(self):
                return self.async_abort(reason="already_in_progress")
        else:
            await self.async_set_unique_id(uid)
            self._abort_if_unique_id_configured()
        return None

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            self.profile = user_input["profile"]
            return await self.async_step_connection()
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("profile"): choose(PROFILES),
        }))

    async def async_step_connection(self, user_input=None):
        errors = {}
        form = schema(self.profile)
        if user_input is not None:
            data = {k: v.strip() if isinstance(v, str) else v for k, v in user_input.items()}
            data["profile"] = self.profile
            acknowledged = data.pop("acknowledge_alarms", False)
            if self.profile in MODBUS_200 and acknowledged is not True:
                errors["acknowledge_alarms"] = "alarm_warning"
            else:
                try:
                    abort = await self._claim_connection(data)
                except ValueError:
                    errors["base"] = "invalid_config"
                else:
                    if abort:
                        return abort
                    errors = await self._connect(data)
                if not errors:
                    if self.profile in CONTROLLABLE:
                        self.connection_data = data
                        return await self.async_step_setpoints()
                    return self.async_create_entry(title=PROFILES[self.profile], data=data)
            self._tcp_key = None
            form = self.add_suggested_values_to_schema(
                form, {k: v for k, v in user_input.items() if k != "acknowledge_alarms"})
        return self.async_show_form(step_id="connection", data_schema=form, errors=errors,
                                    description_placeholders={"model": PROFILES[self.profile]})

    async def _connect(self, data):
        if self.profile in OUFLEX_MODELS:
            fetch = self.profile == "ouflex" and not data["map_json"]
            load, source = (controller_map, "host") if fetch else (pasted_map, "map_json")
            try:
                data["map_json"] = await self.hass.async_add_executor_job(load, data[source])
            except MAP_ERRORS:
                return {"base": "map_not_read"}
        try:
            await self.hass.async_add_executor_job(check_connection, data)
        except ouman.OuflexIdentityError:
            return {"base": "ouflex_a_identity"}
        except ouman.MapMismatch:
            return {"base": "map_mismatch"}
        except READ_ERRORS:
            return {"base": "port_in_use" if self.profile in UDP_PORTS else "cannot_connect"}
        return {}

    async def async_step_setpoints(self, user_input=None):
        """Monitor by default. Allow an explicit opt-in on supported controllers only."""
        data = self.connection_data
        answer = await ask_controls(self, "setpoints", data, user_input, default=False)
        if isinstance(answer, dict):
            return answer
        if self._tcp_key is not None:
            if self._tcp_configured():
                return self.async_abort(reason="already_configured")
        else:
            self._abort_if_unique_id_configured()
        return self.async_create_entry(title=PROFILES[self.profile], data=data,
                                       options=control_options(data["profile"], answer))


class ControlOptions(config_entries.OptionsFlowWithReload):
    """Compare a panel reading before changing a monitoring entry into controls."""

    async def async_step_init(self, user_input=None):
        return await self.async_step_controls(user_input)

    async def async_step_controls(self, user_input=None):
        entry = self.config_entry
        if entry.data["profile"] not in CONTROLLABLE:
            return self.async_abort(reason="read_only")
        loaded = entry.state == config_entries.ConfigEntryState.LOADED
        answer = await ask_controls(
            self, "controls", connection(entry), user_input,
            lock=entry.runtime_data.lock if loaded else None,
            default=writes_enabled(entry))
        if answer is None:
            return self.async_abort(reason="nothing_to_change")
        if isinstance(answer, dict):
            return answer
        return self.async_create_entry(data=control_options(entry.data["profile"], answer))


class OuflexOptions(config_entries.OptionsFlowWithReload):
    """Both Ouflex profiles are monitoring only, even after an upgrade."""

    async def async_step_init(self, user_input=None):
        if self.config_entry.data["profile"] == "ouflex_a":
            return self.async_show_menu(step_id="init", menu_options=["points", "paste_map"])
        return self.async_show_menu(step_id="init", menu_options=["points", "read_map", "paste_map"])

    async def _checked_map(self, load, source):
        """Load a map and see that the controller has its registers. Returns (map, errors)."""
        entry = self.config_entry
        loaded = entry.state == config_entries.ConfigEntryState.LOADED
        try:
            text = await self.hass.async_add_executor_job(load, source)
        except MAP_ERRORS:
            return None, {"base": "map_not_read"}
        try:
            async with entry.runtime_data.lock if loaded else nullcontext():
                await self.hass.async_add_executor_job(ouman.poll, {**entry.data, "map_json": text})
        except ouman.OuflexIdentityError:
            return None, {"base": "ouflex_a_identity"}
        except ouman.MapMismatch:
            return None, {"base": "map_mismatch"}
        except READ_ERRORS:
            return None, {"base": "cannot_connect"}
        return text, {}

    async def _map_step(self, step, fields, load, source):
        """Ask first. When the user has answered, there is a source to load the map from."""
        errors = {}
        if source is not None:
            text, errors = await self._checked_map(load, source)
            if not errors:
                # Reset the selection and discard obsolete control permissions.
                return self.async_create_entry(data={"map_json": text, "allow_writes": False})
        return self.async_show_form(step_id=step, errors=errors, data_schema=vol.Schema(fields))

    async def async_step_read_map(self, user_input=None):
        if self.config_entry.data["profile"] != "ouflex":
            return self.async_abort(reason="read_only")
        host = None if user_input is None else self.config_entry.data["host"]
        return await self._map_step("read_map", {}, controller_map, host)

    async def async_step_paste_map(self, user_input=None):
        text = None if user_input is None else user_input["map_json"]
        return await self._map_step("paste_map", {vol.Required("map_json"): MULTILINE}, pasted_map, text)

    async def async_step_points(self, user_input=None):
        entry, errors = self.config_entry, {}
        data = connection(entry)
        _, points = await self.hass.async_add_executor_job(ouflex_map, data["map_json"])
        names = {p.key: f"{p.name} ({p.address})" for p in points}
        if user_input is not None:
            selected = user_input["selected_points"]
            if selected and all(key in names for key in selected):
                options = {"selected_points": selected, "allow_writes": False}
                if "map_json" in entry.options:
                    options["map_json"] = entry.options["map_json"]
                return self.async_create_entry(data=options)
            errors["base"] = "no_points"
        return self.async_show_form(step_id="points", errors=errors, data_schema=vol.Schema({
            vol.Required("selected_points", default=data.get("selected_points", list(names))):
                choose(names, multiple=True)}))
