"""One coordinator per connection. Never overlap setpoint writes with polling."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
import logging
import time

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import ouman
from .drivers.ouman import ControlIdentityError
from .nibe import Receiver
from .service import POLL_INTERVAL, SETTINGS_INTERVAL, Visit, valid_number
from .profiles import UDP_PORTS, connection

_LOGGER = logging.getLogger(__name__)
IO_ERRORS = (OSError, ValueError, RuntimeError, ouman.modbus.ModbusError,
             ouman.c203_rtu.DeviceException)


class _ExpiredPreview(ValueError):
    """The executor did not start the operation within the preview window."""


def _write_before(until, connection, key, value, expected):
    if until is not None and time.monotonic() >= until:
        raise _ExpiredPreview
    return ouman.write(connection, key, value, expected)


async def _wait_for_io(worker):
    """Hold the poll lock until the worker stops, even if its caller is cancelled."""
    cancelled = False
    while not worker.done():
        try:
            # wait() leaves the underlying executor future intact on cancellation.
            # The caller retrieves its result once and handles any device error.
            await asyncio.wait((worker,))
        except asyncio.CancelledError:
            cancelled = True
    if worker.cancelled():
        raise RuntimeError("Controller operation interrupted")
    return cancelled


class ControllerCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry):
        self.push = entry.data["profile"] in UDP_PORTS
        self.connection = connection(entry)
        self.visit = Visit()
        self.lock = asyncio.Lock()
        self.settings_due = 0.0
        super().__init__(hass, _LOGGER, name=entry.title, config_entry=entry,
                         update_interval=None if self.push else timedelta(seconds=POLL_INTERVAL),
                         always_update=False)

    async def async_start(self):
        entry = self.config_entry
        if not self.push:
            await self.async_config_entry_first_refresh()
            if entry.data["profile"] == "eh800":
                entry.async_create_background_task(
                    self.hass, self.async_request_refresh(), "Read the EH-800 settings")
            return
        self.data = {}
        receiver = await self.hass.async_add_executor_job(
            Receiver, entry.data, self.async_set_updated_data)
        try:
            transport, _ = await self.hass.loop.create_datagram_endpoint(
                lambda: receiver, local_addr=("0.0.0.0", entry.data["port"]))
        except OSError as err:
            raise ConfigEntryNotReady("Cannot open telemetry port") from err

        @callback
        def expire(now):
            receiver.expire()

        @callback
        def close():
            transport.close()

        entry.async_on_unload(close)
        entry.async_on_unload(async_track_time_interval(self.hass, expire, timedelta(seconds=5)))

    def _read(self):
        points = ouman.poll(self.connection)
        refreshed = set(points)
        if self.connection["profile"] == "eh800":
            # A different controller can inherit the same serial path. Keep monitoring
            # available even when a saved opt-in cannot be applied to this connection.
            if self.data is None and self.connection.get("allow_writes") is True:
                try:
                    ouman.OumanUSB(self.connection["device"]).verify_write_identity()
                except ControlIdentityError:
                    self.connection["allow_writes"] = False
                    _LOGGER.warning("EH-800B V3.1.3 not confirmed. Changes disabled until reload")
            # The settings are too slow for every poll, and the first one must not hold up the
            # start of Home Assistant. Until they are read, their entities are unavailable.
            settings = {key: p for key, p in (self.data or {}).items() if key not in points}
            if self.data is None or time.monotonic() >= self.settings_due:
                settings = {p.key: p for p in ouman.eh800_settings(self.connection, self.data is not None)}
                if self.data is not None:
                    refreshed.update(settings)
                    self.settings_due = time.monotonic() + SETTINGS_INTERVAL
            points.update(settings)
        return points, refreshed

    async def _async_update_data(self):
        if self.push:
            return self.data
        async with self.lock:
            try:
                worker = self.hass.async_add_executor_job(self._read)
                if await _wait_for_io(worker):
                    # The discarded poll may have changed the setting or its refresh deadline.
                    worker.exception()
                    self.visit.pending = self.visit.last_poll = None
                    self.settings_due = 0.0
                    raise asyncio.CancelledError
                points, refreshed = worker.result()
                self.visit.observe(points, refreshed)
                return points
            except ouman.MapMismatch as err:
                self.visit.pending = None
                raise UpdateFailed(str(err)) from err
            except IO_ERRORS as err:
                self.visit.pending = None
                self.settings_due = 0.0
                raise UpdateFailed("Controller read failed") from err

    async def async_write(self, key, value):
        """Home Assistant entity action. Capture the old value before waiting."""
        point = self.data.get(key)
        if not self.last_update_success or not point or point.setting is None or point.value is None:
            raise HomeAssistantError("A fresh setpoint reading is required")
        async with self.lock:
            await self.async_write_locked(point, value)

    async def async_write_locked(self, point, value, *, until=None):
        """The caller holds the poll lock through final checks, I/O and logging."""
        key = point.key
        if (not self.lock.locked() or self.visit.writing or not self.visit.enabled(self)
                or self.config_entry.state is not ConfigEntryState.LOADED
                or self.config_entry.runtime_data is not self):
            raise HomeAssistantError("Changes have been disabled")
        if (self.visit.state(self) != "online" or self.data.get(key) != point
                or not point.setting or not valid_number(point.value) or not valid_number(value)):
            raise HomeAssistantError("Setpoint changed, check the panel")
        self.visit.pending = None
        self.visit.writing = True
        cancelled = False
        try:
            worker = self.hass.async_add_executor_job(
                _write_before, until, self.connection, key, value, point.value)
            cancelled = await _wait_for_io(worker)
            confirmed = worker.result()
            if not valid_number(confirmed) or confirmed != value:
                raise ValueError("Unexpected readback")
        except _ExpiredPreview:
            if cancelled:
                raise asyncio.CancelledError from None
            raise
        except ControlIdentityError as err:
            # No SET was attempted. Disarm all controls for this connection even if the
            # user later reconnects a matching controller to the same port.
            self.connection["allow_writes"] = False
            self.settings_due = 0.0
            self.async_set_updated_data({
                k: replace(p, setting=None, value=None) if p.setting else p for k, p in self.data.items()
            })
            if cancelled:
                raise asyncio.CancelledError from err
            raise HomeAssistantError("EH-800B identity not confirmed. Check the controller and reload") from err
        except IO_ERRORS as err:
            self.visit.record(key, point.value, value, False)
            self.settings_due = 0.0
            self.async_set_updated_data({**self.data, key: replace(point, value=None)})
            if cancelled:
                raise asyncio.CancelledError from err
            raise HomeAssistantError("Change unconfirmed. Check the panel before retrying") from err
        else:
            self.visit.record(key, point.value, value, True)
            updated = {**self.data, key: replace(point, value=confirmed)}
            verified = {key}
            if self.connection["profile"] == "airfi60" and key == "fan_level" and "fan_request" in updated:
                # The driver verified both requested and reported fan levels.
                updated["fan_request"] = replace(updated["fan_request"], value=confirmed)
                verified.add("fan_request")
            self.visit.mark_read(verified)
            self.async_set_updated_data(updated)
            if cancelled:
                raise asyncio.CancelledError
        finally:
            self.visit.writing = False
