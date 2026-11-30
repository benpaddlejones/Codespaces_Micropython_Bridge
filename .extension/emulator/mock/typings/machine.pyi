"""Type stubs for MicroPython machine module."""
from typing import Callable, Optional, Union

class Pin:
    """GPIO Pin control."""
    IN: int
    OUT: int
    PULL_UP: int
    PULL_DOWN: int
    IRQ_RISING: int
    IRQ_FALLING: int

    def __init__(
        self,
        id: Union[int, str],
        mode: int = ...,
        pull: Optional[int] = ...,
        value: Optional[int] = ...,
    ) -> None: ...
    def value(self, val: Optional[int] = ...) -> int: ...
    def on(self) -> None: ...
    def off(self) -> None: ...
    def high(self) -> None: ...
    def low(self) -> None: ...
    def toggle(self) -> None: ...
    def init(
        self,
        mode: int = ...,
        pull: Optional[int] = ...,
        value: Optional[int] = ...,
    ) -> None: ...
    def mode(self, mode: Optional[int] = ...) -> Optional[int]: ...
    def pull(self, pull: Optional[int] = ...) -> Optional[int]: ...
    def drive(self, drive: Optional[int] = ...) -> Optional[int]: ...
    def irq(
        self,
        handler: Optional[Callable[["Pin"], None]] = ...,
        trigger: int = ...,
    ) -> None: ...

class PWM:
    """Pulse Width Modulation control."""
    def __init__(self, pin: Pin, freq: int = ..., duty_u16: int = ...) -> None: ...
    def init(
        self,
        *,
        freq: int = ...,
        duty_u16: int = ...,
        duty_ns: int = ...,
    ) -> None: ...
    def freq(self, value: Optional[int] = ...) -> Optional[int]: ...
    def duty_u16(self, value: Optional[int] = ...) -> Optional[int]: ...
    def duty_ns(self, value: Optional[int] = ...) -> Optional[int]: ...
    def deinit(self) -> None: ...

class ADC:
    """Analog to Digital Converter."""
    TEMP_SENSOR: int
    def __init__(self, pin: Union[Pin, int]) -> None: ...
    def read_u16(self) -> int: ...
    def read(self) -> int: ...
    def read_uv(self) -> int: ...

class I2C:
    """I2C bus communication."""
    def __init__(
        self,
        id: int = ...,
        *,
        scl: Optional[Pin] = ...,
        sda: Optional[Pin] = ...,
        freq: int = ...,
        timeout: int = ...,
    ) -> None: ...
    def init(self, scl: Optional[Pin] = ..., sda: Optional[Pin] = ..., *, freq: int = ...) -> None: ...
    def deinit(self) -> None: ...
    def readfrom_into(self, addr: int, buf: bytearray, stop: bool = ..., /) -> None: ...
    def scan(self) -> list[int]: ...
    def register_device(self, addr: int) -> None: ...
    def writeto(self, addr: int, buf: bytes, stop: bool = ...) -> int: ...
    def readfrom(self, addr: int, nbytes: int, stop: bool = ...) -> bytes: ...
    def writeto_mem(self, addr: int, memaddr: int, buf: bytes, *, addrsize: int = ...) -> None: ...
    def readfrom_mem(self, addr: int, memaddr: int, nbytes: int, *, addrsize: int = ...) -> bytes: ...
    def readfrom_mem_into(self, addr: int, memaddr: int, buf: bytearray, *, addrsize: int = ...) -> None: ...
    # Low-level I2C primitives
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def readinto(self, buf: bytearray, nack: bool = ...) -> None: ...
    def write(self, buf: bytes) -> int: ...
    def writevto(self, addr: int, vector: list, stop: bool = ...) -> int: ...

class SoftI2C(I2C):
    """Software I2C implementation."""
    def __init__(self, scl: Pin, sda: Pin, *, freq: int = ..., timeout: int = ...) -> None: ...

