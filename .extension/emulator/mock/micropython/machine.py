"""MicroPython `machine` module emulator for hardware simulation.

This module provides mock implementations of MicroPython's machine module
for running MicroPython code in a standard Python environment.

Compatible with: MicroPython v1.29 (RP2040/RP2350 Raspberry Pi Pico, ESP32)
Last API audit: November 2026 (v1.24-v1.29 release notes + v1.29 docs)

See: https://docs.micropython.org/en/latest/library/machine.html
"""
from __future__ import annotations

from typing import Callable, Optional, Union
import random
import sys
import threading
import traceback

import state

# --------------------------------------------------------------------------
# Interrupt machinery shared by Timer callbacks and Pin interrupts.
#
# On a board, interrupt handlers run between bytecodes of the main program and
# never overlap each other. The emulator runs Timer callbacks on background
# threads and Pin handlers synchronously in whichever thread changed the pin,
# so every handler is funnelled through `_dispatch`, which serialises them and
# holds them back while interrupts are disabled with `machine.disable_irq()`.
# --------------------------------------------------------------------------
_irq_lock = threading.RLock()
_irq_disabled = False
_irq_pending: list = []


def _dispatch(callback: Callable[[], None], key=None) -> None:
    """Run an interrupt handler now, or queue it while interrupts are disabled.

    Hardware latches at most one pending interrupt per source, so a callback
    queued with the same ``key`` as one already waiting is dropped.

    Args:
        callback: Zero-argument callable that invokes the user's handler.
        key: Identifies the interrupt source (for example a Timer or a pin).
    """
    with _irq_lock:
        if _irq_disabled:
            if key is None or all(k != key for k, _ in _irq_pending):
                _irq_pending.append((key, callback))
        else:
            callback()


def _report_uncaught(what: str) -> None:
    """Print MicroPython's message and traceback for an exception in a handler.

    Args:
        what: Description such as ``"IRQ callback handler"``.
    """
    sys.stderr.write("Uncaught exception in {}\n".format(what))
    traceback.print_exc(file=sys.stderr)
    sys.stderr.flush()


class _IRQ:
    """Object returned by ``irq()`` methods (see ``UART.irq`` and friends).

    Mirrors MicroPython's irq object: ``flags()`` reports which trigger(s)
    caused the most recent handler call.
    """

    def __init__(self, owner: object) -> None:
        """Bind the irq object to the peripheral that owns it.

        Args:
            owner: Peripheral whose ``_irq_flags`` this object reports.
        """
        self._owner = owner

    def flags(self) -> int:
        """Return the trigger flags that caused the last handler call."""
        return getattr(self._owner, "_irq_flags", 0)


class _IrqMixin:
    """Handler registration and dispatch shared by IRQ-capable peripherals."""

    _irq_handler: Optional[Callable] = None
    _irq_trigger: int = 0
    _irq_flags: int = 0
    _irq_active: bool = False

    def _set_irq(self, handler: Optional[Callable], trigger: int) -> _IRQ:
        """Register (or clear, with ``handler=None``) the IRQ handler.

        Args:
            handler: Callable taking the peripheral, or None to disable.
            trigger: Bit mask of events that should call the handler.

        Returns:
            _IRQ: The irq object for this peripheral.
        """
        self._irq_handler = handler
        self._irq_trigger = trigger
        return _IRQ(self)

    def _fire_irq(self, flags: int) -> None:
        """Call the handler if ``flags`` intersects the registered trigger.

        A handler is never re-entered by an event it raises itself, matching
        real hardware where the interrupt is masked while its handler runs.

        Args:
            flags: Bit mask of events that just occurred.
        """
        matched = flags & self._irq_trigger
        if not matched or self._irq_handler is None or self._irq_active:
            return
        self._irq_flags = matched
        self._irq_active = True
        try:
            self._irq_handler(self)
        finally:
            self._irq_active = False


class Pin:
    """Pin implementation for GPIO control."""

    IN = 0
    OUT = 1
    PULL_UP = 2
    PULL_DOWN = 3
    IRQ_RISING = 1
    IRQ_FALLING = 2
    # Level-triggered IRQ constants exist on RP2 / ESP32 ports and on real
    # MicroPython are powers of two in the same bitfield as IRQ_RISING.
    IRQ_LOW_LEVEL = 4
    IRQ_HIGH_LEVEL = 8

    # Additional modes and drive strengths from the docs. Their numeric
    # values are port-specific; the emulator only needs them distinct.
    OPEN_DRAIN = 4
    ALT = 5
    ALT_OPEN_DRAIN = 6
    ANALOG = 7
    DRIVE_0 = 0
    DRIVE_1 = 1
    DRIVE_2 = 2

    _MODE_NAMES = {
        IN: "IN",
        OUT: "OUT",
        PULL_UP: "PULL_UP",
        PULL_DOWN: "PULL_DOWN",
        OPEN_DRAIN: "OPEN_DRAIN",
        ALT: "ALT",
        ALT_OPEN_DRAIN: "ALT_OPEN_DRAIN",
        ANALOG: "ANALOG",
    }

    # Map special pin names to their GPIO numbers for different boards
    # MicroPython allows Pin("LED", Pin.OUT) to access the onboard LED
    # See: https://docs.micropython.org/en/latest/library/machine.Pin.html
    _SPECIAL_PINS = {
        # Raspberry Pi Pico (non-W) - onboard LED is GPIO25
        "LED": "LED",  # Keep as "LED" for display, but mark as special
        # Alternative names that MicroPython accepts
        "led": "LED",
    }

    def __init__(
        self,
        id: Union[int, str],
        mode: int = OUT,
        pull: Optional[int] = None,
        value: Optional[int] = None,
    ) -> None:
        """Create a Pin object for GPIO control.

        Args:
            id: GPIO pin number or special name (e.g., "LED").
            mode: Pin.IN or Pin.OUT.
            pull: Optional pull resistor: Pin.PULL_UP or Pin.PULL_DOWN.
            value: Optional initial output value (0 or 1).
        """
        # Handle special pin names like "LED"
        if isinstance(id, str):
            self._id = self._SPECIAL_PINS.get(id, id)
        else:
            self._id = str(id)
        self._mode = mode
        self._pull = pull
        self._value = 0
        self._irq_handler: Optional[Callable[["Pin"], None]] = None
        self._irq_trigger = 0
        self._irq_flags = 0
        self._irq_active = False

        _PIN_OBJECTS[self._id] = self
        state.register_pin(
            self._id, self._mode_name,
            value if value is not None else self._input_level(),
            _PULL_NAMES.get(self._pull),
        )
        if value is not None:
            self.value(value)

    def _input_level(self) -> int:
        """Return the level this pin reads when the script is not driving it.

        An input starts at the level the panel last forced it to, otherwise at
        its pull resistor's level (a pull-up reads 1, anything else 0). Pins
        that are not inputs read 0.
        """
        if self._mode != Pin.IN:
            return 0
        forced = state.get_external_input(self._id)
        if forced is not None:
            return forced
        return 1 if self._pull == Pin.PULL_UP else 0

    def _reregister(self) -> None:
        """Re-announce the pin after its mode or pull changed (keeps its level)."""
        level = self._input_level() if self._mode == Pin.IN else state.get_pin_value(self._id)
        state.register_pin(self._id, self._mode_name, level, _PULL_NAMES.get(self._pull))

    @property
    def _mode_name(self) -> str:
        """Return the human-readable name (e.g. "IN", "OUT") of the pin's current mode."""
        return self._MODE_NAMES.get(self._mode, "OUT")

    def value(self, val: Optional[int] = None) -> int:
        """Get or set the pin value.

        Args:
            val: If provided, set pin to 0 or 1. If None, read current value.

        Returns:
            int: The current pin value (0 or 1).
        """
        if val is None:
            # Reading pin value - emit with IN mode
            current = state.get_pin_value(self._id)
            state.update_pin(self._id, current, "IN")
            return current

        self._value = 1 if val else 0
        state.update_pin(self._id, self._value, "OUT")
        return self._value

    def on(self) -> None:
        """Set pin output to high (1)."""
        self.value(1)

    def off(self) -> None:
        """Set pin output to low (0)."""
        self.value(0)

    def low(self) -> None:
        """Set pin to low (alias for off())."""
        self.value(0)

    def high(self) -> None:
        """Set pin to high (alias for on())."""
        self.value(1)

    def toggle(self) -> None:
        """Toggle pin output between high and low."""
        self.value(0 if self._value else 1)

    def init(
        self,
        mode: int = -1,
        pull: Optional[int] = None,
        value: Optional[int] = None,
        drive: int = 0,
        alt: int = -1,
    ) -> None:
        """Reinitialize the pin with new settings."""
        if mode != -1:
            self._mode = mode
        if pull is not None:
            self._pull = pull
        self._reregister()
        if value is not None:
            self.value(value)
        # drive and alt are ignored in emulator

    def mode(self, mode: Optional[int] = None) -> Optional[int]:
        """Get or set the pin mode."""
        if mode is None:
            return self._mode
        self._mode = mode
        self._reregister()
        return None

    def pull(self, pull: Optional[int] = None) -> Optional[int]:
        """Get or set the pull resistor."""
        if pull is None:
            return self._pull
        self._pull = pull
        self._reregister()
        return None

    def drive(self, drive: Optional[int] = None) -> Optional[int]:
        """Get or set the drive strength (ignored in emulator)."""
        return 0

    def irq(
        self,
        handler: Optional[Callable[["Pin"], None]] = None,
        trigger: int = IRQ_RISING | IRQ_FALLING,
        *,
        priority: int = 1,
        wake: Optional[int] = None,
        hard: bool = False,
    ) -> "_IRQ":
        """Register an interrupt handler for pin state changes.

        Args:
            handler: Callback receiving the Pin instance, or None to clear.
            trigger: Bitmask of Pin.IRQ_RISING and/or Pin.IRQ_FALLING.
            priority: Interrupt priority (accepted, no effect).
            wake: Power mode to wake from (``machine.IDLE``/``SLEEP``/
                ``DEEPSLEEP``); accepted, no effect.
            hard: Request a hard interrupt (accepted, no effect).

        Returns:
            _IRQ: Object whose ``flags()`` reports the triggering event.
        """
        self._irq_handler = handler
        self._irq_trigger = trigger
        if handler is None:
            _PIN_IRQS.pop(self._id, None)
        else:
            # The interrupt belongs to the GPIO, not to this Python object:
            # another Pin object for the same number replaces/clears it.
            _PIN_IRQS[self._id] = self
        return _IRQ(self)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        """Return a debug string showing the pin's id, mode, value, and pull."""
        return (
            f"<Pin id={self._id} mode={self._mode_name} value={self._value} "
            f"pull={self._pull}>"
        )


