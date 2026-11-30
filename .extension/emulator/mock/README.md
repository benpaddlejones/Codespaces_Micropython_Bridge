# MicroPython Mock Module System

This directory contains the mock implementation of MicroPython modules for the hardware emulator. It allows MicroPython code to run in a standard Python environment while simulating hardware interactions.

## Directory Structure

```
mock/
├── README.md              # This file
├── AUDIT_REPORT.md        # API completeness audit results
├── __init__.py            # Module initialization
├── runner.py              # Script runner with error handling
├── state.py               # Global emulator state management
├── micropython/           # Mock MicroPython modules
│   ├── __init__.py
│   ├── machine.py         # Core hardware: Pin, PWM, ADC, I2C, SPI, UART, Timer
│   ├── micropython.py     # MicroPython-specific functions
│   ├── utime.py           # Time functions (primary implementation)
│   ├── time.py            # Alias for utime
│   ├── gc.py              # Garbage collection
│   ├── network.py         # WLAN networking
│   ├── neopixel.py        # WS2812 LED control
│   ├── rp2.py             # RP2040-specific: PIO, StateMachine
│   └── u*.py              # Legacy u-prefixed modules (re-exports)
└── typings/               # Type stubs for Pylance IntelliSense
    ├── pyrightconfig.json # Pylance configuration
    ├── machine.pyi
    ├── micropython.pyi
    └── *.pyi              # Type stubs for all modules
```

## Architecture

### Event System

All hardware interactions emit events through `state.emit_event()`:

```python
state.emit_event("event_type", {"key": "value"})
```

Events are JSON-serialized with a `__EMU__` prefix for the VS Code extension to parse:

```
__EMU__{"event": "pin_set", "data": {"id": "25", "value": 1}}
```

### State Management

The `state.py` module provides:

- Pin state tracking (`register_pin`, `set_pin_value`, `get_pin_value`)
- ADC simulation (`set_adc_value`, `get_adc_value`)
- I2C device simulation (`register_i2c_device`, `get_i2c_devices`, `get_i2c_response`)
- Event emission (`emit_event`)

### Type Stubs

The `typings/` directory contains `.pyi` files that provide:

- IntelliSense/autocomplete in VS Code
- Type checking via Pylance
- Documentation for API signatures

## Adding New Methods

When MicroPython adds new methods, follow this process:

### 1. Check Official Documentation

