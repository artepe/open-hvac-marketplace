from __future__ import annotations
import logging
import re
import threading
import time
import serial

_LOGGER = logging.getLogger(__name__)

MEASUREMENT_COUNT = 28  # MEASUREMENTS prints 28 values in a fixed order and without names.

# property id, label, min raw, max raw, step raw, scale
PROPS = [
    (54, "L1 Supply minimum", 50, 950, 10, 10),
    (55, "L1 Supply maximum", 50, 950, 10, 10),
    (56, "L1 P band", 2, 600, 1, 1),
    (57, "L1 I time", 5, 300, 1, 1),
    (58, "L1 D time", 0, 100, 1, 1),
    # Outdoor coordinates are configurable. Never assume the factory breakpoints.
    (67, "L1 Curve A supply", 0, 1000, 10, 10),
    (69, "L1 Curve B supply", 0, 1000, 10, 10),
    (71, "L1 Curve C supply", 0, 1000, 10, 10),
    (73, "L1 Curve D supply", 0, 1000, 10, 10),
    (75, "L1 Curve E supply", 0, 1000, 10, 10),
    (91, "L1 Summer shutoff", 5, 95, 1, 1),
    (92, "L1 Manual valve position", 0, 100, 1, 1),
    (126, "L1 Max supply change rate", 1, 50, 1, 1),
    (127, "L1 Supply setpoint", 0, 950, 10, 10),
    (134, "L1 Fine adjustment", -40, 40, 1, 10),
]


def signed(raw: int) -> int:
    return raw - 65536 if raw >= 32768 else raw


# Explicit EH-800B 3.1.3 allowlist. Manual valve 92 caused delayed movement
# on the test controller. New monitoring points must never inherit write access.
CURVE = (67, 69, 71, 73, 75)
WRITABLE_PROPERTIES = frozenset({54, 55, 56, 57, 58, *CURVE, 91, 126, 127, 134})
_LIMITS = {pid: (lo, hi, step) for pid, _, lo, hi, step, _ in PROPS if pid in WRITABLE_PROPERTIES}

_PORT_LOCKS: dict[str, threading.RLock] = {}
_PORT_LOCKS_GUARD = threading.Lock()

PROP_RE = re.compile(
    r"PROPERTY\(\s*(\d+)\s*\):'([^']+)'\(([^)]*)\)\s*=\s*(-?\d+)(?=\s|$)",
    re.I,
)


def _port_lock(port: str) -> threading.RLock:
    with _PORT_LOCKS_GUARD:
        return _PORT_LOCKS.setdefault(port, threading.RLock())


class ControlIdentityError(ValueError):
    """The connected controller has not been identified for setting changes."""


def checked_value(reply, number):
    """Validate a signed reading against the limits in its own response."""
    pid, name, low, high, raw = reply
    if pid != number or not name or any(not -32768 <= n <= 65535 for n in (low, high, raw)):
        raise ValueError("Invalid property response")
    value = signed(raw)
    if not signed(low) <= value <= signed(high):
        raise ValueError("Invalid property reading")
    return value