class SPI:
    """SPI bus communication."""
    MSB: int
    LSB: int

    def __init__(
        self,
        id: int = ...,
        baudrate: int = ...,
        *,
        polarity: int = ...,
        phase: int = ...,
        bits: int = ...,
        firstbit: int = ...,
        sck: Optional[Pin] = ...,
        mosi: Optional[Pin] = ...,
        miso: Optional[Pin] = ...,
    ) -> None: ...
    def init(
        self,
        baudrate: int = ...,
        *,
        polarity: int = ...,
        phase: int = ...,
        bits: int = ...,
        firstbit: int = ...,
    ) -> None: ...
    def deinit(self) -> None: ...
    def read(self, nbytes: int, write: int = ...) -> bytes: ...
    def readinto(self, buf: bytearray, write: int = ...) -> None: ...
    def write(self, buf: bytes) -> None: ...
    def write_readinto(self, write_buf: bytes, read_buf: bytearray) -> None: ...

class SoftSPI(SPI):
    """Software SPI implementation."""
    def __init__(
        self,
        baudrate: int = ...,
        *,
        polarity: int = ...,
        phase: int = ...,
        bits: int = ...,
        firstbit: int = ...,
        sck: Pin,
        mosi: Pin,
        miso: Pin,
    ) -> None: ...

class Timer:
    """Hardware timer."""
    ONE_SHOT: int
    PERIODIC: int

    def __init__(self, id: int = ..., /, **kwargs: object) -> None: ...
    def init(
        self,
        *,
        mode: int = ...,
        freq: int = ...,
        period: int = ...,
        callback: Optional[Callable[["Timer"], None]] = ...,
        hard: bool = ...,
    ) -> None: ...
    def deinit(self) -> None: ...
    def value(self) -> int: ...

class _IRQ:
    """Object returned by ``irq()``; ``flags()`` reports what fired."""
    def flags(self) -> int: ...

class UART:
    """Serial UART communication."""
    RTS: int
    CTS: int
    IRQ_RXIDLE: int
    IRQ_RX: int
    IRQ_TXIDLE: int
    IRQ_BREAK: int
    def __init__(
        self,
        id: int,
        baudrate: int = ...,
        bits: int = ...,
        parity: Optional[int] = ...,
        stop: int = ...,
        *,
        tx: Optional[Pin] = ...,
        rx: Optional[Pin] = ...,
    ) -> None: ...
    def init(
        self,
        baudrate: int = ...,
        bits: int = ...,
        parity: Optional[int] = ...,
        stop: int = ...,
    ) -> None: ...
    def deinit(self) -> None: ...
    def irq(
        self,
        handler: Optional[Callable[["UART"], None]] = ...,
        trigger: int = ...,
        hard: bool = ...,
    ) -> _IRQ: ...
    def any(self) -> int: ...
    def read(self, nbytes: Optional[int] = ...) -> Optional[bytes]: ...
    def readinto(self, buf: bytearray, nbytes: Optional[int] = ...) -> Optional[int]: ...
    def readline(self) -> Optional[bytes]: ...
    def write(self, buf: bytes) -> Optional[int]: ...
    def sendbreak(self) -> None: ...
    def txdone(self) -> bool: ...
    def flush(self) -> None: ...
    @classmethod
    def enable_loopback(cls, enabled: bool = ...) -> None: ...

class WDT:
    """Watchdog timer."""
    def __init__(self, id: object = ..., timeout: int = ...) -> None: ...
    def feed(self) -> None: ...

class RTC:
    """Real-time clock."""
    def __init__(self, id: int = ...) -> None: ...
    def init(self, datetime: tuple[int, int, int, int, int, int, int, int]) -> None: ...
    def datetime(
        self, datetimetuple: Optional[tuple[int, int, int, int, int, int, int, int]] = ...
    ) -> tuple[int, int, int, int, int, int, int, int]: ...
    def alarm(self, id: int, time: Optional[tuple] = ..., *, repeat: bool = ...) -> None: ...
    def alarm_left(self, id: int = ...) -> int: ...
    def cancel(self, id: int = ...) -> None: ...
    def irq(self, *, trigger: int = ..., handler: Optional[Callable] = ..., wake: int = ...) -> None: ...

