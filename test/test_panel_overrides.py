"""Tests for the panel's ADC and I2C override controls.

The emulator panel can force ADC readings and I2C read data while a script
runs. These tests check the in-process behaviour and the two ways commands
reach a real emulator process: ``EMULATOR_INITIAL_COMMANDS`` (so the script's
very first read already sees an override) and live ``__EMU_IN__`` stdin lines.

Run through the emulator runner:

    python3 .extension/emulator/mock/runner.py test/test_panel_overrides.py
"""

import json
import os
import subprocess
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RUNNER = os.path.join(_ROOT, ".extension", "emulator", "mock", "runner.py")
PREFIX = "__EMU_IN__"


# ---------------------------------------------------------------------- ADC
def test_adc_override_replaces_the_noise_until_cleared():
    """adc_set_value pins the reading; adc_clear_override restores the noise."""
    import runner
    from machine import ADC, Pin
    adc = ADC(Pin(26))
    noisy = {adc.read_u16() for _ in range(40)}
    assert len(noisy) > 1, "default readings vary"
    assert runner.apply_command({"type": "adc_set_value", "pin": "26", "value": 40000})
    assert {adc.read_u16() for _ in range(10)} == {40000}
    assert runner.apply_command({"type": "adc_clear_override", "pin": "26"})
    assert len({adc.read_u16() for _ in range(40)}) > 1


def test_adc_override_reaches_every_way_of_naming_the_pin():
    """GP26 is reachable as ADC(Pin(26)), ADC(26) and the rp2 channel number ADC(0)."""
    import runner
    from machine import ADC, Pin
    runner.apply_command({"type": "adc_set_value", "pin": "26", "value": 1234})
    assert ADC(Pin(26)).read_u16() == 1234
    assert ADC(26).read_u16() == 1234
    assert ADC(0).read_u16() == 1234, "channel 0 is GP26"
    runner.apply_command({"type": "adc_set_value", "pin": "29", "value": 777})
    assert ADC(3).read_u16() == 777, "channel 3 is GP29"
    assert ADC(1).read_u16() != 1234, "other channels are unaffected"


def test_adc_override_applies_to_read_and_the_temperature_sensor():
    """The internal temperature input (ADC4) and the full-scale value honour overrides."""
    import runner
    from machine import ADC
    runner.apply_command({"type": "adc_set_value", "pin": "4", "value": 28000})
    assert ADC(4).read_u16() == 28000
    runner.apply_command({"type": "adc_set_value", "pin": "27", "value": 65535})
    assert ADC(27).read_u16() == 65535


def test_adc_values_are_clamped_by_the_state_layer_but_rejected_by_commands():
    """Out-of-range command values are refused rather than silently clamped."""
    import runner
    for bad in (-1, 65536, 1.5, "100", True, None):
        assert runner.apply_command({"type": "adc_set_value", "pin": "26", "value": bad}) is False, bad
    for bad_pin in (None, "", "a" * 17, "26;rm", ["26"], 1.5):
        assert runner.apply_command({"type": "adc_set_value", "pin": bad_pin, "value": 1}) is False, bad_pin
        assert runner.apply_command({"type": "adc_clear_override", "pin": bad_pin}) is False, bad_pin


# ---------------------------------------------------------------------- I2C
def test_i2c_override_is_returned_by_every_read_path():
    """readfrom, readfrom_into and readfrom_mem all return the override bytes."""
    import runner
    from machine import I2C
    i2c = I2C(0)
    assert runner.apply_command({"type": "i2c_read_response", "data": [0xDE, 0xAD, 0xBE, 0xEF]})
    assert i2c.readfrom(0x40, 4) == bytes([0xDE, 0xAD, 0xBE, 0xEF])
    assert i2c.readfrom_mem(0x40, 0x10, 2) == bytes([0xDE, 0xAD]), "truncated to the read size"
    assert i2c.readfrom(0x41, 6) == bytes([0xDE, 0xAD, 0xBE, 0xEF, 0, 0]), "padded with zeros"
    buf = bytearray(3)
    i2c.readfrom_into(0x40, buf)
    assert buf == bytearray([0xDE, 0xAD, 0xBE])


def test_i2c_override_beats_device_responses_and_clearing_restores_them():
    """The panel override wins over configured responses; clearing falls back to them."""
    import runner
    import state
    from machine import I2C
    i2c = I2C(0)
    state.set_i2c_response(0, 0x40, b"\x11\x22")
    assert i2c.readfrom(0x40, 2) == b"\x11\x22"
    runner.apply_command({"type": "i2c_read_response", "data": [0x99]})
    assert i2c.readfrom(0x40, 2) == b"\x99\x00"
    assert runner.apply_command({"type": "i2c_clear_response"}) is True
    assert i2c.readfrom(0x40, 2) == b"\x11\x22"
    assert i2c.readfrom(0x77, 2)[0] != 0, "auto-response is back for unconfigured devices"


