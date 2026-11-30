"""Global state management for MicroPython emulator.

This is the SINGLE source of truth for emulator state. All mock modules
should import from here. Do NOT create duplicate state modules.

Events are emitted in two ways:
1. Via registered reporter callbacks (for testing)
2. Directly to stdout with __EMU__ prefix (for VS Code webview)

The stdout emission happens automatically - no reporter setup required.
"""
from __future__ import annotations

import json
import sys
import threading
import time as _time
from dataclasses import dataclass, asdict
from typing import Any, Callable, Dict, List, Optional

# Event prefix that VS Code extension looks for in stdout
EVENT_PREFIX = "__EMU__"

EventCallback = Callable[[Dict[str, Any]], None]


@dataclass
class PinState:
    """Represents the current state of a single GPIO pin.

    Attributes:
        identifier: Pin name/number as a string (e.g., "25", "LED").
        mode: Current mode string ("IN" or "OUT").
        value: Current digital value (0 or 1).
    """
    identifier: str
    mode: str
    value: int


_reporters: List[EventCallback] = []
# Timer callbacks run on background threads, so event output is serialised:
# each event is written as ONE string so lines from different threads cannot
# be interleaved (the extension parses stdout line by line).
_emit_lock = threading.Lock()
# Called as observer(identifier, old_value, new_value) whenever a pin changes
# value, whoever caused it (the script, a test, or the webview).
_pin_observers: List[Callable[[str, int, int], None]] = []
# Called with no arguments from reset() so peripherals can drop their state.
_reset_hooks: List[Callable[[], None]] = []
_pins: Dict[str, PinState] = {}
# Levels applied to input pins from outside the script (the panel's buttons).
# Remembered so a pin the script creates later still starts at that level.
_external_inputs: Dict[str, int] = {}
_adc_values: Dict[str, int] = {}
_i2c_devices: Dict[int, List[int]] = {}  # bus_id -> list of addresses
_i2c_responses: Dict[str, bytes] = {}  # "bus_addr_memaddr" -> response bytes
_i2c_auto_respond: bool = True  # Auto-respond with device-present data
# Bytes every I2C read returns while set (the panel's "read response" override).
_i2c_read_override: Optional[bytes] = None

# Performance optimization: throttle high-frequency pin updates
_last_pin_emit: Dict[str, float] = {}
_PIN_EMIT_THROTTLE_MS = 1  # Minimum ms between emits for same pin (0 = no throttle)


def set_reporter(callback: EventCallback) -> None:
    """Register a callback to receive state change events."""
    if callback not in _reporters:
        _reporters.append(callback)


def add_pin_observer(callback: Callable[[str, int, int], None]) -> None:
    """Register ``callback(identifier, old, new)`` for every pin value change."""
    if callback not in _pin_observers:
        _pin_observers.append(callback)


def add_reset_hook(callback: Callable[[], None]) -> None:
    """Register ``callback()`` to run whenever :func:`reset` is called."""
    if callback not in _reset_hooks:
        _reset_hooks.append(callback)


def clear_reporters() -> None:
    """Remove all registered reporters."""
    _reporters.clear()


def reset() -> None:
    """Reset all state."""
    global _i2c_auto_respond, _i2c_read_override
    _i2c_read_override = None
    _pins.clear()
    _external_inputs.clear()
    _adc_values.clear()
    _i2c_devices.clear()
    _i2c_responses.clear()
    _i2c_auto_respond = True
    _last_pin_emit.clear()
    for hook in list(_reset_hooks):
        hook()
    _emit({"type": "reset"})


def register_pin(
    identifier: str,
    mode: str,
    initial: Optional[int] = None,
    pull: Optional[str] = None,
) -> None:
    """Register a pin in the state table and emit a pin_register event.

    Args:
        identifier: Pin name/number string (e.g., "25", "LED").
        mode: Mode string ("IN" or "OUT").
        initial: Optional initial value (0 or 1).
        pull: Pull resistor, ``"UP"`` or ``"DOWN"``, or None. The panel uses
            it to decide which level a pressed button produces.
    """
    value = 1 if initial else 0
    _pins[identifier] = PinState(identifier=identifier, mode=mode, value=value)
    event = {
        "type": "pin_register",
        "pin": identifier,
        "mode": mode,
        "value": value,
    }
    if pull is not None:
        event["pull"] = pull
    _emit(event)


def set_external_input(identifier: str, value: int) -> None:
    """Remember the level an outside source (a panel button) holds a pin at.

    Args:
        identifier: Pin name/number string.
        value: 0 or 1.
    """
    _external_inputs[identifier] = 1 if value else 0


def get_external_input(identifier: str) -> Optional[int]:
    """Return the level set with :func:`set_external_input`, or None."""
    return _external_inputs.get(identifier)