def reset() -> None:
    """Reset the device."""
    ...

def soft_reset() -> None:
    """Soft reset the device."""
    ...

def freq(hz: Optional[int] = ...) -> int:
    """Get or set CPU frequency."""
    ...

def unique_id() -> bytes:
    """Returns a unique identifier for the board/SoC."""
    ...

def idle() -> None:
    """Wait for an interrupt."""
    ...

def lightsleep(time_ms: Optional[int] = ...) -> None:
    """Light sleep mode."""
    ...

def deepsleep(time_ms: Optional[int] = ...) -> None:
    """Deep sleep mode."""
    ...

def disable_irq() -> int:
    """Disable interrupts, returning previous state."""
    ...

def enable_irq(state: int) -> None:
    """Re-enable interrupts."""
    ...

def bootloader(timeout: int = ...) -> None:
    """Enter bootloader mode."""
    ...

def time_pulse_us(pin: Pin, pulse_level: int, timeout_us: int = ...) -> int:
    """Time a pulse on a pin in microseconds."""
    ...

def bitstream(pin: Pin, encoding: int, timing: tuple, data: bytes) -> None:
    """Transmit a bitstream on a pin."""
    ...

class _MemoryAccess:
    """Memory-mapped register access."""
    def __getitem__(self, addr: int) -> int: ...
    def __setitem__(self, addr: int, value: int) -> None: ...

mem8: _MemoryAccess
mem16: _MemoryAccess
mem32: _MemoryAccess



class I2CTarget:
    """I2C target (peripheral) device (v1.26+, rp2 and esp32)."""
    IRQ_ADDR_MATCH_READ: int
    IRQ_ADDR_MATCH_WRITE: int
    IRQ_READ_REQ: int
    IRQ_WRITE_REQ: int
    IRQ_END_READ: int
    IRQ_END_WRITE: int
    memaddr: int

    def __init__(
        self,
        id: int = ...,
        addr: Optional[int] = ...,
        *,
        addrsize: int = ...,
        mem: Optional[bytearray] = ...,
        mem_addrsize: int = ...,
        scl: Optional[Pin] = ...,
        sda: Optional[Pin] = ...,
    ) -> None: ...
    def deinit(self) -> None: ...
    def readinto(self, buf: bytearray) -> int: ...
    def write(self, buf: bytes) -> int: ...
    def irq(
        self,
        handler: Optional[Callable[["I2CTarget"], None]] = ...,
        trigger: int = ...,
        hard: bool = ...,
    ) -> _IRQ: ...

class Counter:
    """Pulse counter (v1.26+, esp32 and mimxrt)."""
    RISING: int
    FALLING: int
    UP: int
    DOWN: int
    IRQ_RESET: int
    IRQ_INDEX: int
    IRQ_MATCH: int
    IRQ_ROLL_OVER: int
    IRQ_ROLL_UNDER: int

    def __init__(self, id: int = ..., *args: object, **kwargs: object) -> None: ...
    def init(
        self,
        src: Optional[Pin] = ...,
        *,
        edge: int = ...,
        direction: int = ...,
        filter_ns: int = ...,
        max: Optional[int] = ...,
        min: int = ...,
        index: Optional[Pin] = ...,
        reset: Optional[Pin] = ...,
        match: Optional[int] = ...,
        match_pin: Optional[Pin] = ...,
    ) -> None: ...
    def deinit(self) -> None: ...
    def value(self, value: Optional[int] = ...) -> int: ...
    def irq(
        self,
        handler: Optional[Callable[["Counter"], None]] = ...,
        trigger: int = ...,
        hard: bool = ...,
    ) -> _IRQ: ...

