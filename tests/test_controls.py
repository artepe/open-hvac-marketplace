"""Regression tests for the Marketplace control boundary, using simulated devices."""

import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError

from custom_components.open_hvac import ouman, profiles
from custom_components.open_hvac.coordinator import ControllerCoordinator
from custom_components.open_hvac.drivers.ouman import OumanUSB
from custom_components.open_hvac.service import Visit


EH = {"profile": "eh800", "device": "/dev/simulated", "allow_writes": True}
IDENTITY = "Device: OUMAN EH-800B  V3.1.3\r\nActuator: motor\r\n"
OPT_IN = {"allow_writes": True, "control_version": 2}


class ControlTests(unittest.TestCase):
    def test_upgrades_start_in_monitoring(self):
        for profile in profiles.PROFILES:
            data = {"profile": profile, "allow_writes": True}
            if profile in profiles.OUFLEX_MODELS:
                data["map_json"] = '{"identity":{"firmware":"1"}}'
            for options in ({}, {"allow_writes": True}, {"allow_writes": True, "control_version": 1},
                            {"control_version": 2, "allow_writes": False}, OPT_IN):
                with self.subTest(profile=profile, options=options):
                    entry = SimpleNamespace(data=data, options=options)
                    active = options == OPT_IN and profile in ("eh800", "airfi60")
                    self.assertIs(profiles.connection(entry)["allow_writes"], active)
            if profile not in ("eh800", "airfi60"):
                self.assertIsNone(ouman.comparable(data))
                with self.assertRaises(ValueError):
                    ouman.write(data, "l1_room_target", 20, 19)

    def test_modbus_targets_are_still_readable(self):
        for model in profiles.TCP_MODELS:
            data = {"profile": model, "firmware": profiles.ouman_203.VERSIONS.get(model, "2.16"),
                    "allow_writes": True}
            with self.subTest(model=model), patch.object(ouman, "tcp_client") as client:
                client.return_value.read.side_effect = lambda a, n, f: [0 if a == 400 else 200] * n
                points = ouman.poll(data)
                self.assertTrue(any(p.key.endswith("_target") and p.value == 20 for p in points.values()))
                self.assertTrue(all(p.setting is None for p in points.values()))
                client.return_value.write.assert_not_called()

    def test_ouflex_binary_and_alarm_are_distinct(self):
        spec = {"address_base": 0, "kind": "u16", "name": "Simulated"}
        doc = {"schema_version": 1, "identity": {"model": "Ouflex", "firmware": "1", "application": "Test"},
               "points": [dict(spec, key="pump", entity="switch", address=0, access="RW",
                               source="Test", minimum=0, maximum=1),
                          dict(spec, key="fault", entity="alarm", address=1)]}
        for profile in profiles.OUFLEX_MODELS:
            for raw, state in ((0, False), (1, True), (2, None)):
                with self.subTest(profile=profile, raw=raw), patch.object(ouman, "tcp_client") as client:
                    bus = client.return_value
                    bus.identify.return_value = {"objects": {"0": "Ouman", "1": "Ouflex A"}}
                    bus.read.side_effect = [[raw], [3]]
                    points = ouman.poll(dict(profile=profile, map_json=json.dumps(doc), allow_writes=True))
                    self.assertIs(points["pump"].value, state)
                    self.assertIsNone(points["pump"].setting)
                    self.assertIs(points["fault"].value, True)
                    self.assertTrue(points["fault"].attributes["unacknowledged"])
                    bus.write.assert_not_called()

    def test_eh800b_control_subset(self):
        points = list(ouman.eh800_settings(EH, read=False))
        self.assertEqual(len(points), 15)
        allowed = {"setting_56", "setting_57", "setting_58", "setting_69"}
        self.assertEqual({p.key for p in points if p.setting}, allowed)
        self.assertEqual(set(ouman.comparable(EH)), allowed)
        with patch.object(OumanUSB, "_command") as command:
            for p in points:
                if p.key not in allowed:
                    with self.assertRaises(ValueError):
                        ouman.write(EH, p.key, 40, 39)
            with self.assertRaises(ValueError):
                OumanUSB(EH["device"]).property(92, 40, 39)
            command.assert_not_called()

    def test_unverified_controller_blocks_opt_in_and_write(self):
        for reply in ("", "Device: OUMAN EH-800 V3.1.3", "Device: OUMAN EH-800B V3.1.4",
                      "Device: OUMAN EH-800B V3.1.30", "Actuator: motor\n" + IDENTITY):
            with self.subTest(reply=reply), patch.object(OumanUSB, "_command", return_value=reply) as command:
                with self.assertRaises(ValueError):
                    ouman.reading(EH, "setting_56")
                with self.assertRaises(ValueError):
                    ouman.write(EH, "setting_56", 21, 20)
                self.assertEqual([c.args[0] for c in command.call_args_list], ["DEVINFO"] * 2)

    def test_matching_controller_requires_fresh_readback(self):
        for number, low, high, before, target, scale in (
            (56, 2, 600, 20, 21, 1), (57, 5, 300, 60, 61, 1),
            (58, 0, 100, 5, 6, 1), (69, 0, 1000, 45, 46, 10),
        ):
            header = f"PROPERTY({number}):'L1'({low}-{high}) = "
            old, new = header + str(before * scale), header + str(target * scale)
            with self.subTest(number=number), patch.object(OumanUSB, "_command") as command:
                command.side_effect = [IDENTITY, old, new, new]
                self.assertEqual(ouman.write(EH, f"setting_{number}", target, before), target)
                self.assertEqual([c.args[0] for c in command.call_args_list], [
                    "DEVINFO", f"GET PROPERTY {number}", f"SET PROPERTY {number} {target * scale}",
                    f"GET PROPERTY {number}"])
                command.side_effect = [IDENTITY, old, new, old]
                with self.assertRaises(RuntimeError):
                    ouman.write(EH, f"setting_{number}", target, before)
                self.assertEqual(command.call_count, 8)