def test_i2c_commands_are_validated():
    """Only 1-256 byte values are accepted as I2C data."""
    import runner
    for bad in (None, [], "0102", [256], [-1], [1.5], [True], [1] * 257, {"0": 1}, ["1"]):
        assert runner.apply_command({"type": "i2c_read_response", "data": bad}) is False, bad
    assert runner.apply_command({"type": "i2c_read_response", "data": [0] * 256}) is True


def test_state_reset_clears_overrides():
    """A new run starts without the previous run's overrides."""
    import runner
    import state
    from machine import ADC, I2C
    runner.apply_command({"type": "adc_set_value", "pin": "26", "value": 5})
    runner.apply_command({"type": "i2c_read_response", "data": [7]})
    state.reset()
    assert len({ADC(26).read_u16() for _ in range(30)}) > 1
    assert I2C(0).readfrom(0x40, 1) != b"\x07"


# --------------------------------------------------------------- end to end
def run(script, env=None, stdin_commands=False):
    """Start the emulator on ``script``.

    Args:
        script (str): Python source.
        env (dict | None): Extra environment variables.
        stdin_commands (bool): Enable the stdin command channel.

    Returns:
        subprocess.Popen: The running process (stdin/stdout/stderr piped).
    """
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "probe.py")
    with open(path, "w") as handle:
        handle.write(script)
    full_env = dict(os.environ)
    for name in ("EMULATOR_INITIAL_COMMANDS", "EMULATOR_STDIN_COMMANDS"):
        full_env.pop(name, None)
    if stdin_commands:
        full_env["EMULATOR_STDIN_COMMANDS"] = "1"
    full_env.update(env or {})
    return subprocess.Popen([sys.executable, _RUNNER, path], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=full_env)


def read_until(proc, text, timeout=15):
    """Return the first non-event stdout line containing ``text``.

    Args:
        proc (subprocess.Popen): Running emulator.
        text (str): Text to wait for.
        timeout (float): Seconds to wait.

    Returns:
        str: The matching line.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        if text in line and not line.startswith("__EMU__"):
            return line.strip()
    raise AssertionError("never saw {!r}".format(text))


_READ_SCRIPT = """
from machine import ADC, I2C
print("adc", ADC(26).read_u16(), "i2c", I2C(0).readfrom(0x40, 2).hex(), flush=True)
"""


def test_initial_commands_are_in_effect_for_the_scripts_first_read():
    """EMULATOR_INITIAL_COMMANDS overrides apply before the script's first line."""
    commands = [{"type": "adc_set_value", "pin": "26", "value": 4242},
                {"type": "i2c_read_response", "data": [0xAB, 0xCD]}]
    proc = run(_READ_SCRIPT, env={"EMULATOR_INITIAL_COMMANDS": json.dumps(commands)})
    out, _ = proc.communicate(timeout=60)
    assert "adc 4242 i2c abcd" in out, out


def test_bad_initial_commands_are_reported_and_skipped():
    """Malformed or invalid initial commands do not stop the script."""
    for raw, message in (("{not json", "malformed EMULATOR_INITIAL_COMMANDS"),
                         (json.dumps([{"type": "adc_set_value", "pin": "26", "value": -5},
                                      {"type": "adc_set_value", "pin": "26", "value": 9}]),
                          "invalid initial command")):
        proc = run(_READ_SCRIPT, env={"EMULATOR_INITIAL_COMMANDS": raw})
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0 and "adc " in out and message in err, (out, err)
    assert "adc 9 " in out, "the valid command after the invalid one still applies"


_LIVE_SCRIPT = """
import time
from machine import ADC, I2C
adc, i2c = ADC(26), I2C(0)
print("ready", flush=True)
deadline = time.monotonic() + 15
while adc.read_u16() != 5000 and time.monotonic() < deadline:
    time.sleep(0.01)
print("adc override seen", adc.read_u16(), flush=True)
while i2c.readfrom(0x40, 1) != b"\\x5a" and time.monotonic() < deadline:
    time.sleep(0.01)
print("i2c override seen", i2c.readfrom(0x40, 1).hex(), flush=True)
"""


def test_live_commands_over_stdin_change_a_running_script():
    """ADC and I2C overrides sent while the script runs take effect on its next read."""
    proc = run(_LIVE_SCRIPT, stdin_commands=True)
    try:
        read_until(proc, "ready")
        for command in ({"type": "adc_set_value", "pin": "26", "value": 5000},
                        {"type": "i2c_read_response", "data": [0x5A]}):
            proc.stdin.write(PREFIX + json.dumps(command) + "\n")
            proc.stdin.flush()
        assert read_until(proc, "adc override seen").endswith("5000")
        assert read_until(proc, "i2c override seen").endswith("5a")
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
    finally:
        proc.kill()


def main():
    """Run every ``test_*`` function and report the result.

    Returns:
        int: 0 if all tests passed, otherwise 1.
    """
    import state
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failures = []
    for name, func in tests:
        state.reset()
        try:
            func()
            print("  PASSED: " + name)
        except Exception as exc:  # noqa: BLE001 - report every failure
            failures.append(name)
            print("  FAILED: {}: {}: {}".format(name, type(exc).__name__, exc))
    print("\nPassed: {}  Failed: {}".format(len(tests) - len(failures), len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
