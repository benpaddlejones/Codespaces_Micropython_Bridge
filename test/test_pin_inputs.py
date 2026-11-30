"""Tests for input pins driven from outside the script (the panel's buttons).

The VS Code panel sends ``pin_input`` commands to the running emulator. These
tests check the input-pin semantics (pull resistors, remembered levels), the
command handler, and the whole path end to end: a driver process plays the
part of the extension and writes commands to the runner's stdin.

Run through the emulator runner:

    python3 .extension/emulator/mock/runner.py test/test_pin_inputs.py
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


def events_of(func):
    """Run ``func`` and return the emulator events it emitted.

    Args:
        func (callable): Zero-argument callable.

    Returns:
        list[dict]: Events reported to registered reporters, in order.
    """
    import state
    seen = []
    state.set_reporter(seen.append)
    try:
        func()
    finally:
        state.clear_reporters()
    return seen


# ---------------------------------------------------------- input semantics
def test_unpressed_input_levels_follow_the_pull_resistor():
    """A pull-up input reads 1, pull-down and floating inputs read 0."""
    from machine import Pin
    assert Pin(14, Pin.IN, Pin.PULL_UP).value() == 1, "pull-up idles high"
    assert Pin(15, Pin.IN, Pin.PULL_DOWN).value() == 0
    assert Pin(16, Pin.IN).value() == 0
    assert Pin(17, Pin.OUT).value() == 0, "outputs are unaffected"


def test_pin_register_event_reports_the_pull():
    """pin_register carries the pull so the panel knows which level means pressed."""
    from machine import Pin
    events = events_of(lambda: (Pin(14, Pin.IN, Pin.PULL_UP), Pin(15, Pin.IN, Pin.PULL_DOWN),
                                Pin(16, Pin.IN)))
    reg = {e["pin"]: e for e in events if e["type"] == "pin_register"}
    assert (reg["14"]["pull"], reg["14"]["value"]) == ("UP", 1)
    assert (reg["15"]["pull"], reg["15"]["value"]) == ("DOWN", 0)
    assert "pull" not in reg["16"]


def test_reconfiguring_a_pin_re_announces_it():
    """init()/pull()/mode() change what the panel shows, so they re-register."""
    from machine import Pin
    pin = Pin(14, Pin.IN)
    events = events_of(lambda: pin.init(Pin.IN, Pin.PULL_UP))
    reg = [e for e in events if e["type"] == "pin_register"][-1]
    assert reg["pull"] == "UP" and reg["value"] == 1 and pin.value() == 1
    events = events_of(lambda: pin.pull(Pin.PULL_DOWN))
    assert [e for e in events if e["type"] == "pin_register"][-1]["pull"] == "DOWN"
    events = events_of(lambda: pin.mode(Pin.OUT))
    assert [e for e in events if e["type"] == "pin_register"][-1]["mode"] == "OUT"


# ---------------------------------------------------------- command handler
def test_pin_input_command_changes_the_level_and_fires_the_interrupt():
    """A pin_input command holds the pin low and runs its falling-edge handler."""
    import runner
    from machine import Pin
    button = Pin(14, Pin.IN, Pin.PULL_UP)
    seen = []
    button.irq(lambda p: seen.append(p.value()), Pin.IRQ_FALLING)
    assert runner.apply_command({"type": "pin_input", "pin": "14", "value": 0}) is True
    assert button.value() == 0 and seen == [0]
    runner.apply_command({"type": "pin_input", "pin": "14", "value": 1})
    assert button.value() == 1 and seen == [0], "release is a rising edge"


def test_input_events_are_reported_as_input_updates():
    """The panel is sent a pin_update with mode IN so it shows an input, not an output."""
    import runner
    from machine import Pin
    Pin(14, Pin.IN, Pin.PULL_UP)
    events = events_of(lambda: runner.apply_command({"type": "pin_input", "pin": 14, "value": 0}))
    updates = [e for e in events if e["type"] == "pin_update"]
    assert updates and updates[-1]["value"] == 0 and updates[-1]["mode"] == "IN"


def test_output_pins_ignore_the_panel():
    """A pin the script drives as an output cannot be forced from outside."""
    import runner
    from machine import Pin
    led = Pin(25, Pin.OUT)
    led.value(1)
    runner.apply_command({"type": "pin_input", "pin": "25", "value": 0})
    assert led.value() == 1


def test_level_is_remembered_for_pins_created_later():
    """A button held before the script creates the pin is still held when it does."""
    import runner
    runner.apply_command({"type": "pin_input", "pin": "20", "value": 0})
    from machine import Pin
    assert Pin(20, Pin.IN, Pin.PULL_UP).value() == 0
    runner.apply_command({"type": "pin_input", "pin": "20", "value": 1})
    assert Pin(20, Pin.IN, Pin.PULL_UP).value() == 1


def test_rejects_malformed_commands():
    """Unknown types, bad pins and non-binary values are refused."""
    import runner
    for bad in (None, [], {}, {"type": "boom"}, {"type": "pin_input", "pin": "1", "value": 2},
                {"type": "pin_input", "pin": None, "value": 1},
                {"type": "pin_input", "pin": "1"}, {"type": "pin_input", "pin": "1", "value": "0"}):
        assert runner.apply_command(bad) is False, bad


# ------------------------------------------------------------- end to end
_BUTTON_SCRIPT = """
import time
from machine import Pin
button = Pin(14, Pin.IN, Pin.PULL_UP)
presses = []
button.irq(lambda p: presses.append(p.value()), Pin.IRQ_FALLING)
print("ready value=%d" % button.value(), flush=True)
deadline = time.monotonic() + 15
while len(presses) < 2 and time.monotonic() < deadline:
    time.sleep(0.01)