class OumanUSB:
    def __init__(self, port: str):
        self.port = port
        self.lock = _port_lock(port)

    def _command(self, command: str, wait: float = 0.18, retries: int = 3) -> str:
        last = ""
        with self.lock:
            for attempt in range(1, retries + 1):
                with serial.Serial(
                    self.port,
                    timeout=0.22,
                    write_timeout=1.0,
                    exclusive=True,
                ) as s:
                    time.sleep(0.06)
                    s.reset_input_buffer()
                    s.write((command + "\n").encode("ascii"))
                    s.flush()
                    time.sleep(wait)

                    out = bytearray()
                    quiet_reads = 0
                    deadline = time.monotonic() + 1.8
                    while time.monotonic() < deadline:
                        chunk = s.read(4096)
                        if chunk:
                            out.extend(chunk)
                            quiet_reads = 0
                        else:
                            quiet_reads += 1
                            if out and quiet_reads >= 2:
                                break

                    last = bytes(out).decode("latin1", errors="replace")
                    if last.strip():
                        return last

                _LOGGER.warning(
                    "Empty EH-800 response for %r (attempt %s/%s)",
                    command,
                    attempt,
                    retries,
                )
                time.sleep(0.12)

        return last

    def verify_write_identity(self) -> None:
        """Check the live controller header. Do not retain its serial number or site details."""
        try:
            text = self._command("DEVINFO", wait=0.52, retries=1)
        except (OSError, RuntimeError) as err:
            raise ControlIdentityError("Cannot confirm EH-800B identity") from err
        devices = []
        for line in text.splitlines():
            line = line.strip()
            if re.match(r"Actuator\s*:", line, re.I):
                break
            if re.match(r"Device\s*:", line, re.I):
                devices.append(line)
        if len(devices) != 1 or not re.fullmatch(
            r"Device:\s*OUMAN\s+EH-800B\s+V3\.1\.3", devices[0], re.I | re.ASCII
        ):
            raise ControlIdentityError("Setting changes require an Ouman EH-800B V3.1.3")

    def measurements(self) -> list[tuple[float, str]]:
        """All 28 values. The reply has no names, so a list with a lost line is never returned."""
        for _ in range(3):
            text = self._command("MEASUREMENTS", 0.22, retries=1)
            result = []
            for line in text.replace("\r", "").split("\n"):
                m = re.search(r"(-?\d+(?:\.\d+)?)\s*(C|%|dig)\s*$", line.strip(), re.I)
                if m:
                    result.append((float(m.group(1)), m.group(2)))
            if len(result) == MEASUREMENT_COUNT:
                return result
            _LOGGER.debug("EH-800 sent %s of %s measurements", len(result), MEASUREMENT_COUNT)
        raise RuntimeError(
            f"Incomplete EH-800 MEASUREMENTS reply ({len(result)} of {MEASUREMENT_COUNT} values)")

    def _property_command(self, command: str, prop_id: int) -> tuple[int, str, int, int, int]:
        last = ""
        attempts = 3 if command.startswith("GET ") else 1
        for attempt in range(1, attempts + 1):
            text = self._command(command, 0.18, retries=1)
            last = text
            matches = list(PROP_RE.finditer(text))
            # A late reply to an earlier command can arrive in the same read; use the newest
            # reply for this property and ignore the rest.
            m = next((m for m in reversed(matches) if int(m.group(1)) == prop_id), None)
            if m:
                rm = re.match(r"\s*(-?\d+)\s*-\s*(-?\d+)\s*$", m.group(3))
                if not rm:
                    raise RuntimeError(f"Missing EH-800 bounds for property {prop_id}")
                rmin, rmax = int(rm.group(1)), int(rm.group(2))
                return prop_id, m.group(2), rmin, rmax, int(m.group(4))

            if matches:
                _LOGGER.warning(
                    "EH-800 replied for property %s to %r: %r",
                    int(matches[-1].group(1)),
                    command,
                    text,
                )
            else:
                _LOGGER.warning(
                    "Unexpected EH-800 property response (attempt %s/%s): %r",
                    attempt, attempts,
                    text,
                )
            if attempt < attempts:
                time.sleep(0.15)

        raise RuntimeError(f"Unexpected EH-800 response to {command!r}: {last!r}")

    def get_property(self, prop_id: int) -> tuple[int, str, int, int, int]:
        return self._property_command(f"GET PROPERTY {prop_id}", prop_id)

    def _check_heating(self, prop_id: int, value: int) -> None:
        """Check dependent settings from this session, never the five-minute cache."""
        def current(pid):
            return value if pid == prop_id else checked_value(self.get_property(pid), pid)

        if prop_id not in (*CURVE, 54, 55, 127):
            return
        low, high = current(54), current(55)
        if not 50 <= low < high <= 950:
            raise ValueError("Check the L1 supply minimum and maximum")
        if prop_id == 127 and not low <= value <= high:
            raise ValueError("Fixed supply target outside L1 limits")
        if prop_id not in CURVE:
            return
        if current(60) != 1:
            raise ValueError("Select the five-point curve on the controller first")
        outdoor = [current(pid + 1) for pid in CURVE]
        supply = [current(pid) for pid in CURVE]
        if not (-500 <= outdoor[0] and outdoor[-1] <= 500 and outdoor == sorted(set(outdoor))):
            raise ValueError("Check the outdoor coordinates on the controller")
        if supply != sorted(supply, reverse=True) or not all(low <= y <= high for y in supply):
            raise ValueError("Keep the curve non-increasing and within L1 supply limits")

    def property(self, prop_id: int, value: int, expected: int) -> tuple[int, str, int, int, int]:
        """Change one documented property using signed, unscaled integers."""
        if type(prop_id) is not int or prop_id not in _LIMITS:
            raise ValueError("Unknown or read-only property")
        lo, hi, step = _LIMITS[prop_id]
        if type(value) is not int or not lo <= value <= hi or (value - lo) % step:
            raise ValueError("Unsupported property value or precision")
        if type(expected) is not int or not lo <= expected <= hi or (expected - lo) % step:
            raise ValueError("A valid previous reading is required")
        with self.lock:
            self.verify_write_identity()
            if value != expected:
                self._check_heating(prop_id, value)
            # Read the selected point last, after any dependent property reads.
            before = self.get_property(prop_id)
            if checked_value(before, prop_id) != expected:
                raise ValueError("Setting changed since the last reading")
            if not signed(before[2]) <= value <= signed(before[3]):
                raise ValueError("Value outside controller limits")
            if value == expected:
                return before
            # Never repeat a SET after a missing, late or malformed response.
            command = f"SET PROPERTY {prop_id} {value & 0xFFFF}"
            try:
                ack = self._property_command(command, prop_id)
                after = self.get_property(prop_id)
            except (OSError, RuntimeError) as err:
                raise RuntimeError("Change unconfirmed. Check the controller") from err
            for reply in (ack, after):
                if reply[:4] != before[:4] or signed(reply[4]) != value or not -32768 <= reply[4] <= 65535:
                    raise RuntimeError("Change unconfirmed. Check the controller")
            return after