- [MicroPython Library Reference](https://docs.micropython.org/en/latest/library/)
- [RP2040 Specifics](https://docs.micropython.org/en/latest/rp2/quickref.html)

### 2. Implement in Mock Module

```python
# micropython/machine.py

def new_method(self, param: int) -> int:
    """Brief description of what this does.

    Args:
        param: Description of parameter

    Returns:
        Description of return value
    """
    state.emit_event("class_method", {"param": param})
    return simulated_result
```

### 3. Update Type Stubs

```python
# typings/machine.pyi

def new_method(self, param: int) -> int: ...
```

### 4. Update Audit Report

Add/update the entry in `AUDIT_REPORT.md`.

## Module Reference

### machine.py - Hardware Peripherals

| Class       | Methods                                                                                                                                                            | Notes                  |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------- |
| **Pin**     | `__init__`, `value`, `on`, `off`, `toggle`, `irq`, `init`, `mode`, `pull`, `drive`, `low`, `high`                                                                  | GPIO control           |
| **PWM**     | `__init__`, `init`, `freq`, `duty_u16`, `duty_ns`, `deinit`                                                                                                        | Pulse width modulation |
| **ADC**     | `__init__`, `read_u16`, `read`, `read_uv`, `set_simulated_value`                                                                                                   | Analog input           |
| **I2C**     | `__init__`, `scan`, `register_device`, `writeto`, `readfrom`, `writeto_mem`, `readfrom_mem`, `readfrom_mem_into`, `start`, `stop`, `readinto`, `write`, `writevto` | I2C bus                |
| **SoftI2C** | Inherits from I2C                                                                                                                                                  | Software I2C           |
| **SPI**     | `__init__`, `init`, `deinit`, `read`, `readinto`, `write`, `write_readinto`                                                                                        | SPI bus                |
| **SoftSPI** | Inherits from SPI                                                                                                                                                  | Software SPI           |
| **Timer**   | `__init__`, `init`, `deinit`, `value`                                                                                                                              | Hardware timers        |
| **UART**    | `__init__`, `init`, `deinit`, `any`, `read`, `readinto`, `readline`, `write`, `sendbreak`, `txdone`, `flush`                                                       | Serial UART            |
| **WDT**     | `__init__`, `feed`                                                                                                                                                 | Watchdog timer         |
| **RTC**     | `__init__`, `init`, `datetime`, `alarm`, `alarm_left`, `cancel`, `irq`                                                                                             | Real-time clock        |

**Module Functions:** `reset`, `soft_reset`, `freq`, `unique_id`, `idle`, `lightsleep`, `deepsleep`, `disable_irq`, `enable_irq`, `bootloader`, `time_pulse_us`, `bitstream`

**Memory Access:** `mem8`, `mem16`, `mem32` (subscriptable)

### utime.py - Time Functions

| Function                     | Notes                        |
| ---------------------------- | ---------------------------- |
| `sleep(s)`                   | Sleep for seconds            |
| `sleep_ms(ms)`               | Sleep for milliseconds       |
| `sleep_us(us)`               | Sleep for microseconds       |
| `ticks_ms()`                 | Millisecond counter          |
| `ticks_us()`                 | Microsecond counter          |
| `ticks_cpu()`                | CPU ticks counter            |
| `ticks_add(ticks, delta)`    | Add to tick value            |
| `ticks_diff(ticks1, ticks2)` | Difference between ticks     |
| `time()`                     | Unix timestamp (seconds)     |
| `time_ns()`                  | Unix timestamp (nanoseconds) |
| `localtime([secs])`          | Local time tuple             |
| `gmtime([secs])`             | UTC time tuple               |
| `mktime(tuple)`              | Tuple to timestamp           |

### Added for MicroPython v1.24 - v1.29

| Item | Since | Notes |
| --- | --- | --- |
| `Timer(id, **kwargs)`, `Timer.init(hard=)` | docs | Constructor forwards keyword args to `init()`; `id` is positional-only |
| `UART.irq()` + `IRQ_RX/RXIDLE/TXIDLE/BREAK` | 1.24 | Fires from the loopback path and `sendbreak()`; returns an object with `flags()` |
| `network.ipconfig()` (`dns`, `prefer`), `network.PPP` | 1.24 | `PPP` is a state-only stub |
| `WLAN.IF_STA/IF_AP`, `network.STAT_CONNECT_FAIL` | 1.25 | `STA_IF`/`AP_IF` still work |
| `I2C()`/`SPI()` with no id, `I2C(timeout=)`, `I2C.deinit()` | 1.25 / 1.29 | Default bus id is 0 |
| `sys.implementation._build` | 1.25 | Set from `--board` / `MOCK_BOARD` (e.g. `RPI_PICO_W`) |
| `vfs.mount()` with no arguments | 1.25 | Lists `(fsobj, mount_point)` |
| `machine.I2CTarget` | 1.26 | Drive from tests with `_controller_write()` / `_controller_read()` |
| `machine.Counter`, `machine.Encoder` | 1.26 | esp32/mimxrt only on real boards; drive with `_count()` |
| `machine.mem_backup()` | 1.29 | One 8-word region; `-1` returns all regions |
| `rp2.DMATimer` | 1.29 | Four timers, `freq = sysclk * X / Y` |
| `WDT(id, timeout)` | docs | Previously `WDT(timeout)`; use `timeout=` by keyword |

| `machine.DAC`, `I2S`, `SDCard`, `USBDevice` | docs | RAM-backed / recording implementations |
| `network.AbstractNIC`, `LAN`, `WIZNET5K`, WLAN constants, CSI methods | docs | `WLAN`, `LAN`, `PPP` and `WIZNET5K` share the base class; `WLAN.connect(ssid, key, *, bssid)` |
| `rp2.asm_pio` / `asm_pio_encode` / `PIOASMError` | docs | A real two-pass PIO assembler (verified against the documented `set(0, 1)` = 57345 and datasheet encodings); programs are not executed |
| `rp2.PIO`, `StateMachine.init`, `rp2.DMA` | docs | 32-word instruction memory with `ENOMEM`; DMA copies between buffers, packs/unpacks the CTRL register |
| `btree`, `cryptolib`, `espnow`, `aioespnow`, `esp32`, `bluetooth` | docs | In-memory implementations (AES is real and tested against NIST vectors) |
| `binascii.crc32`, `zlib.compress`, `socket` stream methods, `io.IOBase`, `asyncio.Loop/Stream/wait_for_ms`, `vfs.Vfs*`, `os.mount`, `sys.atexit`, `platform.processor`, `micropython.heap_locked` | 1.24-1.29 | See the code |

Not emulated because the 1.29 docs don't document them: `UART.readinto1` and the WPA3 `SEC_*` WLAN constants.

**Mocks are supersets.** A mock installed under a stdlib name (`re`, `json`, `io`, `zlib`, `collections` ...) receives every attribute it lacks from the real module (`_fill_from_shadowed` in `runner.py`), because stdlib modules such as `gzip`, `email` and `urllib` need them.

### rp2.py - RP2040 Specific

| Item               | Type      | Notes                  |
| ------------------ | --------- | ---------------------- |
| `PIO`              | class     | PIO peripheral control |
| `StateMachine`     | class     | PIO state machine      |
| `asm_pio`          | decorator | PIO assembly programs  |
| `Flash`            | class     | Internal flash access  |
| `DMA`              | class     | DMA controller         |
| `bootsel_button()` | function  | BOOTSEL button state   |

### micropython.py - MicroPython Specific

| Function                              | Notes                    |
| ------------------------------------- | ------------------------ |
| `const(val)`                          | Constant optimization    |
| `native`                              | Native code decorator    |
| `viper`                               | Viper compiler decorator |
| `alloc_emergency_exception_buf(size)` | Emergency buffer         |
| `opt_level([level])`                  | Optimization level       |
| `mem_info([verbose])`                 | Memory info              |
| `qstr_info([verbose])`                | String info              |
| `stack_use()`                         | Stack usage              |
| `heap_lock()`                         | Lock heap                |
| `heap_unlock()`                       | Unlock heap              |
| `kbd_intr(chr)`                       | Keyboard interrupt char  |
| `schedule(func, arg)`                 | Schedule function        |

## Timers and interrupts

`machine.Timer` callbacks run on background threads and `Pin.irq()` handlers
run when a pin changes value (from the script, a Timer callback, or
`state.update_pin()`, which is how a test or the webview simulates an input).
All handlers go through `machine._dispatch`, so they never overlap and are held
back (one per source) while `machine.disable_irq()` is in effect.

Differences from hardware: a level trigger fires when the pin *enters* the level
rather than continuously, hard and soft interrupts are treated the same, and
timing is as accurate as Python threads allow (a few milliseconds).

A run normally ends when the script ends. The VS Code panel (and
`--wait-for-timers` / `EMULATOR_WAIT_FOR_TIMERS=1`) keeps it alive while a Timer
is active, like a board running a timer after `main.py` finishes.

## Driving inputs from the panel

The emulator panel's **Digital Inputs** section lists every pin the script
configures as an input. **Hold** presses the button while the mouse (or Space /
Enter) is down; **Latch** keeps it pressed. The pull resistor decides the level:
a pull-up input idles at 1 and reads 0 while pressed; a pull-down or floating
input idles at 0 and reads 1 while pressed.

How it works: the webview posts `pin_input`, the extension validates it and
writes `__EMU_IN__{"type":"pin_input","pin":"14","value":0}` to the emulator's
stdin, and `runner.apply_command` holds the pin at that level. The change goes
through `state.update_pin`, so `pin.value()` and `Pin.irq()` handlers see it.
Pins the script drives as outputs ignore it. The level is remembered, so a pin
created after the click starts there.

The reader only runs when `EMULATOR_STDIN_COMMANDS=1` (the extension sets it),
so scripts that call `input()` in a plain run are unaffected. To simulate an
input from a test, call `runner.apply_command({...})` or
`state.update_pin("14", 0, "IN")`.

The panel's **ADC override** and **I2C read response** controls use the same
channel:

| Message | Effect in the script |
| --- | --- |
| `adc_set_value` `{pin, value 0-65535}` | `ADC` reads of that GPIO return `value` instead of noise. `ADC(0)`-`ADC(3)` are the rp2 channel numbers for GP26-GP29, so one override reaches `ADC(Pin(26))`, `ADC(26)` and `ADC(0)`. |
| `adc_clear_override` `{pin}` | Back to noise. |
| `i2c_read_response` `{data: [0-255, ...]}` (1-256 bytes) | Every I2C read returns these bytes (padded with zeros or truncated to the read size). It wins over `state.set_i2c_response()`. |
| `i2c_clear_response` | Back to the per-device and automatic responses. |

Overrides persist in the panel across runs, so the extension remembers them and
passes them to each new process in `EMULATOR_INITIAL_COMMANDS` (a JSON list of
the same command objects). They are applied before the script starts, so the
first read already sees them; sending them over stdin would race the script.
Invalid commands are refused (and reported on stderr when they come from
`EMULATOR_INITIAL_COMMANDS`).

## Completeness against the official docs

`test/test_api_completeness.py` fails if a documented MicroPython 1.29 API is
missing from the mock and not explained in `test/api_allowlist.json`:

```bash
python3 .extension/emulator/mock/runner.py test/test_api_completeness.py
API_STRICT=1 python3 .extension/emulator/mock/runner.py test/test_api_completeness.py   # list remaining TODOs
```

When you implement something from the allowlist, delete its entry (the test
reports stale entries). It checks that names exist and that keyword-only
parameters from the documented signature are accepted; it does not check
behaviour.

## Testing Changes

After making changes:

1. **Compile Extension**

   ```bash
   cd .extension && npm run compile
   ```

2. **Run Emulator Demo**

   ```bash
   # Use VS Code command: "Pico Bridge: Run in Emulator"
   # With py_scripts/emulator_demo.py
   ```

3. **Check for Errors**
   ```bash
   cd .extension && npm run lint
   ```

## Common Patterns

### Simulating Hardware State

For hardware that needs to return simulated values:

```python
# Check if webview has set a value
sim_value = state.get_some_value(self._id)
if sim_value is not None:
    return sim_value

# Otherwise return reasonable default
return default_value
```

### Preventing Infinite Loops

Common patterns that cause infinite loops need default responses:

```python
# Bad: while not i2c.scan(): pass
# Solution: scan() returns default devices by default

def scan(self) -> list[int]:
    devices = state.get_i2c_devices(self._id)
    if not devices:
        devices = [0x27, 0x3C, 0x68, 0x76]  # Default devices
    return devices
```

### UART Loopback

UART has loopback enabled by default for testing:

```python
class UART:
    _loopback_enabled = True  # Data written appears in RX buffer
```

## Versioning

Track MicroPython version compatibility in the module docstrings:

```python
"""MicroPython machine module emulator.

Compatible with: MicroPython v1.29 (RP2040/RP2350)
Last API audit: November 2026
"""
```

## Resources

- [MicroPython Documentation](https://docs.micropython.org/)
- [MicroPython GitHub](https://github.com/micropython/micropython)
- [RP2040 Datasheet](https://datasheets.raspberrypi.com/rp2040/rp2040-datasheet.pdf)
