"""Tests for Timer callbacks and Pin interrupts in the emulator.

Timers run on background threads and pin handlers fire when a pin changes, so
these tests check real behaviour: callbacks fire at the right rate, stop when
told to, survive exceptions, are held back by ``disable_irq()``, and never
corrupt the event stream the VS Code extension reads from stdout.

Run through the emulator runner:

    python3 .extension/emulator/mock/runner.py test/test_interrupts.py
"""

import io
import json
import os
import subprocess
import sys
import threading
import time

_RUNNER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".extension", "emulator", "mock", "runner.py",
)


def wait_until(predicate, timeout=3.0):
    """Poll ``predicate`` until it is true or ``timeout`` seconds pass.

    Args:
        predicate (callable): Zero-argument condition.
        timeout (float): Seconds to wait.

    Returns:
        bool: Whether the condition became true.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def raises(exc_type, func, *args):
    """Assert that ``func(*args)`` raises ``exc_type``.

    Args:
        exc_type (type): Expected exception class.
        func (callable): Callable to invoke.
        *args: Positional arguments for ``func``.
    """
    try:
        func(*args)
    except exc_type:
        return
    raise AssertionError("{} not raised".format(exc_type.__name__))


# ------------------------------------------------------------------- Timer
def test_periodic_timer_fires_at_its_period():
    """A 20 ms periodic timer ticks about 10 times in 200 ms."""
    from machine import Timer
    ticks = []
    timer = Timer(-1, period=20, callback=lambda t: ticks.append(time.monotonic()))
    time.sleep(0.2)
    timer.deinit()
    assert 7 <= len(ticks) <= 12, "expected about 10 ticks, got {}".format(len(ticks))
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert 0.012 < sum(gaps) / len(gaps) < 0.035, "average gap {:.4f}s".format(sum(gaps) / len(gaps))


def test_timer_callback_receives_the_timer():
    """The callback is called with the Timer object."""
    from machine import Timer
    seen = []
    timer = Timer(-1, period=10, callback=lambda t: seen.append(t))
    assert wait_until(lambda: seen)
    timer.deinit()
    assert seen[0] is timer


def test_one_shot_fires_once_then_stops():
    """A ONE_SHOT timer fires exactly once and then reports as finished."""
    import machine
    from machine import Timer
    hits = []
    timer = Timer(-1, mode=Timer.ONE_SHOT, period=20, callback=lambda t: hits.append(1))
    assert wait_until(lambda: hits)
    time.sleep(0.1)
    assert hits == [1], "fired {} times".format(len(hits))
    assert wait_until(lambda: timer not in machine._active_timers)
    assert machine._has_active_timers() is False or timer not in machine._active_timers


def test_freq_takes_priority_over_period():
    """When both are given, ``freq`` wins (as documented)."""
    from machine import Timer
    hits = []
    timer = Timer(-1, freq=100, period=1000, callback=lambda t: hits.append(1))
    time.sleep(0.2)
    timer.deinit()
    assert len(hits) >= 8, "freq=100 should give ~20 ticks, got {}".format(len(hits))


def test_deinit_stops_the_timer():
    """After deinit() no further callbacks run, even from a pending tick."""
    from machine import Timer
    hits = []
    timer = Timer(-1, period=10, callback=lambda t: hits.append(1))
    assert wait_until(lambda: len(hits) >= 3)
    timer.deinit()
    frozen = len(hits)
    time.sleep(0.15)
    assert len(hits) == frozen, "timer kept firing after deinit()"
    assert timer._callback is None


def test_reinit_replaces_the_running_timer():
    """init() on a running timer stops the old schedule and starts the new one."""
    from machine import Timer
    old, new = [], []
    timer = Timer(-1, period=10, callback=lambda t: old.append(1))
    assert wait_until(lambda: old)
    timer.init(period=10, callback=lambda t: new.append(1))
    stale = len(old)
    assert wait_until(lambda: len(new) >= 3)
    assert len(old) <= stale + 1, "old callback kept running after re-init"
    timer.deinit()


def test_timer_without_period_never_fires():
    """init() with neither freq nor period configures the timer but starts nothing."""
    from machine import Timer
    hits = []
    timer = Timer(-1)
    timer.init(callback=lambda t: hits.append(1))
    time.sleep(0.1)
    assert hits == []
    timer.deinit()


def test_callback_exception_is_reported_and_timer_continues():
    """An exception prints MicroPython's message and the timer keeps ticking."""
    from machine import Timer
    hits = []

    def flaky(timer):
        """Raise on the first tick, then count."""
        hits.append(1)
        if len(hits) == 1:
            raise RuntimeError("boom")

    captured = io.StringIO()
    previous, sys.stderr = sys.stderr, captured
    try:
        timer = Timer(-1, period=10, callback=flaky)
        assert wait_until(lambda: len(hits) >= 3)
        timer.deinit()
    finally:
        sys.stderr = previous
    text = captured.getvalue()
    assert "Uncaught exception in Timer(-1) callback handler" in text and "boom" in text, text