# Pin objects that currently have an interrupt handler, keyed by GPIO id.
_PIN_IRQS: dict = {}
# The most recently created Pin object for each GPIO id.
_PIN_OBJECTS: dict = {}
# Pull resistor names sent to the panel in pin_register events.
_PULL_NAMES = {Pin.PULL_UP: "UP", Pin.PULL_DOWN: "DOWN"}


def _apply_pin_input(pin_id: str) -> bool:
    """Apply the level an outside source holds ``pin_id`` at, if it is an input.

    The panel's buttons call this (through the runner) to simulate wiring a
    button or switch to the pin. A pin driven as an output ignores it, and the
    change fires the pin's interrupt like any other level change.

    Args:
        pin_id: GPIO id string.

    Returns:
        bool: True if the pin exists and is an input, so the level was applied.
    """
    pin = _PIN_OBJECTS.get(pin_id)
    forced = state.get_external_input(pin_id)
    if pin is None or forced is None or pin._mode != Pin.IN:
        return False
    state.update_pin(pin_id, forced, "IN")
    return True


def _call_pin_handler(pin: "Pin") -> None:
    """Invoke ``pin``'s handler once, as the interrupt controller would.

    A handler is not re-entered by its own pin. As in MicroPython, an
    exception prints a message and disables the handler.

    Args:
        pin: The Pin object the handler was registered on.
    """
    handler = pin._irq_handler
    if handler is None or pin._irq_active:
        return
    pin._irq_active = True
    try:
        handler(pin)
    except Exception:
        _report_uncaught("IRQ callback handler")
        pin._irq_handler = None
        _PIN_IRQS.pop(pin._id, None)
    finally:
        pin._irq_active = False


def _on_pin_change(identifier: str, old: int, new: int) -> None:
    """Fire the pin interrupt for a value change (state-module observer).

    Edge triggers fire on the matching transition; level triggers fire when
    the pin changes to that level. (A held level does not re-fire, unlike
    hardware, so a handler cannot starve the emulated program.)

    Args:
        identifier: GPIO id string.
        old: Previous value (0 or 1).
        new: New value (0 or 1).
    """
    pin = _PIN_IRQS.get(identifier)
    if pin is None or pin._irq_handler is None:
        return
    trigger = pin._irq_trigger
    matched = 0
    if new:
        matched |= trigger & (Pin.IRQ_RISING | Pin.IRQ_HIGH_LEVEL)
    else:
        matched |= trigger & (Pin.IRQ_FALLING | Pin.IRQ_LOW_LEVEL)
    if matched:
        pin._irq_flags = matched
        _dispatch(lambda: _call_pin_handler(pin), key=("pin", identifier))


def _reset_pin_irqs() -> None:
    """Forget every pin interrupt and Pin object (called from ``state.reset()``)."""
    _PIN_IRQS.clear()
    _PIN_OBJECTS.clear()


state.add_pin_observer(_on_pin_change)
state.add_reset_hook(_reset_pin_irqs)


class PWM:
    """PWM (Pulse Width Modulation) implementation."""

    def __init__(
        self,
        pin: Pin,
        freq: int = 1000,
        duty_u16: int = 0,
    ) -> None:
        """Create a PWM object on a pin.

        Args:
            pin: Pin object to attach PWM to.
            freq: PWM frequency in Hz.
            duty_u16: 16-bit duty cycle value (0-65535).
        """
        self._pin = pin
        self._freq = freq
        self._duty_u16 = duty_u16
        self._active = True
        state.emit_pwm_init(pin._id, freq, duty_u16)
        state.emit_pwm_update(pin._id, freq, duty_u16)

    def init(
        self,
        *,
        freq: int = 0,
        duty_u16: int = 0,
        duty_ns: int = 0,
    ) -> None:
        """Reinitialize the PWM with new settings."""
        if freq > 0:
            self._freq = freq
        if duty_u16 > 0:
            self._duty_u16 = duty_u16
        elif duty_ns > 0:
            period_ns = 1_000_000_000 // self._freq if self._freq > 0 else 1
            self._duty_u16 = (duty_ns * 65535) // period_ns
        state.emit_pwm_update(self._pin._id, self._freq, self._duty_u16)

    def freq(self, value: Optional[int] = None) -> Optional[int]:
        """Get or set the PWM frequency.

        Args:
            value: Frequency in Hz. If None, return current frequency.

        Returns:
            int or None: Current frequency when reading, None when setting.
        """
        if value is None:
            return self._freq
        self._freq = value
        state.emit_pwm_freq(self._pin._id, self._freq)
        state.emit_pwm_update(self._pin._id, self._freq, self._duty_u16)
        return None

    def duty_u16(self, value: Optional[int] = None) -> Optional[int]:
        """Get or set the 16-bit duty cycle (0-65535).

        Args:
            value: Duty cycle value. If None, return current value.

        Returns:
            int or None: Current duty cycle when reading, None when setting.
        """
        if value is None:
            return self._duty_u16
        self._duty_u16 = max(0, min(65535, value))
        state.emit_pwm_duty(self._pin._id, self._duty_u16)
        state.emit_pwm_update(self._pin._id, self._freq, self._duty_u16)
        return None

    def duty_ns(self, value: Optional[int] = None) -> Optional[int]:
        """Get or set the duty cycle in nanoseconds.

        Args:
            value: Duty in nanoseconds. If None, return current value.

        Returns:
            int or None: Current duty in ns when reading, None when setting.
        """
        if value is None:
            period_ns = 1_000_000_000 // self._freq if self._freq > 0 else 0
            return (self._duty_u16 * period_ns) // 65535
        period_ns = 1_000_000_000 // self._freq if self._freq > 0 else 1
        self._duty_u16 = (value * 65535) // period_ns
        state.emit_pwm_duty(self._pin._id, self._duty_u16)
        state.emit_pwm_update(self._pin._id, self._freq, self._duty_u16)
        return None

    def deinit(self) -> None:
        """Disable the PWM output and release the pin."""
        self._active = False
        self._duty_u16 = 0
        state.emit_pwm_deinit(self._pin._id)
        state.emit_pwm_update(self._pin._id, self._freq, 0)


class ADC:
    """ADC (Analog to Digital Converter) implementation.
    
    Returns simulated analog readings. Pin 4 is used for internal temperature.
    """

    # Internal temperature sensor is on ADC channel 4
    TEMP_SENSOR = 4

    def __init__(self, pin: Union[Pin, int]) -> None:
        """Create an ADC object for analog reading.

        Args:
            pin: Pin object or integer pin/channel number.
        """
        if isinstance(pin, Pin):
            self._pin_id = pin._id
        elif isinstance(pin, int) and 0 <= pin <= 3:
            # rp2 accepts ADC channel numbers 0-3 for GP26-GP29. Use the GPIO
            # number so the panel's per-pin ADC override reaches this object.
            self._pin_id = str(26 + pin)
        else:
            self._pin_id = str(pin)

        self._simulated_value: Optional[int] = None
        state.emit_event("adc_init", {"pin": self._pin_id})

    def read_u16(self) -> int:
        """Read analog value as 16-bit unsigned integer (0-65535).
        
        If a simulated value is set via state, it returns that value.
        Otherwise, returns a random value simulating sensor noise.
        For temperature sensor (pin 4), returns ~27°C room temperature.
        """
        # Check if webview has set a simulated value
        sim_value = state.get_adc_value(self._pin_id)
        if sim_value is not None:
            value = sim_value
        # Temperature sensor simulation (pin 4 / ADC4)
        elif self._pin_id in ("4", "ADC4", str(self.TEMP_SENSOR)):
            # Simulate ~27°C (room temperature)
            # Formula: T = 27 - (ADC_voltage - 0.706) / 0.001721
            # At 27°C, voltage ≈ 0.706V → ADC reading ≈ 27000
            value = 27000 + random.randint(-500, 500)
        else:
            # Default: return mid-range with some noise
            value = 32768 + random.randint(-1000, 1000)
        
        # Emit read event for visualization
        state.emit_event("adc_read", {
            "pin": self._pin_id,
            "value": value,
            "voltage_mv": (value * 3300) // 65535,
        })
        return value

    def read(self) -> int:
        """Read analog value as 12-bit unsigned integer (0-4095).
        
        Legacy method - converts 16-bit value to 12-bit.
        """
        return self.read_u16() >> 4

    def read_uv(self) -> int:
        """Read analog value in microvolts.
        
        RP2040 has a 3.3V reference and 12-bit ADC.
        Returns voltage in microvolts (0 - 3,300,000).
        """
        # Convert 16-bit reading to microvolts
        # 65535 = 3.3V = 3,300,000 uV
        return (self.read_u16() * 3_300_000) // 65535

    def set_simulated_value(self, value: int) -> None:
        """Set a specific value to be returned by read_u16()."""
        self._simulated_value = value
        state.set_adc_value(self._pin_id, value)


