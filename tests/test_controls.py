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
from custom_components.open_hvac.drivers.ouman import OumanUSB, PROPS
from custom_components.open_hvac.service import Visit


EH = {"profile": "eh800", "device": "/dev/simulated", "allow_writes": True}
IDENTITY = "Device: OUMAN EH-800B  V3.1.3\r\nActuator: motor\r\n"
OPT_IN = {"allow_writes": True, "control_version": 2}


EH_OPT_IN = {"allow_writes": True, "control_version": 3}
TARGETS = {54: 21, 55: 69, 56: 21, 57: 61, 58: 6, 67: 61, 69: 52, 71: 41,
           73: 32, 75: 22, 91: 21, 126: 6, 127: 42, 134: -1.5}


class Controller:
    """Respond at the USB command boundary. Store negative words unsigned."""

    def __init__(self):
        self.values = {54: 200, 55: 700, 56: 20, 57: 60, 58: 5, 60: 1,
                       67: 600, 68: -200, 69: 500, 70: -100, 71: 400, 72: 0,
                       73: 300, 74: 100, 75: 200, 76: 200, 91: 20, 92: 33,
                       126: 5, 127: 400, 134: -10}
        self.bounds = {pid: (lo, hi) for pid, _, lo, hi, _, _ in PROPS}
        self.writes = []
        self.failure = None

    def reply(self, command, *args, **kwargs):
        if command == "DEVINFO":
            return IDENTITY
        verb, _, pid, *raw = command.split()
        pid = int(pid)
        if verb == "SET":
            self.writes.append(command)
            if self.failure == "timeout":
                raise OSError("no reply")
            self.values[pid] = int(raw[0])
        lo, hi = self.bounds.get(pid, (-500, 500))
        value = self.values[pid] & 65535
        if self.failure == "mismatch" and self.writes and verb == "GET":
            value += 1
        return f"PROPERTY({pid}):'L1'({lo & 65535}-{hi}) = {value}"


class ControlTests(unittest.TestCase):
    def test_upgrades_start_in_monitoring(self):
        for profile in profiles.PROFILES:
            data = {"profile": profile, "allow_writes": True}
            if profile in profiles.OUFLEX_MODELS:
                data["map_json"] = '{"identity":{"firmware":"1"}}'
            for options in ({}, {"allow_writes": True}, {"allow_writes": True, "control_version": 1},
                            {"control_version": 2, "allow_writes": False}, OPT_IN, EH_OPT_IN):
                with self.subTest(profile=profile, options=options):
                    entry = SimpleNamespace(data=data, options=options)
                    active = ((profile == "eh800" and options == EH_OPT_IN)
                              or (profile == "airfi60" and options == OPT_IN))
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
        allowed = {f"setting_{n}" for n in TARGETS}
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
        for pid, target in TARGETS.items():
            for failure in (None, "mismatch", "timeout"):
                device = Controller()
                device.failure = failure
                key = f"setting_{pid}"
                with self.subTest(pid=pid, failure=failure), patch.object(
                        OumanUSB, "_command", side_effect=device.reply) as cmd:
                    before = ouman.reading(EH, key)
                    if failure:
                        with self.assertRaises(RuntimeError):
                            ouman.write(EH, key, target, before)
                    else:
                        self.assertEqual(ouman.write(EH, key, target, before), target)
                    self.assertEqual(len(device.writes), 1)
                    if pid == 134:
                        self.assertEqual(device.writes, ["SET PROPERTY 134 65521"])
                    calls = [c.args[0] for c in cmd.call_args_list]
                    i = calls.index(device.writes[0])
                    self.assertEqual(calls[i-1], f"GET PROPERTY {pid}")
                    if failure != "timeout":
                        self.assertEqual(calls[i+1], f"GET PROPERTY {pid}")

    def test_live_context_required_before_any_change(self):
        for pid, target, override in (
            (54, 70, {}), (55, 19, {}), (127, 71, {}), (127, 18, {}),
            (71, 45, {60: 0}), (69, 53, {72: -100}), (73, 31, {74: 600}),
            (71, 28, {}), (73, 41, {}), (67, 82, {}), (75, 18, {}),
            (67, 55.5, {}), (134, -4.1, {}), (134, -1.11, {}),
            (134, float("nan"), {}), (91, 96, {}), (126, 0, {}),
            (71, 41, {71: 420}), (127, 42, {55: 150}),
        ):
            device = Controller()
            with self.subTest(pid=pid, target=target, override=override), patch.object(
                    OumanUSB, "_command", side_effect=device.reply):
                key = f"setting_{pid}"
                before = ouman.reading(EH, key)
                device.values.update(override)
                with self.assertRaises(ValueError):
                    ouman.write(EH, key, target, before)
                self.assertFalse(device.writes)

    def test_narrower_device_limits_no_op_and_missing_values(self):
        device = Controller()
        device.bounds[91] = (5, 22)
        device.values[57] = 9999
        with patch.object(OumanUSB, "_command", side_effect=device.reply):
            with self.assertRaises(ValueError):
                ouman.write(EH, "setting_91", 23, 20)
            self.assertEqual(ouman.write(EH, "setting_91", 20, 20), 20)
            self.assertFalse(device.writes)
            points = {p.key: p for p in ouman.eh800_settings(EH)}
            self.assertIsNone(points["setting_57"].value)
            self.assertEqual(points["setting_134"].value, -1)
            self.assertEqual(points["setting_92"].value, 33)
            self.assertIsNone(points["setting_92"].setting)
        readings = [(0, "C")] * 25 + [(-999, "C"), (101, "%"), (0, "dig")]
        with patch.object(OumanUSB, "measurements", return_value=readings):
            points = list(ouman.eh800(EH))
            self.assertEqual(points[0].value, 0)
            self.assertIsNone(points[-3].value)
            self.assertIsNone(points[-2].value)
            self.assertIs(points[-1].value, False)

    def test_panel_only_timestamps_independent_observations(self):
        visit = Visit()
        points = {p.key: p for p in (profiles.Point("outdoor", "Outside", 0),
                                     profiles.Point("setting_71", "Curve C", 32))}
        entry = SimpleNamespace(data=EH, options=EH_OPT_IN, title="Ouman")
        c = SimpleNamespace(connection=EH, data=points, config_entry=entry, last_update_success=True)
        def snapshot():
            return {p["key"]: p for p in visit.snapshot(c)["points"]}
        with patch("time.time_ns", side_effect=[1000000000, 2000000000]):
            visit.observe(points, set(points))
            self.assertEqual(snapshot()["outdoor"]["value"], 0)
            self.assertEqual(snapshot()["outdoor"]["observed_ms"], 1000)
            visit.observe(points, {"outdoor"})
            self.assertEqual(snapshot()["outdoor"]["observed_ms"], 2000)
            self.assertEqual(snapshot()["setting_71"]["observed_ms"], 1000)
            self.assertEqual(snapshot()["setting_71"]["interval_s"], 300)
            c.last_update_success = False
            self.assertTrue(all(p["value"] is None and p["observed_ms"] is None for p in snapshot().values()))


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