def test_slow_callback_skips_ticks_instead_of_queueing():
    """A callback slower than the period causes skipped ticks, not a backlog."""
    from machine import Timer
    hits = []

    def slow(timer):
        """Take five times longer than the period."""
        hits.append(1)
        time.sleep(0.05)

    timer = Timer(-1, period=10, callback=slow)
    time.sleep(0.4)
    timer.deinit()
    assert 3 <= len(hits) <= 9, "{} calls in 0.4s for a 50ms callback".format(len(hits))


def test_timer_callbacks_never_overlap():
    """Two timers' callbacks are serialised, like interrupts on one core."""
    from machine import Timer
    inside = []
    overlaps = []

    def work(timer):
        """Detect another callback running at the same time."""
        if inside:
            overlaps.append(1)
        inside.append(1)
        time.sleep(0.01)
        inside.pop()

    first = Timer(-1, period=7, callback=work)
    second = Timer(-1, period=11, callback=work)
    time.sleep(0.3)
    first.deinit()
    second.deinit()
    assert overlaps == [], "{} overlapping callbacks".format(len(overlaps))


def test_reset_stops_all_timers():
    """machine.reset() ends every running timer."""
    import machine
    hits = []
    machine.Timer(-1, period=10, callback=lambda t: hits.append(1))
    assert machine._has_active_timers()
    try:
        machine.soft_reset()
    except SystemExit:
        pass
    assert not machine._has_active_timers()
    frozen = len(hits)
    time.sleep(0.1)
    assert len(hits) <= frozen + 1


# ------------------------------------------------------------- disable_irq
def test_disable_irq_holds_back_and_coalesces_timer_ticks():
    """Callbacks wait while interrupts are disabled, then run once on enable."""
    import machine
    from machine import Timer
    hits = []
    timer = Timer(-1, period=10, callback=lambda t: hits.append(1))
    assert wait_until(lambda: hits)
    saved = machine.disable_irq()
    time.sleep(0.05)  # let an in-flight tick finish
    frozen = len(hits)
    time.sleep(0.15)
    assert len(hits) == frozen, "callback ran with interrupts disabled"
    machine.enable_irq(saved)
    assert len(hits) == frozen + 1, "held ticks must coalesce into one on enable"
    timer.deinit()


def test_pending_tick_of_a_replaced_timer_is_discarded():
    """A tick queued before re-init() must not call the new callback early."""
    import machine
    from machine import Timer
    old, new = [], []
    saved = machine.disable_irq()
    try:
        timer = Timer(-1, period=10, callback=lambda t: old.append(1))
        time.sleep(0.06)  # a tick is now held back, waiting for enable_irq()
        timer.init(period=60000, callback=lambda t: new.append(1))
    finally:
        machine.enable_irq(saved)
    assert old == [] and new == [], "stale tick ran: old={} new={}".format(old, new)
    timer.deinit()


def test_disable_irq_nesting_restores_previous_state():
    """Nested disable/enable keeps interrupts off until the outermost enable."""
    import machine
    outer = machine.disable_irq()
    inner = machine.disable_irq()
    assert (outer, inner) == (0, 1)
    machine.enable_irq(inner)
    assert machine._irq_disabled is True
    machine.enable_irq(outer)
    assert machine._irq_disabled is False


# ------------------------------------------------------------- Pin interrupts
def drive(pin_id, *values):
    """Drive GPIO ``pin_id`` through ``values`` via a separate Pin object.

    Args:
        pin_id (int): GPIO number.
        *values (int): Levels to apply in order.
    """
    from machine import Pin
    pin = Pin(pin_id, Pin.OUT)
    for value in values:
        pin.value(value)