class I2C:
    """I2C bus implementation for emulated device communication.
    
    This is an I2C emulator that logs all transactions and simulates
    device responses. By default, it auto-responds with valid data
    to prevent infinite loops in common patterns like:
    - `while not i2c.scan(): pass`
    - `while device.read() == 0: pass`
    
    Device responses can be configured through the webview panel
    or programmatically via the state module.
    """

    def __init__(
        self,
        id: int = 0,
        *,
        scl: Optional[Pin] = None,
        sda: Optional[Pin] = None,
        freq: int = 400000,
        timeout: int = 50000,
    ) -> None:
        """Create an I2C bus object.

        Args:
            id: I2C bus identifier (0 or 1). Optional since v1.25 on rp2 and
                esp32, where it defaults to the board's default bus.
            scl: Pin object for the SCL (clock) line.
            sda: Pin object for the SDA (data) line.
            freq: SCL clock frequency in Hz.
            timeout: Clock-stretch timeout in microseconds.
        """
        self._id = id
        self._scl = scl
        self._sda = sda
        self._freq = freq
        self._timeout = timeout
        state.emit_event("i2c_init", {
            "id": id,
            "scl": scl._id if scl else None,
            "sda": sda._id if sda else None,
            "freq": freq,
        })

    def init(
        self,
        scl: Optional[Pin] = None,
        sda: Optional[Pin] = None,
        *,
        freq: int = 400000,
    ) -> None:
        """Re-initialise the bus with new pins and frequency.

        Args:
            scl: Pin object for the SCL (clock) line.
            sda: Pin object for the SDA (data) line.
            freq: SCL clock frequency in Hz.
        """
        self._scl = scl
        self._sda = sda
        self._freq = freq
        state.emit_event("i2c_init", {
            "id": self._id,
            "scl": scl._id if scl else None,
            "sda": sda._id if sda else None,
            "freq": freq,
        })

    def deinit(self) -> None:
        """Turn off the I2C bus."""
        state.emit_event("i2c_deinit", {"id": self._id})

    def readfrom_into(self, addr: int, buf: bytearray, stop: bool = True, /) -> None:
        """Read ``len(buf)`` bytes from device ``addr`` into ``buf``.

        Args:
            addr: 7-bit device address.
            buf: Buffer to fill.
            stop: Send a STOP condition after the transfer.
        """
        data = self.readfrom(addr, len(buf), stop)
        buf[:len(data)] = data

    def scan(self) -> list[int]:
        """Scan for I2C devices. Returns list of addresses found.
        
        If no devices are explicitly configured, returns common device
        addresses to prevent infinite scan loops.
        """
        devices = state.get_i2c_devices(self._id)
        state.emit_event("i2c_scan", {"id": self._id, "devices": devices})
        return devices

    def register_device(self, addr: int) -> None:
        """Register a mock I2C device at the given address.
        
        This makes the device appear in scan() results and allows
        configuring responses for this address.
        """
        state.register_i2c_device(self._id, addr)

    def writeto(self, addr: int, buf: bytes, stop: bool = True) -> int:
        """Write bytes to an I2C device."""
        hex_data = buf.hex()
        state.emit_event("i2c_write", {
            "id": self._id,
            "addr": addr,
            "data": hex_data,
            "stop": stop,
            "scl": self._scl._id if self._scl else None,
            "sda": self._sda._id if self._sda else None,
        })
        return len(buf)

    def readfrom(self, addr: int, nbytes: int, stop: bool = True) -> bytes:
        """Read bytes from an I2C device."""
        # Get response from state (configured via webview)
        response = state.get_i2c_response(self._id, addr, nbytes)
        state.emit_event("i2c_read", {
            "id": self._id,
            "addr": addr,
            "nbytes": nbytes,
            "response": response.hex(),
            "stop": stop,
            "scl": self._scl._id if self._scl else None,
            "sda": self._sda._id if self._sda else None,
        })
        return response

    def writeto_mem(
        self,
        addr: int,
        memaddr: int,
        buf: bytes,
        *,
        addrsize: int = 8,
    ) -> None:
        """Write to a memory address on an I2C device."""
        state.emit_event("i2c_write_mem", {
            "id": self._id,
            "addr": addr,
            "memaddr": memaddr,
            "data": buf.hex(),
            "addrsize": addrsize,
            "scl": self._scl._id if self._scl else None,
            "sda": self._sda._id if self._sda else None,
        })

    def readfrom_mem(
        self,
        addr: int,
        memaddr: int,
        nbytes: int,
        *,
        addrsize: int = 8,
    ) -> bytes:
        """Read from a memory address on an I2C device."""
        response = state.get_i2c_response(self._id, addr, nbytes, memaddr)
        state.emit_event("i2c_read_mem", {
            "id": self._id,
            "addr": addr,
            "memaddr": memaddr,
            "nbytes": nbytes,
            "response": response.hex(),
            "addrsize": addrsize,
            "scl": self._scl._id if self._scl else None,
            "sda": self._sda._id if self._sda else None,
        })
        return response

    def readfrom_mem_into(
        self,
        addr: int,
        memaddr: int,
        buf: bytearray,
        *,
        addrsize: int = 8,
    ) -> None:
        """Read from memory into existing buffer."""
        data = self.readfrom_mem(addr, memaddr, len(buf), addrsize=addrsize)
        buf[:len(data)] = data

    # Low-level I2C primitives
    def start(self) -> None:
        """Generate a START condition on the bus."""
        state.emit_event("i2c_start", {"id": self._id})

    def stop(self) -> None:
        """Generate a STOP condition on the bus."""
        state.emit_event("i2c_stop", {"id": self._id})

    def readinto(self, buf: bytearray, nack: bool = True) -> None:
        """Read bytes into buffer (low-level primitive)."""
        for i in range(len(buf)):
            buf[i] = 0
        state.emit_event("i2c_readinto", {"id": self._id, "nbytes": len(buf), "nack": nack})

    def write(self, buf: bytes) -> int:
        """Write bytes to the bus (low-level primitive)."""
        state.emit_event("i2c_write_raw", {"id": self._id, "data": buf.hex()})
        return len(buf)  # Number of ACKs received

    def writevto(
        self,
        addr: int,
        vector: list,
        stop: bool = True,
    ) -> int:
        """Write multiple buffers to an I2C device (vectored write)."""
        total = 0
        for buf in vector:
            total += len(buf)
        state.emit_event("i2c_writevto", {
            "id": self._id,
            "addr": addr,
            "nbytes": total,
            "stop": stop,
        })
        return total


class SoftI2C(I2C):
    """Software I2C implementation (bit-banging)."""

    def __init__(
        self,
        scl: Pin,
        sda: Pin,
        *,
        freq: int = 400000,
        timeout: int = 50000,
    ) -> None:
        """Create a software (bit-banged) I2C bus.

        Mirrors `machine.SoftI2C` from MicroPython: `scl` and `sda` are
        positional-or-keyword, and `timeout` is the maximum clock-stretch
        wait in microseconds.

        Args:
            scl: Pin used for the clock line.
            sda: Pin used for the data line.
            freq: Target SCL frequency in Hz.
            timeout: Clock-stretch timeout in microseconds.
        """
        super().__init__(0, scl=scl, sda=sda, freq=freq, timeout=timeout)


