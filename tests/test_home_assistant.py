"""Run with python tests/test_home_assistant.py in a clean Home Assistant environment.

Use the Marketplace installer and real config and options flows. Only the device
transports are simulated. No live controller, UDP socket or parent repository needed.
"""
import asyncio
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import Mock, patch
from zipfile import ZipFile


def install(root):
    """Reproduce the single wrapper folder of a GitHub release archive."""
    from homeassistant.components.marketplace.repositories.base import (
        RepositoryArchive, RepositoryManifest,
    )
    from homeassistant.components.marketplace.repositories.integration import _check_loadable_manifest
    from homeassistant.components.marketplace.utils.filters import get_first_directory_in_directory

    repo = Path(__file__).resolve().parents[1]
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.write(repo / "hacs.json", "release/hacs.json")
        for path in (repo / "custom_components").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                archive.write(path, "release/" + path.relative_to(repo).as_posix())
    bundle = RepositoryArchive(stream.getvalue())
    listing = RepositoryManifest.from_dict(json.loads(bundle.read("hacs.json")))
    assert listing.name == "Open HVAC" and listing.homeassistant == "2026.11.0"
    domain = get_first_directory_in_directory(bundle.tree, "custom_components")
    assert domain == "open_hvac"
    relative = f"custom_components/{domain}"
    bundle.extract_directory(relative, str(root / relative))
    _check_loadable_manifest(root / relative, domain)


def assert_monitoring(hass, entry):
    from homeassistant.helpers import entity_registry as er

    coordinator = entry.runtime_data
    assert coordinator.connection["allow_writes"] is False
    assert all(point.setting is None for point in coordinator.data.values())
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert not any(e.domain in {"number", "select", "switch"} for e in entities)


def check_default(form):
    field = next(k for k in form["data_schema"].schema if k == "allow_writes")
    assert field.default() is False, form


async def settle(hass, entry):
    from homeassistant.config_entries import ConfigEntryState

    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state == ConfigEntryState.LOADED, (entry.title, entry.state)


async def check_controls(hass, entry, setting, value, expected):
    """Upgrades require new permission and a matching panel reading."""
    options = hass.config_entries.options
    form = await options.async_init(entry.entry_id)
    assert form["step_id"] == "controls", form
    check_default(form)
    answer = {"allow_writes": True, "confirmed": True, "setting": setting, "panel_value": value}
    wrong = await options.async_configure(form["flow_id"], {**answer, "panel_value": value + 1})
    assert wrong["errors"]["base"] == "panel_mismatch", wrong
    assert_monitoring(hass, entry)
    result = await options.async_configure(form["flow_id"], answer)
    assert result["type"] == "create_entry", result
    await settle(hass, entry)
    version = 3 if entry.data["profile"] == "eh800" else 2
    assert entry.options["control_version"] == version and entry.options["allow_writes"] is True
    assert {k for k, point in entry.runtime_data.data.items() if point.setting} == expected
    domain = "number" if setting.startswith("setting_") else "select"
    assert len(hass.states.async_all(domain)) == len(expected)
    form = await options.async_init(entry.entry_id)
    result = await options.async_configure(form["flow_id"], {"allow_writes": False})
    assert result["type"] == "create_entry", result
    await settle(hass, entry)
    assert_monitoring(hass, entry)


async def check_map(hass, entry):
    """A previously writable map must remain usable without restoring permission."""
    options = hass.config_entries.options
    menu = await options.async_init(entry.entry_id)
    choices = {"points", "paste_map"}
    if entry.data["profile"] == "ouflex":
        choices.add("read_map")
    assert set(menu["menu_options"]) == choices, menu
    await options.async_configure(menu["flow_id"], {"next_step_id": "points"})
    result = await options.async_configure(menu["flow_id"], {"selected_points": ["target"]})
    assert result["type"] == "create_entry", result
    await settle(hass, entry)
    assert set(entry.runtime_data.data) == {"target"}
    assert entry.options["allow_writes"] is False and "control_version" not in entry.options
    assert_monitoring(hass, entry)
    menu = await options.async_init(entry.entry_id)
    await options.async_configure(menu["flow_id"], {"next_step_id": "paste_map"})
    result = await options.async_configure(menu["flow_id"], {"map_json": entry.data["map_json"]})
    assert result["type"] == "create_entry", result
    await settle(hass, entry)
    assert set(entry.runtime_data.data) == {"target", "outdoor"}
    assert_monitoring(hass, entry)


