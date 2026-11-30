"""MicroPython ``esp32`` module emulator (ESP32-specific hardware).

Everything is simulated in memory: the partition table is fixed, NVS lives in
a dictionary and the RMT/ULP/PCNT classes record their configuration.

See: https://docs.micropython.org/en/latest/library/esp32.html
"""
import errno as _errno

import state

# Wake-up trigger levels and heap capability flags. The docs give no values.
WAKEUP_ALL_LOW = 0
WAKEUP_ANY_HIGH = 1
HEAP_DATA = 1
HEAP_EXEC = 2

_wake = {"touch": False, "ulp": False, "ext0": None, "ext1": None, "gpio": None}
_gpio_hold = False


def wake_on_touch(wake: bool) -> None:
    """Enable or disable wake-up from deep sleep by a touch pad."""
    _wake["touch"] = bool(wake)


def wake_on_ulp(wake: bool) -> None:
    """Enable or disable wake-up from deep sleep by the ULP coprocessor."""
    _wake["ulp"] = bool(wake)


def wake_on_ext0(pin, level: int) -> None:
    """Wake from deep sleep when ``pin`` reaches ``level`` (None disables)."""
    _wake["ext0"] = None if pin is None else (pin, level)


def wake_on_ext1(pins, level: int) -> None:
    """Wake from deep sleep when ``pins`` reach ``level`` (``WAKEUP_*`` constants)."""
    _wake["ext1"] = None if pins is None else (tuple(pins), level)


def wake_on_gpio(pins, level: int) -> None:
    """Wake the SoC from sleep when any of ``pins`` reaches ``level`` (v1.27)."""
    _wake["gpio"] = None if pins is None else (tuple(pins), level)


def gpio_deep_sleep_hold(enable: bool) -> None:
    """Keep GPIO output state through deep sleep."""
    global _gpio_hold
    _gpio_hold = bool(enable)


def raw_temperature() -> int:
    """Return the raw internal temperature sensor reading (fixed in the emulator)."""
    return 128


def idf_heap_info(capabilities: int) -> list:
    """Return ``[(total, free, largest_free_block, min_free), ...]`` heap regions."""
    if capabilities == HEAP_EXEC:
        return [(131072, 98304, 90112, 94208)]
    return [(262144, 180224, 131072, 163840), (65536, 40960, 32768, 36864)]


def idf_task_info() -> tuple:
    """Return ``(total_runtime, [(id, name, state, priority, runtime, stack, core), ...])``."""
    return (1000000, [(1, "IDLE0", 1, 0, 450000, 1000, 0),
                      (2, "IDLE1", 1, 0, 450000, 1000, 1),
                      (3, "mp_task", 0, 1, 100000, 8192, 0)])


class Partition:
    """A flash partition acting as a RAM-backed block device."""

    BOOT = 0
    RUNNING = 1
    TYPE_APP = 0
    TYPE_DATA = 1

    # (type, subtype, address, size, label, encrypted)
    _TABLE = [
        (0, 0x00, 0x010000, 0x100000, "factory", False),
        (1, 0x02, 0x009000, 0x006000, "nvs", False),
        (1, 0x81, 0x200000, 0x100000, "vfs", False),
    ]
    _storage: dict = {}

    def __init__(self, id, block_size: int = 4096, /) -> None:
        """Create a partition from a label, or ``Partition.BOOT``/``RUNNING``.

        Args:
            id: Partition label, or ``Partition.BOOT`` / ``Partition.RUNNING``.
            block_size: Block size in bytes for the block-device interface.

        Raises:
            OSError: ``ENOENT`` if no partition matches.
        """
        if id in (self.BOOT, self.RUNNING) and not isinstance(id, str):
            info = self._TABLE[0]
        else:
            matches = [p for p in self._TABLE if p[4] == id]
            if not matches:
                raise OSError(_errno.ENOENT, "ESP_ERR_NOT_FOUND")
            info = matches[0]
        self._info = info
        self._block_size = block_size
        self._data = self._storage.setdefault(info[4], bytearray(info[3]))

    @classmethod
    def find(cls, type: int = TYPE_APP, subtype: int = 0xFF, label=None,
             block_size: int = 4096) -> list:
        """Return the partitions matching ``type``/``subtype``/``label``."""
        found = [p for p in cls._TABLE
                 if p[0] == type and subtype in (0xFF, p[1]) and label in (None, p[4])]
        return [cls(p[4], block_size) for p in found]

    def info(self) -> tuple:
        """Return ``(type, subtype, addr, size, label, encrypted)``."""
        return self._info

    def readblocks(self, block_num: int, buf, offset: int = 0) -> int:
        """Read blocks into ``buf`` (``offset`` is a byte offset within the block)."""
        start = block_num * self._block_size + offset
        view = memoryview(buf).cast("B")
        view[:] = self._data[start:start + len(view)]
        return 0

    def writeblocks(self, block_num: int, buf, offset: int = 0) -> int:
        """Write ``buf`` to blocks; without ``offset`` the block is erased first."""
        start = block_num * self._block_size + offset
        data = bytes(memoryview(buf).cast("B"))
        self._data[start:start + len(data)] = data
        return 0

    def ioctl(self, cmd: int, arg: int):
        """Block-device control: 4 block count, 5 block size, 6 erase block size."""
        if cmd == 4:
            return len(self._data) // self._block_size
        if cmd in (5, 6):
            return self._block_size
        return 0 if cmd in (1, 2, 3) else None

    def set_boot(self) -> None:
        """Make this the partition the device boots from next."""
        state.emit_event("esp32_set_boot", {"label": self._info[4]})

    def get_next_update(self) -> "Partition":
        """Return the next OTA partition (the single app partition here)."""
        return Partition(self._TABLE[0][4], self._block_size)

    @staticmethod
    def mark_app_valid_cancel_rollback() -> None:
        """Confirm the running app after an OTA update (no effect here)."""