class SPI:
    """SPI bus implementation stub."""

    MSB = 0
    LSB = 1

    def __init__(
        self,
        id: int = 0,
        baudrate: int = 1000000,
        *,
        polarity: int = 0,
        phase: int = 0,
        bits: int = 8,
        firstbit: int = MSB,
        sck: Optional[Pin] = None,
        mosi: Optional[Pin] = None,
        miso: Optional[Pin] = None,
    ) -> None:
        """Create an SPI bus object.

        Args:
            id: SPI bus identifier. Optional since v1.25 on rp2 (defaults
                to the board's default bus).
            baudrate: Clock rate in Hz.
            polarity: Idle state of SCK (0 or 1).
            phase: Data sampling edge (0 or 1).
            bits: Number of bits per transfer.
            firstbit: SPI.MSB or SPI.LSB.
            sck: Pin for SCK.
            mosi: Pin for MOSI.
            miso: Pin for MISO.
        """
        self._id = id
        self._baudrate = baudrate
        self._polarity = polarity
        self._phase = phase
        self._bits = bits
        self._firstbit = firstbit
        self._sck = sck
        self._mosi = mosi
        self._miso = miso
        state.emit_event("spi_init", {
            "id": id,
            "baudrate": baudrate,
            "polarity": polarity,
            "phase": phase,
        })

    def init(
        self,
        baudrate: int = 1000000,
        *,
        polarity: int = 0,
        phase: int = 0,
        bits: int = 8,
        firstbit: int = 0,
        sck: Optional[Pin] = None,
        mosi: Optional[Pin] = None,
        miso: Optional[Pin] = None,
    ) -> None:
        """Reinitialize the SPI bus with updated parameters.

        Args:
            baudrate: Clock rate in Hz.
            polarity: Idle state of SCK (0 or 1).
            phase: Data sampling edge (0 or 1).
            bits: Number of bits per transfer.
            firstbit: SPI.MSB or SPI.LSB.
            sck: Pin for SCK (kept from construction when None).
            mosi: Pin for MOSI (kept from construction when None).
            miso: Pin for MISO (kept from construction when None).
        """
        self._baudrate = baudrate
        self._polarity = polarity
        self._phase = phase
        self._bits = bits
        self._firstbit = firstbit
        self._sck = sck if sck is not None else getattr(self, "_sck", None)
        self._mosi = mosi if mosi is not None else getattr(self, "_mosi", None)
        self._miso = miso if miso is not None else getattr(self, "_miso", None)

    def deinit(self) -> None:
        """Deinitialize the SPI bus."""
        state.emit_event("spi_deinit", {"id": self._id})

    def read(self, nbytes: int, write: int = 0x00) -> bytes:
        """Read nbytes while continuously writing the write byte.

        Args:
            nbytes: Number of bytes to read.
            write: Byte value to write during read (default 0x00).

        Returns:
            bytes: The data read from the bus.
        """
        state.emit_event("spi_read", {"id": self._id, "nbytes": nbytes})
        return bytes([0] * nbytes)

    def readinto(self, buf: bytearray, write: int = 0x00) -> None:
        """Read into an existing buffer while writing the write byte.

        Args:
            buf: Buffer to read into.
            write: Byte value to write during read (default 0x00).
        """
        for i in range(len(buf)):
            buf[i] = 0

    def write(self, buf: bytes) -> None:
        """Write bytes to the SPI bus.

        Args:
            buf: Data bytes to write.
        """
        state.emit_event("spi_write", {"id": self._id, "data": buf.hex()})

    def write_readinto(self, write_buf: bytes, read_buf: bytearray) -> None:
        """Simultaneously write and read SPI data.

        Args:
            write_buf: Data to write.
            read_buf: Buffer to read into.
        """
        self.write(write_buf)
        self.readinto(read_buf)


class SoftSPI(SPI):
    """Software SPI implementation."""

    def __init__(
        self,
        baudrate: int = 1000000,
        *,
        polarity: int = 0,
        phase: int = 0,
        bits: int = 8,
        firstbit: int = 0,
        sck: Pin,
        mosi: Pin,
        miso: Pin,
    ) -> None:
        """Create a software (bit-banged) SPI bus.

        Mirrors `machine.SoftSPI` from MicroPython.

        Args:
            baudrate: Target SCK frequency in Hz.
            polarity: Clock idle polarity (0 or 1).
            phase: Clock phase (0 or 1).
            bits: Number of bits per transfer.
            firstbit: Bit order, `SPI.MSB` or `SPI.LSB`.
            sck: Pin used for the clock line.
            mosi: Pin used for controller-out / peripheral-in.
            miso: Pin used for controller-in / peripheral-out.
        """
        super().__init__(
            0, baudrate, polarity=polarity, phase=phase, bits=bits,
            firstbit=firstbit, sck=sck, mosi=mosi, miso=miso
        )


# Timers that are currently running (used to keep the emulator alive for them
# after the script ends, and to stop them on reset).
_active_timers: set = set()


def _has_active_timers() -> bool:
    """Return True while at least one Timer is running."""
    return bool(_active_timers)


def _stop_all_timers() -> None:
    """Stop every running Timer (a reset wipes all peripherals on a board)."""
    for timer in list(_active_timers):
        timer.deinit()


class Timer:
    """Timer that calls its callback on a background thread.

    ``PERIODIC`` timers fire every period (``freq`` takes priority over
    ``period``); ``ONE_SHOT`` timers fire once. Callbacks are serialised with
    pin interrupts and held back while ``machine.disable_irq()`` is in effect.
    If the callback is slower than the period, missed ticks are skipped rather
    than queued, so a slow callback cannot build up a backlog.
    """

    ONE_SHOT = 0
    PERIODIC = 1

    def __init__(self, id: int = -1, /, **kwargs) -> None:
        """Create a Timer object.

        Any keyword arguments are passed to :meth:`init`, so
        ``Timer(-1, period=100, callback=f)`` creates and starts a timer.

        Args:
            id: Timer ID (positional only). -1 selects a virtual timer.
            **kwargs: Optional arguments for :meth:`init`.
        """
        self._id = id
        self._mode = self.PERIODIC
        self._freq = -1
        self._period = -1
        self._hard = False
        self._callback: Optional[Callable[["Timer"], None]] = None
        self._active = False
        self._stop: Optional[threading.Event] = None
        if kwargs:
            self.init(**kwargs)

    def init(
        self,
        *,
        mode: int = PERIODIC,
        freq: int = -1,
        period: int = -1,
        callback: Optional[Callable[["Timer"], None]] = None,
        hard: bool = False,
    ) -> None:
        """Initialize the timer with mode, frequency or period, and callback.

        Re-initialising a running timer restarts it. With neither ``freq`` nor
        ``period`` the timer is configured but never fires.

        Args:
            mode: Timer.ONE_SHOT or Timer.PERIODIC.
            freq: Timer frequency in Hz (takes priority over period).
            period: Timer period in ms.
            callback: Function called on each timer tick, receives the Timer.
            hard: Run the callback as a hard interrupt (the docs describe
                the default as port-specific; the emulator defaults to
                False and treats both kinds the same).
        """
        self._halt()
        self._mode = mode
        self._freq = freq
        self._period = period
        self._callback = callback
        self._hard = hard
        self._active = True
        _active_timers.add(self)
        state.emit_event("timer_init", {
            "id": self._id,
            "mode": "PERIODIC" if mode == self.PERIODIC else "ONE_SHOT",
            "freq": freq,
            "period": period,
            "hard": hard,
        })
        interval = 1.0 / freq if freq > 0 else (period / 1000.0 if period > 0 else 0.0)
        if interval > 0 and callback is not None:
            self._stop = threading.Event()
            thread = threading.Thread(
                target=self._run, args=(self._stop, interval), daemon=True,
                name="emulated-Timer({})".format(self._id))
            thread.start()
        else:
            self._stop = None

    def _run(self, stop: threading.Event, interval: float) -> None:
        """Timer thread body: fire the callback every ``interval`` seconds.

        Args:
            stop: Set to end this run (``deinit`` or re-``init``).
            interval: Seconds between ticks.
        """
        import time as _time
        next_tick = _time.monotonic() + interval
        while not stop.wait(max(0.0, next_tick - _time.monotonic())):
            if stop.is_set():
                break
            _dispatch(lambda: self._fire(stop), key=("timer", id(self)))
            if self._mode == self.ONE_SHOT:
                if not stop.is_set():
                    self._finish(stop)
                break
            next_tick += interval
            now = _time.monotonic()
            if next_tick < now:  # callback overran: skip missed ticks
                next_tick = now + interval

    def _fire(self, stop: threading.Event) -> None:
        """Call the user's callback unless this run has been stopped.

        An uncaught exception prints a traceback and the timer keeps running,
        as in MicroPython.
        """
        callback = self._callback
        if stop.is_set() or callback is None:
            return
        try:
            callback(self)
        except Exception:
            _report_uncaught("Timer({}) callback handler".format(self._id))

    def _finish(self, stop: threading.Event) -> None:
        """Mark a one-shot timer as finished once its callback has run."""
        if self._stop is stop:
            self._active = False
            _active_timers.discard(self)

    def _halt(self) -> None:
        """Stop the background thread, if any (does not clear the callback)."""
        if self._stop is not None:
            self._stop.set()
            self._stop = None
        self._active = False
        _active_timers.discard(self)

    def deinit(self) -> None:
        """Stop and deinitialize the timer."""
        self._halt()
        self._callback = None
        state.emit_event("timer_deinit", {"id": self._id})

    def value(self) -> int:
        """Return the current timer counter value.
        
        In the emulator, returns a simulated increasing value.
        """
        import time
        return int(time.time() * 1000) & 0xFFFFFFFF