class Encoder:
    """Quadrature encoder (v1.26+, esp32 and mimxrt)."""
    IRQ_RESET: int
    IRQ_INDEX: int
    IRQ_MATCH: int
    IRQ_ROLL_OVER: int
    IRQ_ROLL_UNDER: int

    def __init__(self, id: int = ..., *args: object, **kwargs: object) -> None: ...
    def init(
        self,
        phase_a: Optional[Pin] = ...,
        phase_b: Optional[Pin] = ...,
        *,
        filter_ns: int = ...,
        phases: int = ...,
        max: Optional[int] = ...,
        min: int = ...,
        index: Optional[Pin] = ...,
        reset: Optional[Pin] = ...,
        match: Optional[int] = ...,
        match_pin: Optional[Pin] = ...,
    ) -> None: ...
    def deinit(self) -> None: ...
    def value(self, value: Optional[int] = ...) -> int: ...
    def irq(
        self,
        handler: Optional[Callable[["Encoder"], None]] = ...,
        trigger: int = ...,
        hard: bool = ...,
    ) -> _IRQ: ...

def mem_backup(region: int = ...) -> Union[memoryview, tuple[memoryview, ...]]:
    """Return persistent backup memory (v1.29); region -1 lists all regions."""
    ...


class DAC:
    """Digital-to-analog converter (esp32 pins 25/26, samd, renesas-ra)."""
    def __init__(self, id) -> None: ...
    def write(self, value: int) -> None: ...


class I2S:
    """I2S audio bus. Writes are recorded; reads return silence."""
    RX: int
    TX: int
    MONO: int
    STEREO: int
    def __init__(self, id: int, *, sck: Optional[Pin] = ..., ws: Optional[Pin] = ..., sd: Optional[Pin] = ..., mck: Optional[Pin] = ..., mode: int = ..., bits: int = ..., format: int = ..., rate: int = ..., ibuf: int = ...) -> None: ...
    def init(self, sck: Optional[Pin] = ..., ws: Optional[Pin] = ..., sd: Optional[Pin] = ..., mck: Optional[Pin] = ..., mode: int = ..., bits: int = ..., format: int = ..., rate: int = ..., ibuf: int = ...) -> None: ...
    def deinit(self) -> None: ...
    def readinto(self, buf) -> int: ...
    def write(self, buf) -> int: ...
    def irq(self, handler: Optional[Callable] = ...) -> None: ...
    @staticmethod
    def shift(*, buf, bits: int, shift: int) -> None: ...


class SDCard:
    """SD card block device backed by RAM (esp32, stm32, mimxrt)."""
    BLOCK_SIZE: int
    def __init__(self, slot: int = ..., width: int = ..., cd=..., wp=..., sck=..., miso=..., mosi=..., cs=..., freq: int = ...) -> None: ...
    def readblocks(self, block_num: int, buf, offset: int = ...) -> int: ...
    def writeblocks(self, block_num: int, buf, offset: int = ...) -> int: ...
    def ioctl(self, op: int, arg: int) -> Optional[int]: ...


class USBDevice:
    """Runtime-configurable USB device (singleton). Records configuration only."""
    BUILTIN_NONE: int
    BUILTIN_DEFAULT: int
    BUILTIN_CDC: int
    BUILTIN_MSC: int
    BUILTIN_CDC_MSC: int
    XFER_SUCCESS: int
    XFER_FAILED: int
    XFER_STALLED: int
    def config(self, desc_dev, desc_cfg, desc_strs=..., open_itf_cb=..., reset_cb=..., control_xfer_cb=..., xfer_cb=...) -> None: ...
    def active(self, value: Optional[bool] = ...) -> bool: ...
    def remote_wakeup(self) -> bool: ...
    def stall(self, ep: int, stall: Optional[bool] = ...) -> bool: ...
    def submit_xfer(self, ep: int, buffer) -> bool: ...


IDLE: int
SLEEP: int
DEEPSLEEP: int

def wake_pins() -> tuple:
    """Pins that woke the device from deep sleep (esp32); empty in the emulator."""
    ...
