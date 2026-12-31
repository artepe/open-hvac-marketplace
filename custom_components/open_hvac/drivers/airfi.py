"""Airfi Model 60, Modbus TCP map 2.5. Addresses below are wire addresses."""
from __future__ import annotations

import time

# Version words are not a serial number or a unique model identifier.
IDENTITY = (150, 302, 250)
LEVELS = {"1": "1 - Extended absence", "2": "2 - Away", "3": "3 - Home",
          "4": "4 - Boost", "5": "5 - Maximum"}
TEMPERATURES = {
    "outdoor": "Outdoor air T1", "extract": "Extract air T3",
    "exhaust": "Exhaust air T4", "supply": "Supply air T5",
    "target": "Supply air target", "bypass_setpoint": "Bypass setpoint",
    "bypass_minimum": "Minimum outdoor temperature for bypass",
    "minimum_supply": "Minimum supply temperature",
}
PRESETS = {f"{motor}_{stage}": (base + stage, f"{label} fan preset {stage}")
           for motor, base, label in (("supply", 34, "Supply"), ("extract", 39, "Extract"))
           for stage in range(1, 6)}
FLAGS = {
    "fireplace": "Fireplace or pressure compensation", "away": "Away mode",
    "emergency": "Emergency stop", "frost_alarm": "Freezing risk alarm",
    "fault": "Unit fault", "direct": "Direct control", "fire": "Fire risk alarm",
    "hood": "Cooker hood open", "damper_fault": "Bypass damper fault E2",
    "separate": "Separate supply settings", "cooling_boost": "Enhanced cooling enabled",
}
OTHER = {
    "fan_level": "Reported fan level", "fan_request": "Fan level request",
    "humidity": "Relative humidity", "error_mask": "Alarm bit mask",
    "firmware": "Firmware", "hardware": "Hardware", "map_version": "Register map",
    "bypass_delay": "Bypass delay", "override": "Forced mode",
    "filter_alarm": "Filter alarm code", "supply_pressure_alarm": "Supply pressure alarm",
    "extract_pressure_alarm": "Extract pressure alarm", "pressure_mode": "Pressure control mode",
}


def _words(bus, function, address, count):
    values = bus.read(address, count, function)
    if len(values) != count or any(type(w) is not int or not 0 <= w <= 65535 for w in values):
        raise ValueError("Invalid Airfi response")
    return values


def _temperature(raw):
    value = (raw - 65536 if raw >= 32768 else raw) / 10
    return value if -60 <= value <= 80 else None


def snapshot(bus):
    """Poll standard settings and measurements. T2 is reserved in this map."""
    first = _words(bus, 4, 1, 8)
    if tuple(first[:3]) != IDENTITY:
        raise ValueError("Unsupported Airfi hardware, application or register map")
    flags = _words(bus, 4, 15, 5)
    extra = _words(bus, 4, 32, 9)
    hold = _words(bus, 3, 1, 12)
    table = _words(bus, 3, 35, 12)
    bypass = _words(bus, 3, 47, 5)
    mode = _words(bus, 4, 23, 6)
    if (mode[0] > 100 or mode[1] > 5 or hold[0] > 5 or mode[5] > 260 or
            any(x > 1 for x in (*flags, mode[3], table[10], extra[7], extra[8], bypass[4])) or
            any(not 25 <= x <= 100 for x in table[:10])):
        raise ValueError("Invalid Airfi status or fan preset")
    result = dict(hardware=f"{first[0]/100:.2f}", firmware=f"{first[1]/100:.2f}",
                  map_version=first[2], outdoor=_temperature(first[3]),
                  extract=_temperature(first[5]), exhaust=_temperature(first[6]),
                  supply=_temperature(first[7]), humidity=mode[0], fan_level=mode[1],
                  fan_request=hold[0], target=mode[5]/10, error_mask=extra[0],
                  damper_fault=bool(extra[0] & 4), fire=bool(extra[7]), hood=bool(extra[8]),
                  direct=bool(mode[3] or hold[2]), override=mode[2] or hold[1],
                  pressure_mode=hold[8], supply_pressure_alarm=extra[3],
                  extract_pressure_alarm=extra[4], filter_alarm=extra[5],
                  fireplace=bool(flags[0]), away=bool(flags[1] or hold[11]),
                  emergency=bool(flags[2]), frost_alarm=bool(flags[3]), fault=bool(flags[4]),
                  separate=table[10] == 0, bypass_setpoint=bypass[0], bypass_minimum=bypass[1],
                  bypass_delay=bypass[2], minimum_supply=bypass[3], cooling_boost=bool(bypass[4]))
    result.update({k: table[address-35] for k, (address, _) in PRESETS.items()})
    return result


def check_control(snapshot):
    """Read-only preflight shared by Service Desk and the final on-device check."""
    blocked = ("fireplace", "emergency", "frost_alarm", "fault", "fire", "hood", "error_mask",
               "away", "override", "direct", "pressure_mode", "filter_alarm",
               "supply_pressure_alarm", "extract_pressure_alarm")
    if any(snapshot[key] for key in blocked):
        raise ValueError("An alarm, special mode or another control is active")
    if snapshot["humidity"] < 25:
        raise ValueError("Humidity is below the documented range")
    if snapshot["fan_request"] != snapshot["fan_level"] or not snapshot["fan_level"]:
        raise ValueError("Fan is stopped or a level change is in progress")


def change(bus, key, value, *, expected, confirmed=False):
    """Apply a single ordinary fan level and check both reported values."""
    if confirmed is not True or key != "fan_level":
        raise ValueError("Confirm the fan level")
    for n in (value, expected):
        if type(n) is not int or not 1 <= n <= 5:
            raise ValueError("Expected whole numbers from 1 to 5")
    data = snapshot(bus)
    check_control(data)
    if expected != data["fan_level"]:
        raise ValueError("The setting changed since the last reading")
    if expected == value:
        return expected
    if _words(bus, 3, 1, 1)[0] != expected:
        raise ValueError("Setting changed before write")
    bus.write(1, [value], 6)
    time.sleep(.6)
    if _words(bus, 3, 1, 1)[0] != value:
        raise ValueError("Setting readback failed. Check the unit before retrying")
    if _words(bus, 4, 24, 1)[0] != value:
        raise ValueError("Requested and reported levels differ. Inspect the panel")
    return value