class UART(_IrqMixin):
    """UART serial communication stub with loopback support.
    
    In the emulator, loopback is enabled by default since there's no
    real hardware to communicate with. This allows UART code to be
    tested without modification.
    """
    
    # Class-level loopback mode - enabled by default in emulator
    _loopback_enabled = True

    # irq() trigger bit masks. The docs do not state numeric values.
    IRQ_RXIDLE = 1
    IRQ_RX = 2
    IRQ_TXIDLE = 4
    IRQ_BREAK = 8

    # Flow-control options for init(flow=...); the docs give no numeric values.
    RTS = 1
    CTS = 2

    def __init__(
        self,
        id: int,
        baudrate: int = 9600,
        bits: int = 8,
        parity: Optional[int] = None,
        stop: int = 1,
        *,
        tx: Optional[Pin] = None,
        rx: Optional[Pin] = None,
    ) -> None:
        """Create a UART serial port object.

        Args:
            id: UART peripheral identifier.
            baudrate: Baud rate.
            bits: Data bits per character (7, 8, or 9).
            parity: Parity (None, 0=even, 1=odd).
            stop: Number of stop bits (1 or 2).
            tx: Pin object for TX line.
            rx: Pin object for RX line.
        """
        self._id = id
        self._baudrate = baudrate
        self._tx = tx
        self._rx = rx
        self._rx_buffer = bytearray()
        self._loopback = UART._loopback_enabled
        state.emit_event("uart_init", {
            "id": id,
            "baudrate": baudrate,
            "bits": bits,
            "parity": parity,
            "stop": stop,
            "tx": tx._id if tx else None,
            "rx": rx._id if rx else None,
            "loopback": self._loopback,
        })

    @classmethod
    def enable_loopback(cls, enabled: bool = True) -> None:
        """Enable or disable loopback mode for all UART instances."""
        cls._loopback_enabled = enabled

    def init(
        self,
        baudrate: int = 9600,
        bits: int = 8,
        parity: Optional[int] = None,
        stop: int = 1,
    ) -> None:
        """Reinitialize the UART with new parameters."""
        self._baudrate = baudrate

    def deinit(self) -> None:
        """Deinitialize the UART."""
        state.emit_event("uart_deinit", {"id": self._id})

    def irq(
        self,
        handler: Optional[Callable[["UART"], None]] = None,
        trigger: int = 0,
        hard: bool = False,
    ) -> _IRQ:
        """Configure the interrupt handler for UART events.

        In the emulator, ``IRQ_RX``/``IRQ_RXIDLE`` fire when loopback data
        arrives and ``IRQ_TXIDLE`` fires after a write; ``IRQ_BREAK`` fires on
        :meth:`sendbreak`.

        Args:
            handler: Callable taking the UART, or None to disable.
            trigger: Bit mask of ``UART.IRQ_*`` events.
            hard: Request a hard interrupt (accepted, no effect).

        Returns:
            _IRQ: Object whose ``flags()`` reports the triggering event(s).
        """
        return self._set_irq(handler, trigger)

    def any(self) -> int:
        """Return the number of bytes available to read.

        Returns:
            int: Number of bytes waiting in the receive buffer.
        """
        return len(self._rx_buffer)

    def read(self, nbytes: Optional[int] = None) -> Optional[bytes]:
        """Read up to nbytes from the UART.

        Args:
            nbytes: Maximum bytes to read. If None, read all available.

        Returns:
            bytes or None: Data read, or None if no data available.
        """
        if nbytes is None:
            data = bytes(self._rx_buffer)
            self._rx_buffer.clear()
            return data if data else None
        data = bytes(self._rx_buffer[:nbytes])
        del self._rx_buffer[:nbytes]
        return data if data else None

    def readinto(
        self, buf: bytearray, nbytes: Optional[int] = None
    ) -> Optional[int]:
        """Read bytes into the given buffer.

        Args:
            buf: Buffer to read into.
            nbytes: Max bytes to read. If None, fill buf.

        Returns:
            int or None: Number of bytes read, or None if no data available.
        """
        data = self.read(nbytes or len(buf))
        if data:
            buf[:len(data)] = data
            return len(data)
        return None

    def readline(self) -> Optional[bytes]:
        """Read a line terminated by a newline character.

        Returns:
            bytes or None: Line including the newline, or None if none available.
        """
        idx = self._rx_buffer.find(b'\n')
        if idx >= 0:
            line = bytes(self._rx_buffer[:idx + 1])
            del self._rx_buffer[:idx + 1]
            return line
        return None

    def write(self, buf: bytes) -> Optional[int]:
        """Write bytes to the UART.

        In loopback mode, written data is echoed to the receive buffer.

        Args:
            buf: Data bytes to write.

        Returns:
            int: Number of bytes written.
        """
        state.emit_event("uart_write", {
            "id": self._id,
            "data": buf.hex(),
            "tx": self._tx._id if self._tx else None,
        })
        # Loopback mode: written data appears in rx buffer
        received = False
        if self._loopback or UART._loopback_enabled:
            self._rx_buffer.extend(buf)
            received = bool(buf)
        self._fire_irq(self.IRQ_TXIDLE)
        if received:
            self._fire_irq(self.IRQ_RX | self.IRQ_RXIDLE)
        return len(buf)
    
    def sendbreak(self) -> None:
        """Send a break condition."""
        state.emit_event("uart_break", {"id": self._id})
        self._fire_irq(self.IRQ_BREAK)

    def txdone(self) -> bool:
        """Check if all data has been transmitted.
        
        In the emulator, writes are instantaneous so this always returns True.
        """
        return True

    def flush(self) -> None:
        """Wait until all data has been transmitted.
        
        In the emulator, writes are instantaneous so this returns immediately.
        """
        pass


class WDT:
    """Watchdog timer stub."""

    def __init__(self, id: object = 0, timeout: int = 5000) -> None:
        """Create a Watchdog Timer.

        Args:
            id: Watchdog identifier (0 by default; any object is accepted
                since v1.29, e.g. ``"IWDG"`` on stm32).
            timeout: Timeout in milliseconds before reset.
        """
        self._id = id
        self._timeout = timeout
        state.emit_event("wdt_init", {"timeout": timeout})

    def feed(self) -> None:
        """Feed the watchdog to prevent a reset."""
        state.emit_event("wdt_feed", {})


class RTC:
    """Real-time clock stub."""

    def __init__(self, id: int = 0) -> None:
        """Create a Real-Time Clock object.

        Args:
            id: RTC peripheral identifier (default 0).
        """
        import time
        self._id = id
        self._datetime = time.localtime()
        self._alarm: Optional[tuple] = None
        self._alarm_callback: Optional[Callable] = None
        state.emit_event("rtc_init", {"id": id})

    def init(self, datetime: tuple) -> None:
        """Initialize the RTC with a datetime tuple."""
        self._datetime = datetime
        state.emit_event("rtc_set", {"datetime": list(datetime)})

    def datetime(
        self,
        datetimetuple: Optional[tuple] = None,
    ) -> tuple:
        """Get or set the RTC datetime.

        Args:
            datetimetuple: If provided, set RTC to this (year, month, day,
                weekday, hours, minutes, seconds, subseconds) tuple.

        Returns:
            tuple: Current datetime tuple.
        """
        if datetimetuple is not None:
            self._datetime = datetimetuple
            state.emit_event("rtc_set", {"datetime": list(datetimetuple)})
        return self._datetime

    def alarm(self, id: int, time: Optional[tuple] = None, *, repeat: bool = False) -> None:
        """Set an alarm.
        
        Args:
            id: Alarm ID (typically 0)
            time: Alarm time tuple or milliseconds from now
            repeat: Whether the alarm should repeat
        """
        self._alarm = time
        state.emit_event("rtc_alarm_set", {"id": id, "time": list(time) if time else None, "repeat": repeat})

    def alarm_left(self, id: int = 0) -> int:
        """Return milliseconds until the alarm triggers.
        
        In the emulator, always returns 0 (alarm would trigger now).
        """
        return 0

    def cancel(self, id: int = 0) -> None:
        """Cancel a pending alarm."""
        self._alarm = None
        self._alarm_callback = None
        state.emit_event("rtc_alarm_cancel", {"id": id})

    def irq(self, *, trigger: int = 0, handler: Optional[Callable] = None, wake: int = 0) -> None:
        """Set up an interrupt handler for the RTC."""
        self._alarm_callback = handler
        state.emit_event("rtc_irq_set", {"trigger": trigger, "wake": wake})


# Module-level functions

def reset() -> None:
    """Reset the device (ends emulation)."""
    _stop_all_timers()
    state.emit_event("reset", {})
    raise SystemExit("Machine reset requested")


def soft_reset() -> None:
    """Perform a soft reset (ends emulation via SystemExit)."""
    _stop_all_timers()
    state.emit_event("soft_reset", {})
    raise SystemExit("Soft reset requested")


# Module-level CPU frequency state
_cpu_freq = 125_000_000


# Power-mode constants for Pin.irq(wake=...). Values are port-specific.
IDLE = 1
SLEEP = 2
DEEPSLEEP = 4


def wake_pins() -> tuple:
    """Return the GPIO numbers that woke the device from deep sleep (esp32).

    The emulator never deep-sleeps, so this is always empty.
    """
    return ()


def freq(hz: Optional[int] = None) -> int:
    """Get or set the CPU frequency.

    Args:
        hz: Frequency in Hz. If None, return current frequency.

    Returns:
        int: Current CPU frequency in Hz.
    """
    global _cpu_freq
    if hz is not None:
        _cpu_freq = hz
        state.emit_event("freq", {"hz": hz})
    return _cpu_freq