def test_rising_edge_interrupt():
    """IRQ_RISING fires on 0->1 only, with the Pin and flags()."""
    from machine import Pin
    seen = []
    pin = Pin(10, Pin.IN)
    irq = pin.irq(lambda p: seen.append((p, irq.flags())), Pin.IRQ_RISING)
    drive(10, 0, 1, 1, 0, 1)
    assert [flag for _, flag in seen] == [Pin.IRQ_RISING] * 2
    assert all(p is pin for p, _ in seen), "handler gets the Pin it was set on"


def test_falling_and_both_edges():
    """IRQ_FALLING fires on 1->0; the default trigger fires on both."""
    from machine import Pin
    falling, both = [], []
    Pin(11, Pin.IN).irq(lambda p: falling.append(1), Pin.IRQ_FALLING)
    Pin(12, Pin.IN).irq(lambda p: both.append(1))
    drive(11, 1, 0, 1, 0)
    drive(12, 1, 0, 1, 0)
    assert len(falling) == 2 and len(both) == 4


def test_level_triggers_fire_on_entering_the_level():
    """IRQ_HIGH_LEVEL/IRQ_LOW_LEVEL fire when the pin changes to that level."""
    from machine import Pin
    high, low = [], []
    Pin(13, Pin.IN).irq(lambda p: high.append(1), Pin.IRQ_HIGH_LEVEL)
    Pin(14, Pin.IN).irq(lambda p: low.append(1), Pin.IRQ_LOW_LEVEL)
    drive(13, 1, 0, 1)
    drive(14, 1, 0)
    assert len(high) == 2 and len(low) == 1


def test_no_interrupt_without_a_change_or_on_read():
    """Re-writing the same level and reading the pin never fire the handler."""
    from machine import Pin
    seen = []
    pin = Pin(15, Pin.IN)
    pin.irq(lambda p: seen.append(1))
    drive(15, 0, 0)
    pin.value()
    pin.value()
    assert seen == []


def test_clearing_and_replacing_handlers():
    """irq(None) clears; a new handler replaces the old one for that GPIO."""
    from machine import Pin
    first, second = [], []
    pin = Pin(16, Pin.IN)
    pin.irq(lambda p: first.append(1))
    Pin(16, Pin.IN).irq(lambda p: second.append(1))
    drive(16, 1)
    assert first == [] and second == [1], "interrupt belongs to the GPIO, not the object"
    Pin(16, Pin.IN).irq(None)
    drive(16, 0)
    assert second == [1]


def test_handler_exception_disables_the_handler():
    """As in MicroPython, an exception prints a message and disables the IRQ."""
    from machine import Pin
    calls = []

    def bad(pin):
        """Always raise."""
        calls.append(1)
        raise ValueError("bad handler")

    captured = io.StringIO()
    previous, sys.stderr = sys.stderr, captured
    try:
        Pin(17, Pin.IN).irq(bad)
        drive(17, 1, 0, 1)
    finally:
        sys.stderr = previous
    assert calls == [1], "handler must not run again after it raised"
    assert "Uncaught exception in IRQ callback handler" in captured.getvalue()


def test_handler_cannot_reenter_itself():
    """A handler that drives its own pin does not recurse."""
    from machine import Pin
    depth, seen = [0], []

    def handler(pin):
        """Toggle the pin we were triggered by."""
        depth[0] += 1
        assert depth[0] == 1, "re-entered"
        seen.append(1)
        drive(18, 0)
        depth[0] -= 1

    Pin(18, Pin.IN).irq(handler, Pin.IRQ_RISING)
    drive(18, 1)
    assert seen == [1]


def test_state_level_input_change_fires_the_interrupt():
    """An input change made through the state module (webview/tests) interrupts."""
    import state
    from machine import Pin
    seen = []
    Pin(19, Pin.IN).irq(lambda p: seen.append(p.value()), Pin.IRQ_RISING)
    state.update_pin("19", 1, "IN")
    assert seen == [1]


def test_reset_clears_pin_interrupts():
    """state.reset() drops all registered pin interrupts."""
    import state
    from machine import Pin
    seen = []
    Pin(20, Pin.IN).irq(lambda p: seen.append(1))
    state.reset()
    drive(20, 1)
    assert seen == []