print("presses", len(presses), "value", button.value(), flush=True)
"""


def start_runner(script, extra_env=None):
    """Start the emulator on ``script`` with the command channel enabled.

    Args:
        script (str): Python source.
        extra_env (dict | None): Extra environment variables.

    Returns:
        tuple[subprocess.Popen, str]: The process and the temp directory path.
    """
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "probe.py")
    with open(path, "w") as handle:
        handle.write(script)
    env = dict(os.environ, EMULATOR_STDIN_COMMANDS="1")
    env.update(extra_env or {})
    proc = subprocess.Popen([sys.executable, _RUNNER, path], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    return proc, tmp


def read_until(proc, text, timeout=15):
    """Read the process's stdout until a line containing ``text`` appears.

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


def send(proc, **command):
    """Write one panel command to the emulator's stdin.

    Args:
        proc (subprocess.Popen): Running emulator.
        **command: Fields of the command.
    """
    proc.stdin.write(PREFIX + json.dumps(command) + "\n")
    proc.stdin.flush()


def test_button_presses_reach_a_running_script():
    """Commands written to stdin press and release a button in a running script."""
    proc, _ = start_runner(_BUTTON_SCRIPT)
    try:
        assert read_until(proc, "ready").endswith("value=1"), "pull-up idles high"
        proc.stdin.write("an ordinary line that must be ignored\n")
        proc.stdin.write(PREFIX + "{not json\n")
        send(proc, type="pin_input", pin="14", value=0)   # press
        send(proc, type="pin_input", pin="14", value=1)   # release
        send(proc, type="pin_input", pin="14", value=0)   # press again
        assert read_until(proc, "presses").split() == ["presses", "2", "value", "0"]
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
        # Only the deliberately broken command is reported; the ordinary line is ignored.
        assert proc.stderr.read().count("malformed command") == 1
    finally:
        proc.kill()


def test_a_button_held_before_the_script_creates_the_pin():
    """The panel can set a level while the script is still starting up."""
    script = """
import time
print("early", flush=True)
time.sleep(1.0)
from machine import Pin
print("value", Pin(14, Pin.IN, Pin.PULL_UP).value(), flush=True)
"""
    proc, _ = start_runner(script)
    try:
        read_until(proc, "early")
        send(proc, type="pin_input", pin="14", value=0)
        assert read_until(proc, "value").split() == ["value", "0"]
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
    finally:
        proc.kill()


def test_without_the_opt_in_stdin_is_never_read():
    """A plain run ignores stdin, so a script's own input() is not disturbed."""
    script = "line = input()\nprint('got', line)\n"
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "probe.py")
        with open(path, "w") as handle:
            handle.write(script)
        env = {k: v for k, v in os.environ.items() if k != "EMULATOR_STDIN_COMMANDS"}
        proc = subprocess.run([sys.executable, _RUNNER, path], input=PREFIX + '{"type":"pin_input"}\n',
                              capture_output=True, text=True, env=env, timeout=60)
    assert "got " + PREFIX in proc.stdout, proc.stdout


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