class FanBus:
    def __init__(self):
        self.level = 3
        self.commands = []

    def read(self, address, count, function):
        data = {(4, 1): [150, 302, 250, 10, 10, 10, 10, 10], (3, 1): [self.level] + [0] * 11,
                (3, 35): [45] * 10 + [0] * 2, (4, 23): [40, self.level, 0, 0, 0, 210],
                (4, 24): [self.level]}
        return data.get((function, address), [0] * count)[:count]

    def write(self, address, values, function):
        self.commands.append((address, values, function))
        self.level = values[0]


class FanTests(unittest.IsolatedAsyncioTestCase):
    def test_commissioning_values_rejected(self):
        bus = FanBus()
        for key in ouman.airfi.PRESETS:
            with self.assertRaises(ValueError):
                ouman.airfi.change(bus, key, 55, expected=45, confirmed=True)
        self.assertFalse(bus.commands)

    async def test_level_and_request_change_together(self):
        bus = FanBus()
        entry = SimpleNamespace(data={"profile": "airfi60"}, options=OPT_IN, state=ConfigEntryState.LOADED)
        loop = asyncio.get_running_loop()
        hass = SimpleNamespace(async_add_executor_job=lambda fn, *args: loop.run_in_executor(None, fn, *args))
        c = SimpleNamespace(hass=hass, connection=profiles.connection(entry), config_entry=entry,
                            visit=Visit(), lock=asyncio.Lock(), last_update_success=True)
        entry.runtime_data = c
        c.async_set_updated_data = lambda data: setattr(c, "data", data)
        with patch.object(ouman, "tcp_client", return_value=bus):
            c.data = ouman.poll(c.connection)
            c.visit.observe(c.data, set(c.data))
            self.assertEqual([p.key for p in c.data.values() if p.setting], ["fan_level"])
            async with c.lock:
                await ControllerCoordinator.async_write_locked(c, c.data["fan_level"], 4)
                self.assertEqual((c.data["fan_level"].value, c.data["fan_request"].value), (4, 4))
                self.assertIsNone(c.visit.restriction(c))
                entry.options = {"allow_writes": False}
                with self.assertRaises(HomeAssistantError):
                    await ControllerCoordinator.async_write_locked(c, c.data["fan_level"], 3)
        self.assertEqual(bus.commands, [(1, [4], 6)])


if __name__ == "__main__":
    unittest.main()