def test_disable_irq_defers_pin_interrupts():
    """Pin handlers wait for enable_irq() and coalesce per pin."""
    import machine
    from machine import Pin
    seen = []
    Pin(21, Pin.IN).irq(lambda p: seen.append(1))
    saved = machine.disable_irq()
    drive(21, 1, 0, 1, 0)
    assert seen == [], "handler ran with interrupts disabled"
    machine.enable_irq(saved)
    assert seen == [1], "one latched interrupt per pin on enable"


def test_timer_callback_can_trigger_a_pin_interrupt():
    """A pin driven from a Timer callback interrupts, on the timer's thread."""
    from machine import Pin, Timer
    seen = []
    Pin(22, Pin.IN).irq(lambda p: seen.append(threading.current_thread().name), Pin.IRQ_RISING)
    out = Pin(22, Pin.OUT)
    level = [0]

    def blink(timer):
        """Toggle the output pin."""
        level[0] ^= 1
        out.value(level[0])

    timer = Timer(-1, period=10, callback=blink)
    assert wait_until(lambda: len(seen) >= 3)
    timer.deinit()
    assert all(name.startswith("emulated-Timer") for name in seen), seen


# ------------------------------------------------- process-level behaviour
def run_runner(script, env=None, args=()):
    """Run ``script`` through the emulator in a fresh process.

    Args:
        script (str): Python source for the script.
        env (dict | None): Extra environment variables.
        args (tuple): Extra runner arguments.

    Returns:
        tuple[int, str, list[str]]: Exit code, non-event stdout, raw stdout lines.
    """
    import tempfile
    full_env = dict(os.environ)
    full_env.pop("EMULATOR_WAIT_FOR_TIMERS", None)
    full_env.update(env or {})
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "probe.py")
        with open(path, "w") as handle:
            handle.write(script)
        proc = subprocess.run([sys.executable, _RUNNER, path, *args], capture_output=True,
                              text=True, env=full_env, timeout=60)
    lines = proc.stdout.splitlines()
    plain = "\n".join(line for line in lines if not line.startswith("__EMU__"))
    return proc.returncode, plain, lines


_TICK_SCRIPT = """
from machine import Timer
n = [0]
def tick(t):
    n[0] += 1
    print("tick", n[0], flush=True)
    if n[0] == 3:
        t.deinit()
Timer(-1, period=40, callback=tick)
print("body done", flush=True)
"""


def test_default_run_exits_when_the_script_ends():
    """Without the opt-in, a script that only starts a timer exits at once (CI-safe)."""
    code, out, _ = run_runner(_TICK_SCRIPT)
    assert code == 0 and "body done" in out and "tick" not in out, out


def test_wait_for_timers_keeps_the_run_alive():
    """With EMULATOR_WAIT_FOR_TIMERS=1 the run lasts until the timers stop."""
    code, out, _ = run_runner(_TICK_SCRIPT, env={"EMULATOR_WAIT_FOR_TIMERS": "1"})
    assert code == 0 and out.split() == ["body", "done", "tick", "1", "tick", "2", "tick", "3"], out
    code, out, _ = run_runner(_TICK_SCRIPT, args=("--wait-for-timers",))
    assert out.count("tick") == 3


def test_max_ticks_never_waits_for_timers():
    """--max-ticks wins over the wait, so a never-ending timer cannot hang CI."""
    script = "from machine import Timer\nTimer(-1, period=50, callback=lambda t: None)\n"
    started = time.monotonic()
    code, _, _ = run_runner(script, env={"EMULATOR_WAIT_FOR_TIMERS": "1"}, args=("--max-ticks", "5"))
    assert code == 0 and time.monotonic() - started < 20


def test_event_stream_stays_valid_under_concurrent_threads():
    """Events from the timer thread and the main thread never interleave mid-line."""
    script = """
from machine import Pin, Timer
import time
a, b = Pin(2, Pin.OUT), Pin(3, Pin.OUT)
n = [0]
def tick(t):
    n[0] ^= 1
    a.value(n[0])
Timer(-1, period=1, callback=tick)
for i in range(1500):
    b.value(i & 1)
    time.sleep(0.0005)
"""
    code, _, lines = run_runner(script)
    assert code == 0
    events = [line for line in lines if "__EMU__" in line]
    assert len(events) > 500
    for line in events:
        assert line.startswith("__EMU__"), "event not at line start: " + line[:60]
        json.loads(line[len("__EMU__"):])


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