async def exercise(hass):
    from custom_components.open_hvac import config_flow, ouman, profiles

    manager = hass.config_entries
    flow = manager.flow
    covered = set()

    async def add(profile, values):
        form = await flow.async_init("open_hvac", context={"source": "user"})
        assert form["step_id"] == "user", form
        form = await flow.async_configure(form["flow_id"], {"profile": profile})
        assert form["step_id"] == "connection", form
        if profile in ("EH-201/V", "EH-201/L", "EH-203"):
            with patch.object(ouman, "poll") as poll:
                refused = await flow.async_configure(form["flow_id"], {**values, "acknowledge_alarms": False})
                assert "alarm_warning" in refused["errors"].values(), refused
                poll.assert_not_called()
            values = {**values, "acknowledge_alarms": True}
        result = await flow.async_configure(form["flow_id"], values)
        if profile in ("eh800", "airfi60"):
            assert result["step_id"] == "setpoints", result
            check_default(result)
            result = await flow.async_configure(result["flow_id"], {"allow_writes": False})
        assert result["type"] == "create_entry", (profile, result)
        entry = result["result"]
        await settle(hass, entry)
        assert_monitoring(hass, entry)
        covered.add(profile)
        return entry

    async def monitor(profile, values, key, expected, *, upgrade=False):
        entry = await add(profile, values)
        assert entry.runtime_data.data[key].value == expected, profile
        if upgrade:
            # Version 1.2.1 stored this option without any consent version.
            manager.async_update_entry(entry, options={"allow_writes": True})
            assert await manager.async_reload(entry.entry_id)
            await settle(hass, entry)
            assert entry.runtime_data.data[key].value == expected, profile
            assert_monitoring(hass, entry)
        if profile in ("ouflex", "ouflex_a"):
            await check_map(hass, entry)
        elif profile == "airfi60":
            await check_controls(hass, entry, "fan_level", 3, {"fan_level"})
        elif profile == "eh800":
            manager.async_update_entry(entry, options={"allow_writes": True, "control_version": 2})
            assert await manager.async_reload(entry.entry_id)
            await settle(hass, entry)
            assert_monitoring(hass, entry)
            ids = (54, 55, 56, 57, 58, 67, 69, 71, 73, 75, 91, 126, 127, 134)
            await check_controls(hass, entry, "setting_134", -0.5, {f"setting_{n}" for n in ids})
        assert await manager.async_unload(entry.entry_id)

    with patch.object(ouman, "tcp_client") as client:
        bus = client.return_value
        bus.read.side_effect = lambda addr, count, fn: [0 if addr == 400 else 210] * count
        for unit, (model, version) in enumerate((
            ("EH-201/V", "1.28"), ("EH-201/L", "1.44"), ("EH-203", "2.18c"),
            ("A203", "2.0.2"), ("C203", "3.0.10"), ("S203", "3.0.10"),
        ), 1):
            key = "dhw_target" if model == "EH-201/V" else "l1_room_target"
            await monitor(model, {"host": "test.invalid", "unit_id": unit, "firmware": version},
                          key, 21, upgrade=True)

        with patch.object(ouman, "poll") as poll:
            form = await flow.async_init("open_hvac", context={"source": "user"})
            form = await flow.async_configure(form["flow_id"], {"profile": "C203"})
            duplicate = await flow.async_configure(
                form["flow_id"], {"host": "TEST.invalid.", "unit_id": 6, "firmware": "3.0.10"})
            assert duplicate["reason"] == "already_configured", duplicate
            poll.assert_not_called()

        point = {"address_base": 0, "source": "test", "kind": "u16", "unit": "°C", "decimals": 1}
        document = json.dumps({
            "schema_version": 1, "identity": {"application": "Test", "firmware": "1", "model": "Ouflex"},
            "points": [
                dict(point, key="target", name="Target", address=0, entity="number",
                     access="RW", minimum=0, maximum=50),
                dict(point, key="outdoor", name="Outdoor", address=1, entity="sensor"),
            ],
        })
        bus.identify.return_value = {"objects": {"0": "Ouman", "1": "Ouflex A"}}
        with patch.object(config_flow, "fetch_application_map") as ftp:
            for profile in ("ouflex", "ouflex_a"):
                await monitor(profile, {"host": profile.replace("_", "") + ".invalid", "map_json": document},
                              "target", 21, upgrade=True)
            ftp.assert_not_called()

        inputs = {1: 150, 2: 302, 3: 250, 4: 65501, 23: 40, 24: 3, 28: 170}
        holding = {1: 3, **dict.fromkeys(range(35, 45), 50)}
        bus.read.side_effect = lambda addr, count, fn: [
            {3: holding, 4: inputs}[fn].get(i, 0) for i in range(addr, addr + count)
        ]
        await monitor("airfi60", {"host": "airfi.invalid"}, "outdoor", -3.5, upgrade=True)
        bus.write.assert_not_called()

    # Keep the actual identity check, but replace every serial operation.
    driver = ouman.OumanUSB("/dev/test-eh800")
    driver.measurements = Mock(return_value=[(20, "C")] * 27 + [(1, "dig")])
    values = {54: 200, 55: 700, 56: 30, 57: 60, 58: 0, 67: 600, 69: 500, 71: 400,
              73: 300, 75: 200, 91: 20, 92: 0, 126: 5, 127: 400, 134: 65531}
    driver.get_property = Mock(side_effect=lambda n: (n, "L1", -40, 1000, values[n]))
    driver._command = Mock(return_value="Device: OUMAN EH-800B V3.1.3\r\n")
    driver.property = Mock()
    with patch.object(ouman, "OumanUSB", return_value=driver):
        await monitor("eh800", {"device": driver.port}, "measurement_1", 20, upgrade=True)
        driver.property.assert_not_called()

    replies = {1: (bytes(4) + b"201V\x80").ljust(31, b"\0"), 51: bytes([30])}
    with patch.object(ouman.SerialClient, "read", side_effect=lambda n: replies.get(n, b"\x00\x64")):
        await monitor("eh201v", {"device": "/dev/test-201"}, "dhw_valve_position", 30)
    blocks = {n: bytes(size) for n, size in ouman.eh203.SIZES.items()}
    blocks[1] = (bytes(4) + b"203\0\xda").ljust(31, b"\0")
    blocks[18] = (260).to_bytes(2, "big")
    with patch.object(ouman.SerialClient, "read", side_effect=blocks.__getitem__):
        await monitor("eh203_native", {"device": "/dev/test-203"}, "outdoor", 2.6)
    with patch.object(ouman.c203_rtu, "Reader") as reader:
        reader.return_value.__enter__.return_value.read.side_effect = lambda a, n: [1] if n == 1 else [0, 210]
        await monitor("c203_rtu", {"device": "/dev/test-rtu"}, "outdoor", 21)
    with patch.object(ouman.c203_usb, "Session") as session, patch.object(ouman.s203_usb, "Console") as console:
        session.return_value.__enter__.return_value.struct.side_effect = lambda obj, prop: {
            "value": {28: "C203", 12: "1.5.4"}.get(prop, 1), "flags": 0}
        await monitor("c203_usb", {"device": "/dev/test-c203"}, "h1_supply", 1)
        console.return_value.cmd.side_effect = {"GETVALUE 1 28": "S203 16M", "GETVALUE 1 12": "3.0.10"}.__getitem__
        console.return_value.get.side_effect = lambda obj, prop: {
            "object": obj, "property": prop, "value": "1.000", "flag": 0}
        await monitor("s203_usb", {"device": "/dev/test-s203"}, "h1_supply", 1)

    for profile, key, expected in (("f1345", "40004", 4.5), ("f1355", "outdoor_temperature", -5)):
        transport = Mock()
        with patch.object(config_flow, "socket"), patch.object(
            hass.loop, "create_datagram_endpoint", return_value=(transport, None)
        ) as endpoint:
            entry = await add(profile, {"host": "192.0.2.1"})
            receiver = endpoint.call_args.args[0]()
            if profile == "f1345":
                packet = json.dumps({"model": "F1345", "time": time.time(), "values": {"40004": 4.5}}).encode()
            else:
                # F1355-28 product information followed by register 40004 at -5.0 °C.
                packet = bytes.fromhex("5c 00 20 6d 0b 01 12 34 46 31 33 35 35 2d 32 38 02 "
                                       "5c 00 20 68 04 44 9c ce ff a5")
            receiver.datagram_received(packet, ("192.0.2.1", 5000))
            await settle(hass, entry)
            assert entry.runtime_data.data[key].value == expected
            visit = entry.runtime_data.visit
            snapshot = visit.snapshot(entry.runtime_data)
            point = next(p for p in snapshot["points"] if p["key"] == key)
            assert point["observed_ms"] > 0 and point["value"] == expected
            assert visit.snapshot(entry.runtime_data) == snapshot
            receiver.expire(force=True)
            assert all(p["observed_ms"] is None and p["value"] is None
                       for p in visit.snapshot(entry.runtime_data)["points"])
            assert_monitoring(hass, entry)
            assert await manager.async_unload(entry.entry_id)
            transport.close.assert_called_once()

    assert covered == set(profiles.PROFILES), set(profiles.PROFILES) - covered
    return len(covered)


async def boot(root):
    from homeassistant import bootstrap, core, loader
    from homeassistant.const import __version__

    hass = core.HomeAssistant(str(root))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    try:
        assert await bootstrap.async_from_config_dict({}, hass)
        await hass.async_start()
        await hass.async_block_till_done()
        count = await exercise(hass)
        print(f"Home Assistant {__version__}: {count} simulated profiles, upgrades, options and unload passed")
    finally:
        await hass.async_stop(force=True)


def test_home_assistant():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        install(root)
        sys.path.insert(0, tmp)
        try:
            asyncio.run(boot(root))
        finally:
            sys.path.remove(tmp)


if __name__ == "__main__":
    test_home_assistant()