def unique_id() -> bytes:
    """Return a unique identifier (simulated)."""
    return b'\x00\x01\x02\x03\x04\x05\x06\x07'


def idle() -> None:
    """Wait for interrupt (no-op in emulator)."""
    pass


def lightsleep(time_ms: Optional[int] = None) -> None:
    """Enter light sleep mode (simulated via time.sleep).

    Args:
        time_ms: Duration in milliseconds. If None, sleep indefinitely.
    """
    import time
    if time_ms:
        time.sleep(time_ms / 1000)


def deepsleep(time_ms: Optional[int] = None) -> None:
    """Enter deep sleep mode (ends emulation via SystemExit).

    Args:
        time_ms: Duration in ms after which the device would wake.
            If None, sleep until an external wake source triggers.
    """
    state.emit_event("deepsleep", {"time_ms": time_ms})
    raise SystemExit("Deep sleep requested")


def disable_irq() -> int:
    """Disable interrupts: Timer callbacks and pin handlers are held back.

    Returns:
        int: Previous IRQ state (1 if interrupts were already disabled) to
        pass to enable_irq().
    """
    global _irq_disabled
    with _irq_lock:
        previous = 1 if _irq_disabled else 0
        _irq_disabled = True
    return previous


def enable_irq(state_val: int = 0) -> None:
    """Restore the interrupt state saved by :func:`disable_irq`.

    Re-enabling runs any handlers that were held back, in the order they
    arrived, before returning.

    Args:
        state_val: IRQ state value returned by disable_irq().
    """
    global _irq_disabled
    with _irq_lock:
        if state_val:
            return
        _irq_disabled = False
        while _irq_pending and not _irq_disabled:
            _irq_pending.pop(0)[1]()


# Reset/wake cause constants
PWRON_RESET = 1
HARD_RESET = 2
WDT_RESET = 3
DEEPSLEEP_RESET = 4
SOFT_RESET = 5

WLAN_WAKE = 1
PIN_WAKE = 2
RTC_WAKE = 3


def reset_cause() -> int:
    """Return the reset cause.
    
    Returns one of: PWRON_RESET, HARD_RESET, WDT_RESET, DEEPSLEEP_RESET, SOFT_RESET
    """
    return PWRON_RESET


def wake_reason() -> int:
    """Return the wake reason after deepsleep.
    
    Returns one of: WLAN_WAKE, PIN_WAKE, RTC_WAKE
    """
    return PIN_WAKE


def bootloader(timeout: int = 0) -> None:
    """Enter the bootloader (ends emulation).
    
    Args:
        timeout: Timeout in ms before bootloader mode (0 = immediate)
    """
    state.emit_event("bootloader", {"timeout": timeout})
    raise SystemExit("Bootloader mode requested")


def time_pulse_us(
    pin: Pin,
    pulse_level: int,
    timeout_us: int = 1000000,
) -> int:
    """Time a pulse on a pin.
    
    Wait for a pulse on the given pin at the specified level,
    then measure its duration in microseconds.
    
    In the emulator, returns a simulated pulse duration.
    
    Args:
        pin: Pin to measure
        pulse_level: 0 or 1 for the pulse level to time
        timeout_us: Maximum time to wait in microseconds
    
    Returns:
        Pulse duration in microseconds, or -1 if timeout, -2 if no pulse
    """
    state.emit_event("time_pulse_us", {
        "pin": pin._id,
        "pulse_level": pulse_level,
        "timeout_us": timeout_us,
    })
    # Return a simulated pulse duration (100-1000 us)
    return random.randint(100, 1000)


def bitstream(
    pin: Pin,
    encoding: int,
    timing: tuple,
    data: bytes,
) -> None:
    """Transmit a bitstream on a pin (used for WS2812 LEDs, etc).
    
    Args:
        pin: Output pin
        encoding: Encoding format (0=high/low timing per bit)
        timing: Tuple of timing values in ns
        data: Bytes to transmit
    """
    state.emit_event("bitstream", {
        "pin": pin._id,
        "encoding": encoding,
        "timing": list(timing),
        "data": data.hex(),
    })


# Memory access classes
class _MemoryAccess:
    """Base class for memory-mapped register access (mem8/mem16/mem32)."""
    
    def __init__(self, size: int) -> None:
        """Initialize memory accessor.

        Args:
            size: Width of each access in bytes (1, 2, or 4).
        """
        self._size = size
        self._memory: dict[int, int] = {}
    
    def __getitem__(self, addr: int) -> int:
        """Read the stored value at `addr`, returning 0 if never written."""
        return self._memory.get(addr, 0)
    
    def __setitem__(self, addr: int, value: int) -> None:
        """Store `value` (masked to the access width) at `addr` and emit a write event."""
        mask = (1 << (self._size * 8)) - 1
        self._memory[addr] = value & mask
        state.emit_event(f"mem{self._size * 8}_write", {"addr": hex(addr), "value": value & mask})


# Memory access instances (mem8, mem16, mem32)
mem8 = _MemoryAccess(1)
mem16 = _MemoryAccess(2)
mem32 = _MemoryAccess(4)

class Signal:
    """Logical signal wrapper that decouples a Pin from its active level.

    A ``Signal`` looks like a Pin from the caller's perspective (``on()``,
    ``off()``, ``value()``) but lets the user invert the physical level via
    ``invert=True`` so application code can stay in terms of logical state.
    """

    def __init__(self, pin_obj, invert: bool = False) -> None:
        """Wrap an existing Pin.

        Args:
            pin_obj: A :class:`Pin` instance (or any object exposing
                ``value()``).
            invert: When true, logical ``1`` drives the underlying pin low.
        """
        self._pin = pin_obj
        self._invert = bool(invert)

    def value(self, v: int = None):
        """Get or set the logical value.

        Args:
            v: Optional new logical value (``0`` or ``1``); omit to read.

        Returns:
            The current logical value when ``v`` is omitted, else ``None``.
        """
        if v is None:
            raw = self._pin.value()
            return (1 - raw) if self._invert else raw
        target = (1 - int(bool(v))) if self._invert else int(bool(v))
        self._pin.value(target)
        return None

    def on(self) -> None:
        """Drive the signal to its logical-on state."""
        self.value(1)

    def off(self) -> None:
        """Drive the signal to its logical-off state."""
        self.value(0)


class I2CTarget(_IrqMixin):
    """I2C target (peripheral) device. Available on rp2 and esp32 (v1.26+).

    The emulator has no real controller, so tests and scripts can drive the
    bus from the controller side with the private helpers
    :meth:`_controller_write` and :meth:`_controller_read`. The target's
    address is also registered on its bus so ``I2C.scan()`` finds it.
    """

    # irq() trigger bit masks. The docs do not state numeric values.
    IRQ_ADDR_MATCH_READ = 1
    IRQ_ADDR_MATCH_WRITE = 2
    IRQ_READ_REQ = 4
    IRQ_WRITE_REQ = 8
    IRQ_END_READ = 16
    IRQ_END_WRITE = 32

    def __init__(
        self,
        id: int = 0,
        addr: Optional[int] = None,
        *,
        addrsize: int = 7,
        mem: Optional[bytearray] = None,
        mem_addrsize: int = 8,
        scl: Optional[Pin] = None,
        sda: Optional[Pin] = None,
    ) -> None:
        """Create an I2C target.

        Args:
            id: I2C bus identifier (optional on ports with a default bus).
            addr: Address the target responds to (required).
            addrsize: Address width in bits, 7 or 10.
            mem: Writable buffer exposed as target memory, or None.
            mem_addrsize: Memory-address width in bits: 0, 8, 16, 24 or 32.
            scl: Pin for the clock line.
            sda: Pin for the data line.

        Raises:
            ValueError: If ``addr`` is missing, a size is unsupported, or
                ``mem`` is read-only.
        """
        if addr is None:
            raise ValueError("addr is required")
        if addrsize not in (7, 10):
            raise ValueError("addrsize must be 7 or 10")
        if mem_addrsize not in (0, 8, 16, 24, 32):
            raise ValueError("mem_addrsize must be 0, 8, 16, 24 or 32")
        if mem is not None and memoryview(mem).readonly:
            raise ValueError("mem must be a writable buffer")
        self._id = id
        self._addr = addr
        self._mem = mem
        self._mem_addrsize = mem_addrsize
        self.memaddr = 0
        self._rx = bytearray()
        self._tx = bytearray()
        self._active = True
        state.register_i2c_device(id, addr)
        state.emit_event("i2c_target_init", {"id": id, "addr": addr})

    def deinit(self) -> None:
        """Stop responding on the bus. No other method may be used after."""
        self._active = False
        self._irq_handler = None
        state.emit_event("i2c_target_deinit", {"id": self._id})

    def readinto(self, buf: bytearray) -> int:
        """Copy bytes the controller wrote into ``buf``.

        Args:
            buf: Destination buffer.

        Returns:
            int: Number of bytes copied.
        """
        n = min(len(buf), len(self._rx))
        buf[:n] = self._rx[:n]
        del self._rx[:n]
        return n

    def write(self, buf: bytes) -> int:
        """Queue bytes for the controller to read.

        Args:
            buf: Data to transmit on the next controller read.

        Returns:
            int: Number of bytes queued.
        """
        self._tx.extend(buf)
        return len(buf)

    def irq(
        self,
        handler: Optional[Callable[["I2CTarget"], None]] = None,
        trigger: int = IRQ_END_READ | IRQ_END_WRITE,
        hard: bool = False,
    ) -> _IRQ:
        """Configure the interrupt handler for I2C target events.

        Args:
            handler: Callable taking the target, or None to disable.
            trigger: Bit mask of ``I2CTarget.IRQ_*`` events.
            hard: Request a hard interrupt (accepted, no effect).

        Returns:
            _IRQ: Object whose ``flags()`` reports the triggering event(s).
        """
        return self._set_irq(handler, trigger)

    def _controller_write(self, data: bytes) -> None:
        """Simulate the controller writing ``data`` to this target.

        With ``mem`` set, the first ``mem_addrsize // 8`` bytes select the
        memory address (big-endian) and any further bytes are stored in
        ``mem``; ``IRQ_END_WRITE`` is not raised when the transaction only
        sets the address. Without ``mem`` the bytes are queued for
        :meth:`readinto`.

        Args:
            data: Bytes the controller sends after the address byte.
        """
        self._fire_irq(self.IRQ_ADDR_MATCH_WRITE)
        data = bytes(data)
        addr_bytes = self._mem_addrsize // 8 if self._mem is not None else 0
        if addr_bytes:
            self.memaddr = int.from_bytes(data[:addr_bytes], "big")
            data = data[addr_bytes:]
            if not data:
                return
        for i, byte in enumerate(data):
            self._fire_irq(self.IRQ_WRITE_REQ)
            if self._mem is not None:
                self._mem[(self.memaddr + i) % len(self._mem)] = byte
            else:
                self._rx.append(byte)
        if self._mem is not None:
            self.memaddr += len(data)
        self._fire_irq(self.IRQ_END_WRITE)

    def _controller_read(self, nbytes: int) -> bytes:
        """Simulate the controller reading ``nbytes`` from this target.

        Data comes from ``mem`` (starting at ``memaddr``) when set, otherwise
        from the bytes queued with :meth:`write` (padded with 0xFF).

        Args:
            nbytes: Number of bytes the controller clocks out.

        Returns:
            bytes: The bytes the controller received.
        """
        self._fire_irq(self.IRQ_ADDR_MATCH_READ)
        out = bytearray()
        for i in range(nbytes):
            self._fire_irq(self.IRQ_READ_REQ)
            if self._mem is not None:
                out.append(self._mem[(self.memaddr + i) % len(self._mem)])
            elif self._tx:
                out.append(self._tx.pop(0))
            else:
                out.append(0xFF)
        if self._mem is not None:
            self.memaddr += nbytes
        self._fire_irq(self.IRQ_END_READ)
        return bytes(out)