def update_pin(identifier: str, value: int, mode: Optional[str] = None) -> None:
    """Update pin value and optionally mode.
    
    Uses throttling to avoid flooding the webview with updates during
    high-frequency operations like PWM or fast blinking.
    """
    state = _pins.get(identifier)
    if state is None:
        state = PinState(identifier=identifier, mode=mode or "OUT", value=value)
        _pins[identifier] = state
        old_value = 0
    else:
        old_value = state.value
        if mode is not None:
            state.mode = mode
        state.value = value

    # Tell observers (pin interrupts) before throttling: the value changed
    # whether or not the webview is sent an update for it.
    if old_value != value:
        for observer in list(_pin_observers):
            observer(identifier, old_value, value)

    # Throttle pin updates to avoid flooding the webview
    now = _time.time() * 1000  # ms
    last_emit = _last_pin_emit.get(identifier, 0)
    
    if _PIN_EMIT_THROTTLE_MS > 0 and (now - last_emit) < _PIN_EMIT_THROTTLE_MS:
        return  # Skip this update, too soon
    
    _last_pin_emit[identifier] = now
    
    event = {"type": "pin_update", "pin": identifier, "value": value}
    if mode is not None:
        event["mode"] = mode
    _emit(event)


def get_pin_value(identifier: str) -> int:
    """Return the current digital value of a pin.

    Args:
        identifier: Pin name/number string.

    Returns:
        int: Pin value (0 or 1). Returns 0 if the pin is unknown.
    """
    state = _pins.get(identifier)
    return state.value if state else 0


def snapshot() -> List[Dict[str, Any]]:
    """Return a snapshot of all pins."""
    return [asdict(pin) for pin in _pins.values()]


# ADC Support

def get_adc_value(pin_id: str) -> Optional[int]:
    """Get a simulated ADC value for a pin."""
    return _adc_values.get(pin_id)


def set_adc_value(pin_id: str, value: int) -> None:
    """Set a simulated ADC value (from webview or test)."""
    _adc_values[pin_id] = max(0, min(65535, value))
    _emit({"type": "adc_set", "pin": pin_id, "value": _adc_values[pin_id]})


def clear_adc_value(pin_id: str) -> None:
    """Clear a simulated ADC value (revert to random)."""
    if pin_id in _adc_values:
        del _adc_values[pin_id]


# I2C Support

def get_i2c_devices(bus_id: int) -> List[int]:
    """Get list of I2C device addresses on a bus.
    
    If no devices are configured but auto-respond is enabled,
    returns common device addresses to prevent infinite scan loops.
    """
    devices = _i2c_devices.get(bus_id, [])
    if not devices and _i2c_auto_respond:
        # Return common I2C device addresses when auto-respond is enabled
        # This prevents infinite loops in code like `while not i2c.scan(): pass`
        devices = [0x68, 0x3C, 0x76, 0x27]  # MPU6050, SSD1306, BME280, LCD
    return devices


def set_i2c_devices(bus_id: int, addresses: List[int]) -> None:
    """Configure I2C devices present on a bus."""
    _i2c_devices[bus_id] = addresses
    _emit({"type": "i2c_devices_set", "bus": bus_id, "addresses": addresses})


def register_i2c_device(bus_id: int, addr: int) -> None:
    """Register a single I2C device address on a bus."""
    if bus_id not in _i2c_devices:
        _i2c_devices[bus_id] = []
    if addr not in _i2c_devices[bus_id]:
        _i2c_devices[bus_id].append(addr)
    _emit({"type": "i2c_device_registered", "bus": bus_id, "addr": addr})


def set_i2c_auto_respond(enabled: bool) -> None:
    """Enable/disable automatic I2C device responses.
    
    When enabled, I2C operations return valid data even without 
    explicit configuration, preventing infinite loops.
    """
    global _i2c_auto_respond
    _i2c_auto_respond = enabled
    _emit({"type": "i2c_auto_respond", "enabled": enabled})


def get_i2c_response(
    bus_id: int,
    addr: int,
    nbytes: int,
    memaddr: Optional[int] = None,
) -> bytes:
    """Get configured I2C response data.
    
    If no response is configured and auto-respond is enabled,
    returns sensible defaults:
    - First byte is always non-zero (device present)
    - WHO_AM_I style registers return address
    - Other registers return 0x00
    """
    key = f"{bus_id}_{addr}_{memaddr}" if memaddr is not None else f"{bus_id}_{addr}"
    response = _i2c_read_override
    if response is None:
        response = _i2c_responses.get(key)

    if response is None and _i2c_auto_respond:
        # Generate sensible auto-response data
        if memaddr == 0x75 or memaddr == 0x00:  # Common WHO_AM_I registers
            # Return device address as identification
            response = bytes([addr]) + b'\x00' * (nbytes - 1)
        elif memaddr is not None:
            # For memory reads, return non-zero first byte to indicate presence
            response = bytes([0x01]) + b'\x00' * (nbytes - 1)
        else:
            # For direct reads, return ACK-style response (non-zero first byte)
            response = bytes([0x01]) + b'\x00' * (nbytes - 1)
    elif response is None:
        # No response configured and auto-respond disabled
        response = b'\x00' * nbytes
    
    # Return exactly nbytes, padding or truncating as needed
    if len(response) < nbytes:
        response = response + b'\x00' * (nbytes - len(response))
    return response[:nbytes]