class NVS:
    """Non-volatile storage for one namespace (kept in memory)."""

    _spaces: dict = {}

    def __init__(self, namespace: str) -> None:
        """Open (creating if needed) ``namespace``."""
        self._store = self._spaces.setdefault(namespace, {})

    def _get(self, key: str):
        """Return the stored value or raise the ESP-IDF not-found error."""
        if key not in self._store:
            raise OSError(0x1102, "ESP_ERR_NVS_NOT_FOUND")
        return self._store[key]

    def set_i32(self, key: str, value: int) -> None:
        """Store a signed 32-bit integer."""
        if not -(2 ** 31) <= value < 2 ** 31:
            raise OverflowError("value does not fit in 32 bits")
        self._store[key] = ("i32", value)

    def get_i32(self, key: str) -> int:
        """Return the 32-bit integer stored under ``key``."""
        return self._get(key)[1]

    def set_blob(self, key: str, value) -> None:
        """Store a bytes-like blob."""
        self._store[key] = ("blob", bytes(value))

    def get_blob(self, key: str, buffer) -> int:
        """Copy the blob under ``key`` into ``buffer``; return its length."""
        blob = self._get(key)[1]
        if len(buffer) < len(blob):
            raise OSError(0x1106, "ESP_ERR_NVS_INVALID_LENGTH")
        buffer[:len(blob)] = blob
        return len(blob)

    def erase_key(self, key: str) -> None:
        """Delete ``key``."""
        self._get(key)
        del self._store[key]

    def commit(self) -> None:
        """Write pending changes to flash (already durable in memory)."""


class PCNT:
    """Pulse counter unit with a signed 16-bit value."""

    IRQ_ZERO = 1
    IRQ_MIN = 2
    IRQ_MAX = 4
    IRQ_THRESHOLD0 = 8
    IRQ_THRESHOLD1 = 16
    # Edge/level action constants for init(); the docs give no values.
    IGNORE = 0
    INCREMENT = 1
    DECREMENT = 2
    HOLD = 3
    REVERSE = 4
    NORMAL = 5

    _instances: dict = {}

    def __new__(cls, id: int, *args, **kwargs):
        """Return the singleton PCNT unit for ``id``."""
        inst = cls._instances.get(id)
        if inst is None:
            inst = super().__new__(cls)
            inst._id = id
            inst._value = 0
            inst._handler = None
            inst._trigger = cls.IRQ_ZERO
            cls._instances[id] = inst
        return inst

    def __init__(self, id: int, *args, **kwargs) -> None:
        """Initialise the unit when any ``init`` arguments are given."""
        if args or kwargs:
            self.init(*args, **kwargs)

    def init(self, *args, **kwargs) -> None:
        """Configure the counter (pins, edges, limits, thresholds, filter)."""
        self._config = dict(kwargs)
        self._value = 0

    def value(self, value=None) -> int:
        """Return the count; with an argument, set it (returns the previous count)."""
        previous = self._value
        if value is not None:
            self._value = value
        return previous

    def irq(self, handler=None, trigger: int = IRQ_ZERO):
        """Set the handler called on the ``trigger`` events (stored, never fired)."""
        self._handler = handler
        self._trigger = trigger
        return None