class _CounterBase(_IrqMixin):
    """Shared behaviour of :class:`Counter` and :class:`Encoder`.

    Instances are singletons per ``id``: constructing again returns the same
    object. Use the private :meth:`_count` to drive the value from tests.
    """

    # irq() trigger bit masks. The docs do not state numeric values.
    IRQ_RESET = 1
    IRQ_INDEX = 2
    IRQ_MATCH = 4
    IRQ_ROLL_OVER = 8
    IRQ_ROLL_UNDER = 16

    _instances: dict = {}

    def __new__(cls, id: int = 0, *args, **kwargs):
        """Return the existing instance for ``id`` or create it."""
        inst = cls._instances.get(id)
        if inst is None:
            inst = super().__new__(cls)
            inst._id = id
            inst._value = 0
            inst._max = None
            inst._min = 0
            inst._match = None
            cls._instances[id] = inst
        return inst

    def __init__(self, id: int = 0, *args, **kwargs) -> None:
        """Initialise the counter when any init arguments are given.

        Args:
            id: Counter/encoder identifier.
            *args: Positional arguments for ``init()``.
            **kwargs: Keyword arguments for ``init()``.
        """
        if args or kwargs:
            self.init(*args, **kwargs)

    def deinit(self) -> None:
        """Stop counting and release the peripheral."""
        self._irq_handler = None
        state.emit_event(type(self).__name__.lower() + "_deinit", {"id": self._id})

    def value(self, value: Optional[int] = None) -> int:
        """Return the current count, optionally setting a new one.

        When ``value`` is given the count is replaced and the previous count
        is returned, so ``value(0)`` is a read-and-reset.

        Args:
            value: New count, or None to just read.

        Returns:
            int: The count before any change.
        """
        previous = self._value
        if value is not None:
            self._value = value
            if value == 0:
                self._fire_irq(self.IRQ_RESET)
        return previous

    def irq(
        self,
        handler: Optional[Callable] = None,
        trigger: int = 0,
        hard: bool = False,
    ) -> _IRQ:
        """Configure the interrupt handler.

        Args:
            handler: Callable taking the object, or None to disable.
            trigger: Bit mask of ``IRQ_*`` events.
            hard: Request a hard interrupt (accepted, no effect).

        Returns:
            _IRQ: Object whose ``flags()`` reports the triggering event(s).
        """
        return self._set_irq(handler, trigger)

    def _count(self, steps: int = 1) -> int:
        """Simulate ``steps`` counts (negative counts down) and raise IRQs.

        Args:
            steps: Signed number of counts to apply.

        Returns:
            int: The new count.
        """
        step = 1 if steps >= 0 else -1
        for _ in range(abs(steps)):
            self._value += step
            if self._max is not None and self._value > self._max:
                self._value = self._min
                self._fire_irq(self.IRQ_ROLL_OVER)
            elif self._value < self._min:
                self._value = self._max if self._max is not None else 0
                self._fire_irq(self.IRQ_ROLL_UNDER)
            if self._match is not None and self._value == self._match:
                self._fire_irq(self.IRQ_MATCH)
        return self._value


class Counter(_CounterBase):
    """Pulse counter (v1.26+, available on esp32 and mimxrt)."""

    RISING = 1
    FALLING = 2
    UP = 1
    DOWN = 2

    _instances: dict = {}

    def init(
        self,
        src: Optional[Pin] = None,
        *,
        edge: int = RISING,
        direction: int = UP,
        filter_ns: int = 0,
        max: Optional[int] = None,
        min: int = 0,
        index: Optional[Pin] = None,
        reset: Optional[Pin] = None,
        match: Optional[int] = None,
        match_pin: Optional[Pin] = None,
    ) -> None:
        """(Re)initialise the counter and reset its count to zero.

        Args:
            src: Input pin (optional where the port has a fixed pin).
            edge: ``Counter.RISING`` or ``Counter.FALLING``.
            direction: ``Counter.UP`` or ``Counter.DOWN``.
            filter_ns: Glitch filter in nanoseconds.
            max: Count at which it rolls over (hardware range if None).
            min: Lowest count.
            index: Index pin.
            reset: Reset pin.
            match: Count that raises ``IRQ_MATCH``.
            match_pin: Pin driven on a match.
        """
        self._value = 0
        self._max = max
        self._min = min
        self._match = match
        state.emit_event("counter_init", {
            "id": self._id,
            "src": src._id if src is not None else None,
        })


class Encoder(_CounterBase):
    """Quadrature encoder (v1.26+, available on esp32 and mimxrt)."""

    _instances: dict = {}

    def init(
        self,
        phase_a: Optional[Pin] = None,
        phase_b: Optional[Pin] = None,
        *,
        filter_ns: int = 0,
        phases: int = 1,
        max: Optional[int] = None,
        min: int = 0,
        index: Optional[Pin] = None,
        reset: Optional[Pin] = None,
        match: Optional[int] = None,
        match_pin: Optional[Pin] = None,
    ) -> None:
        """(Re)initialise the encoder and reset its count to zero.

        Args:
            phase_a: Phase A pin (optional where the port has fixed pins).
            phase_b: Phase B pin.
            filter_ns: Glitch filter in nanoseconds.
            phases: Phases counted: 1, 2 or 4 depending on the port.
            max: Count at which it rolls over (hardware range if None).
            min: Lowest count.
            index: Index pin.
            reset: Reset pin.
            match: Count that raises ``IRQ_MATCH``.
            match_pin: Pin driven on a match.
        """
        self._value = 0
        self._max = max
        self._min = min
        self._match = match
        state.emit_event("encoder_init", {
            "id": self._id,
            "phase_a": phase_a._id if phase_a is not None else None,
            "phase_b": phase_b._id if phase_b is not None else None,
        })


# Persistent backup memory (v1.29). The backing store is port-specific on real
# hardware (e.g. watchdog scratch registers on rp2); the emulator provides one
# region of eight 32-bit words that lives for the whole emulator process.
_MEM_BACKUP_REGIONS = [memoryview(bytearray(32)).cast("I")]


def mem_backup(region: int = 0):
    """Return a writable memoryview of persistent backup memory.

    Args:
        region: Region index, or -1 to get a tuple of all regions.

    Returns:
        memoryview | tuple: The region, or all regions for ``region=-1``.

    Raises:
        IndexError: If ``region`` does not exist.
    """
    if region == -1:
        return tuple(_MEM_BACKUP_REGIONS)
    if not 0 <= region < len(_MEM_BACKUP_REGIONS):
        raise IndexError("region out of range")
    return _MEM_BACKUP_REGIONS[region]