def set_i2c_read_override(data: bytes) -> None:
    """Make every I2C read return ``data`` (padded/truncated to the read size).

    This is the panel's "read response" control. It takes precedence over
    responses configured per device with :func:`set_i2c_response`.

    Args:
        data: The bytes reads should return.
    """
    global _i2c_read_override
    _i2c_read_override = bytes(data)
    _emit({"type": "i2c_read_override", "data": _i2c_read_override.hex()})


def clear_i2c_read_override() -> None:
    """Remove the override set by :func:`set_i2c_read_override`."""
    global _i2c_read_override
    _i2c_read_override = None
    _emit({"type": "i2c_read_override", "data": None})


def set_i2c_response(
    bus_id: int,
    addr: int,
    data: bytes,
    memaddr: Optional[int] = None,
) -> None:
    """Configure I2C response data for a device."""
    key = f"{bus_id}_{addr}_{memaddr}" if memaddr is not None else f"{bus_id}_{addr}"
    _i2c_responses[key] = data
    _emit({
        "type": "i2c_response_set",
        "bus": bus_id,
        "addr": addr,
        "memaddr": memaddr,
        "data": data.hex(),
    })


# Generic event emission

def emit_event(event_type: str, data: Dict[str, Any]) -> None:
    """Emit a generic event with type and data.

    Args:
        event_type: Event type string (becomes the "type" key in the payload).
        data: Dictionary of event data merged into the payload.
    """
    event = {"type": event_type, **data}
    _emit(event)


def emit_pwm_update(pin_id: str, freq: int, duty: int) -> None:
    """Emit a PWM update event (generic, used by webview for visuals).

    Args:
        pin_id: Pin identifier string.
        freq: PWM frequency in Hz.
        duty: 16-bit duty cycle value (0-65535).
    """
    _emit({"type": "pwm_update", "pin": pin_id, "freq": freq, "duty": duty})


def emit_pwm_init(pin_id: str, freq: int, duty: int) -> None:
    """Emit a PWM initialization event.

    Args:
        pin_id: Pin identifier string.
        freq: Initial PWM frequency in Hz.
        duty: Initial 16-bit duty cycle value (0-65535).
    """
    _emit({"type": "pwm_init", "pin": pin_id, "freq": freq, "duty": duty})


def emit_pwm_freq(pin_id: str, freq: int) -> None:
    """Emit a PWM frequency change event.

    Args:
        pin_id: Pin identifier string.
        freq: New PWM frequency in Hz.
    """
    _emit({"type": "pwm_freq", "pin": pin_id, "freq": freq})


def emit_pwm_duty(pin_id: str, duty: int) -> None:
    """Emit a PWM duty cycle change event.

    Args:
        pin_id: Pin identifier string.
        duty: 16-bit duty cycle value (0-65535).
    """
    _emit({"type": "pwm_duty", "pin": pin_id, "duty": duty})


def emit_pwm_deinit(pin_id: str) -> None:
    """Emit a PWM deinitialization event.

    Args:
        pin_id: Pin identifier string.
    """
    _emit({"type": "pwm_deinit", "pin": pin_id})


def emit_neopixel_init(pin_id: str, count: int) -> None:
    """Emit NeoPixel initialization event."""
    _emit({"type": "neopixel_init", "pin": pin_id, "n": count})


def emit_neopixel_write(pixels: list) -> None:
    """Emit NeoPixel write event with pixel colors."""
    _emit({"type": "neopixel_write", "pixels": pixels})


def _emit(event: Dict[str, Any]) -> None:
    """Emit event to stdout (for VS Code) and all registered reporters.
    
    This ALWAYS prints to stdout with the __EMU__ prefix so the VS Code
    extension can receive events. Reporters are optional for testing.
    """
    # Always print to stdout for VS Code extension (one write, under a lock,
    # so concurrent timer-thread events never interleave mid-line).
    line = f"{EVENT_PREFIX}{json.dumps(event)}\n"
    with _emit_lock:
        sys.stdout.write(line)
        sys.stdout.flush()
    
    # Also call any registered reporters (for testing)
    for reporter in list(_reporters):
        try:
            reporter(event)
        except Exception:
            # Ignore reporter errors to avoid breaking emulator
            continue