class RMT:
    """Remote-control transceiver channel: records the pulses it is asked to send."""

    PULSE_MAX = 32767
    _SOURCE_HZ = 80_000_000

    def __init__(self, channel: int, *, pin=None, resolution_hz: int = 10_000_000,
                 clock_div=None, idle_level: bool = False, num_symbols: int = 48,
                 tx_carrier=None) -> None:
        """Create an RMT transmit channel.

        Args:
            channel: Channel number.
            pin: Output pin.
            resolution_hz: Tick resolution (preferred over ``clock_div``).
            clock_div: Divider of the 80 MHz source clock.
            idle_level: Output level when idle.
            num_symbols: Hardware symbol memory size.
            tx_carrier: ``(freq, duty, level)`` carrier modulation or None.
        """
        self._channel = channel
        self._pin = pin
        self._div = clock_div if clock_div else self._SOURCE_HZ // resolution_hz
        self._idle = idle_level
        self._loop = False
        self._loop_count = 0
        self._active = True
        self.pulses = []
        self._bitstream = (True, True)

    def source_freq(self) -> int:
        """Return the source clock frequency in Hz."""
        return self._SOURCE_HZ

    def clock_div(self) -> int:
        """Return the clock divider."""
        return self._div

    def wait_done(self, *, timeout: int = 0) -> bool:
        """Return True: transmissions complete instantly in the emulator."""
        return True

    def loop(self, enable_loop: bool) -> None:
        """Enable or disable looping of the next transmission."""
        self._loop = bool(enable_loop)

    def loop_count(self, n: int) -> None:
        """Set how many times to repeat a looped transmission (0 means forever)."""
        self._loop_count = n

    def write_pulses(self, duration, data=True) -> None:
        """Record a pulse train: ``duration`` is a list of tick lengths or a single int.

        Args:
            duration: Durations in ticks, alternating level from ``data``.
            data: Starting level (``True``/``False``) or a list of levels.
        """
        if isinstance(duration, int):
            duration = [duration]
        self.pulses.append((list(duration), data))
        state.emit_event("rmt_write", {"channel": self._channel, "count": len(duration)})

    def active(self, boolean=None) -> bool:
        """Return whether a transmission is in progress (never, here)."""
        return False

    def bitstream_channel(self, value=None):
        """Get or set the channel used for bit-stream output (accepted, stored)."""
        if value is not None:
            self._bitstream_channel = value
        return getattr(self, "_bitstream_channel", None)

    def bitstream_rmt(self, value=None):
        """Get or set whether ``machine.bitstream`` uses RMT (accepted, stored)."""
        if value is not None:
            self._bitstream_rmt = bool(value)
        return getattr(self, "_bitstream_rmt", False)

    def deinit(self) -> None:
        """Release the channel."""
        self._active = False


class ULP:
    """Ultra-low-power coprocessor: stores the loaded program, runs nothing."""

    def __init__(self) -> None:
        """Create the ULP handle."""
        self._program = b""
        self._periods = {}

    def load_binary(self, load_addr: int, program_binary) -> None:
        """Load ``program_binary`` at ``load_addr`` in RTC slow memory."""
        self._program = bytes(program_binary)
        self._load_addr = load_addr

    def run(self, entry_point: int) -> None:
        """Start the ULP at ``entry_point`` (recorded only)."""
        state.emit_event("ulp_run", {"entry": entry_point})

    def set_wakeup_period(self, period_index: int, period_us: int) -> None:
        """Set one of the five wake-up periods in microseconds."""
        self._periods[period_index] = period_us


class LDO:
    """On-chip LDO regulator channel (ESP32-P4)."""

    def __init__(self, channel: int, voltage_mv: int, adjustable: bool = False) -> None:
        """Enable LDO ``channel`` at ``voltage_mv`` millivolts."""
        self._channel = channel
        self._voltage = voltage_mv
        self._adjustable = adjustable
        self._released = False

    def adjust_voltage(self, voltage_mv: int) -> None:
        """Change the output voltage (only if created with ``adjustable=True``)."""
        if not self._adjustable:
            raise OSError(_errno.EPERM, "LDO is not adjustable")
        self._voltage = voltage_mv

    def release(self) -> None:
        """Release the regulator."""
        self._released = True