class DAC:
    """Digital-to-analog converter (esp32 pins 25/26, samd, renesas-ra)."""

    def __init__(self, id) -> None:
        """Create a DAC output.

        Args:
            id: A Pin object (esp32, renesas-ra) or a DAC resource index (samd).
        """
        self._id = id
        self._value = 0
        state.emit_event("dac_init", {"id": getattr(id, "_id", id)})

    def write(self, value: int) -> None:
        """Output ``value`` (0-255) on the DAC pin.

        Args:
            value: 8-bit output level.

        Raises:
            ValueError: If ``value`` is outside 0-255.
        """
        if not 0 <= value <= 255:
            raise ValueError("DAC value must be 0-255")
        self._value = value
        state.emit_event("dac_write", {"id": getattr(self._id, "_id", self._id), "value": value})


class I2S:
    """I2S audio bus. Writes are recorded; reads return silence."""

    # Direction and channel-format constants. The docs give no numeric values.
    RX = 0
    TX = 1
    MONO = 0
    STEREO = 1

    def __init__(
        self,
        id: int,
        *,
        sck: Optional[Pin] = None,
        ws: Optional[Pin] = None,
        sd: Optional[Pin] = None,
        mck: Optional[Pin] = None,
        mode: int = RX,
        bits: int = 16,
        format: int = STEREO,
        rate: int = 44100,
        ibuf: int = 4096,
    ) -> None:
        """Create an I2S bus.

        Args:
            id: Bus identifier (board/port specific).
            sck: Serial clock pin.
            ws: Word select pin.
            sd: Serial data pin.
            mck: Master clock pin (frequency is sampling rate * 256).
            mode: ``I2S.RX`` or ``I2S.TX``.
            bits: Sample size, 16 or 32.
            format: ``I2S.STEREO`` or ``I2S.MONO``.
            rate: Sampling rate in Hz.
            ibuf: Internal buffer length in bytes.
        """
        self._id = id
        self._handler: Optional[Callable] = None
        self.init(sck=sck, ws=ws, sd=sd, mck=mck, mode=mode, bits=bits,
                  format=format, rate=rate, ibuf=ibuf)

    def init(
        self,
        sck: Optional[Pin] = None,
        ws: Optional[Pin] = None,
        sd: Optional[Pin] = None,
        mck: Optional[Pin] = None,
        mode: int = RX,
        bits: int = 16,
        format: int = STEREO,
        rate: int = 44100,
        ibuf: int = 4096,
    ) -> None:
        """(Re)initialise the bus; arguments are described on the constructor."""
        if bits not in (16, 32):
            raise ValueError("bits must be 16 or 32")
        self._mode = mode
        self._bits = bits
        self._format = format
        self._rate = rate
        self._ibuf = ibuf
        self._active = True
        self.bytes_written = 0
        state.emit_event("i2s_init", {
            "id": self._id, "mode": "TX" if mode == self.TX else "RX",
            "bits": bits, "rate": rate,
        })

    def deinit(self) -> None:
        """Deinitialise the I2S bus."""
        self._active = False
        state.emit_event("i2s_deinit", {"id": self._id})

    def readinto(self, buf) -> int:
        """Fill ``buf`` with audio samples (silence in the emulator).

        Args:
            buf: Buffer supporting the buffer protocol.

        Returns:
            int: Number of bytes read.
        """
        view = memoryview(buf).cast("B")
        view[:] = bytes(len(view))
        return len(view)

    def write(self, buf) -> int:
        """Write audio samples from ``buf``.

        Args:
            buf: Buffer supporting the buffer protocol.

        Returns:
            int: Number of bytes written.
        """
        count = len(memoryview(buf).cast("B"))
        self.bytes_written += count
        state.emit_event("i2s_write", {"id": self._id, "bytes": count})
        return count

    def irq(self, handler: Optional[Callable] = None) -> None:
        """Set the callback for non-blocking transfers (stored, never fired)."""
        self._handler = handler

    @staticmethod
    def shift(*, buf, bits: int, shift: int) -> None:
        """Bit-shift every little-endian signed sample in ``buf`` in place.

        Typically used for volume control: each bit is about 6 dB.

        Args:
            buf: Writable buffer of samples.
            bits: Sample size, 16 or 32.
            shift: Bits to shift (positive is left, negative is right).
        """
        if bits not in (16, 32):
            raise ValueError("bits must be 16 or 32")
        width = bits // 8
        low, high = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
        view = memoryview(buf).cast("B")
        for offset in range(0, len(view) - width + 1, width):
            sample = int.from_bytes(view[offset:offset + width], "little", signed=True)
            sample = sample << shift if shift >= 0 else sample >> -shift
            sample = max(low, min(high, sample))
            view[offset:offset + width] = sample.to_bytes(width, "little", signed=True)


class SDCard:
    """SD card block device backed by RAM (esp32, stm32, mimxrt)."""

    BLOCK_SIZE = 512
    _NUM_BLOCKS = 2048  # 1 MiB

    def __init__(
        self,
        slot: int = 1,
        width: int = 1,
        cd=None,
        wp=None,
        sck=None,
        miso=None,
        mosi=None,
        cs=None,
        freq: int = 20000000,
    ) -> None:
        """Create an SD card block device.

        Args:
            slot: SD/MMC slot number.
            width: Bus width (1, 4 or 8).
            cd: Card-detect pin.
            wp: Write-protect pin.
            sck: SPI-mode clock pin.
            miso: SPI-mode MISO pin.
            mosi: SPI-mode MOSI pin.
            cs: SPI-mode chip-select pin.
            freq: Bus frequency in Hz.
        """
        self._slot = slot
        self._data = bytearray(self.BLOCK_SIZE * self._NUM_BLOCKS)
        state.emit_event("sdcard_init", {"slot": slot})

    def readblocks(self, block_num: int, buf, offset: int = 0) -> int:
        """Read blocks starting at ``block_num`` (plus byte ``offset``) into ``buf``.

        Returns:
            int: ``0`` on success.
        """
        start = block_num * self.BLOCK_SIZE + offset
        view = memoryview(buf).cast("B")
        view[:] = self._data[start:start + len(view)]
        return 0

    def writeblocks(self, block_num: int, buf, offset: int = 0) -> int:
        """Write ``buf`` starting at ``block_num`` (plus byte ``offset``).

        Returns:
            int: ``0`` on success (v1.29: success is 0, failure negative).
        """
        start = block_num * self.BLOCK_SIZE + offset
        data = bytes(memoryview(buf).cast("B"))
        self._data[start:start + len(data)] = data
        return 0

    def ioctl(self, op: int, arg: int) -> Optional[int]:
        """Block-device control: 1 init, 2 deinit, 3 sync, 4 block count, 5 block size."""
        if op == 4:
            return self._NUM_BLOCKS
        if op == 5:
            return self.BLOCK_SIZE
        if op in (1, 2, 3):
            return 0
        return None


class USBDevice:
    """Runtime-configurable USB device (singleton). Records configuration only."""

    # Built-in driver selections and transfer results. No numeric values
    # are documented.
    BUILTIN_NONE = 0
    BUILTIN_DEFAULT = 1
    BUILTIN_CDC = 2
    BUILTIN_MSC = 3
    BUILTIN_CDC_MSC = 4
    XFER_SUCCESS = 0
    XFER_FAILED = 1
    XFER_STALLED = 2

    _instance: Optional["USBDevice"] = None

    def __new__(cls):
        """Return the single USBDevice instance."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._active = False
            cls._instance._config = None
            cls._instance._stalled = {}
            cls._instance.builtin_driver = cls.BUILTIN_DEFAULT
        return cls._instance

    def config(
        self,
        desc_dev,
        desc_cfg,
        desc_strs=None,
        open_itf_cb=None,
        reset_cb=None,
        control_xfer_cb=None,
        xfer_cb=None,
    ) -> None:
        """Set the USB descriptors and callbacks (stored, never invoked).

        Args:
            desc_dev: Device descriptor bytes.
            desc_cfg: Configuration descriptor bytes.
            desc_strs: String descriptors.
            open_itf_cb: Called when an interface is opened.
            reset_cb: Called on a USB reset.
            control_xfer_cb: Called for control transfers.
            xfer_cb: Called when a transfer completes.
        """
        self._config = (desc_dev, desc_cfg, desc_strs, open_itf_cb,
                        reset_cb, control_xfer_cb, xfer_cb)
        state.emit_event("usb_config", {})

    def active(self, value: Optional[bool] = None) -> bool:
        """Get or set whether the USB device is active."""
        if value is not None:
            self._active = bool(value)
            state.emit_event("usb_active", {"active": self._active})
        return self._active

    def remote_wakeup(self) -> bool:
        """Request a remote wake-up; True if the host allows it (always, here)."""
        return True

    def stall(self, ep: int, stall: Optional[bool] = None) -> bool:
        """Get or set the stall state of endpoint ``ep``."""
        if stall is not None:
            self._stalled[ep] = bool(stall)
        return self._stalled.get(ep, False)

    def submit_xfer(self, ep: int, buffer) -> bool:
        """Submit a transfer on endpoint ``ep``; True if it was queued."""
        return True
