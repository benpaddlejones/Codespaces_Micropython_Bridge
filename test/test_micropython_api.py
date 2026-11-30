"""Behaviour tests for the MicroPython 1.24-1.29 APIs added to the emulator.

``test_api_completeness.py`` proves that every documented name exists; this
file proves the implementations actually do what the documentation says
(encodings, return values, error cases, round trips).

Run through the emulator runner so the MicroPython modules are active:

    python3 .extension/emulator/mock/runner.py test/test_micropython_api.py
"""

import sys


def raises(exc_type, func, *args, **kwargs):
    """Assert that ``func(*args, **kwargs)`` raises ``exc_type``.

    Args:
        exc_type (type): Expected exception class.
        func (callable): Callable to invoke.
        *args: Positional arguments for ``func``.
        **kwargs: Keyword arguments for ``func``.

    Returns:
        BaseException: The exception that was raised.
    """
    try:
        func(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError("{} not raised by {}".format(exc_type.__name__, func))


# --------------------------------------------------------------------------- machine
def test_pin_additions():
    """Pin gains OPEN_DRAIN/ALT/ANALOG/DRIVE_* constants and a richer irq()."""
    from machine import Pin, IDLE, SLEEP, DEEPSLEEP
    modes = {Pin.IN, Pin.OUT, Pin.OPEN_DRAIN, Pin.ALT, Pin.ALT_OPEN_DRAIN, Pin.ANALOG}
    assert len(modes) == 6, "mode constants must be distinct"
    assert (Pin.DRIVE_0, Pin.DRIVE_1, Pin.DRIVE_2) == (0, 1, 2)
    assert len({IDLE, SLEEP, DEEPSLEEP}) == 3
    pin = Pin(4, Pin.IN)
    irq = pin.irq(lambda p: None, Pin.IRQ_RISING, priority=2, wake=DEEPSLEEP, hard=True)
    assert irq.flags() == 0, "irq() returns a callback object with flags()"


def test_i2c_spi_init_and_readfrom_into():
    """I2C.init/readfrom_into and SPI.init(sck/mosi/miso) follow the docs."""
    import machine
    from machine import I2C, SPI, Pin
    i2c = I2C(0)
    i2c.init(Pin(5), Pin(4), freq=100000)
    assert i2c._freq == 100000 and i2c._scl._id in (5, "5")
    i2c.writeto(0x27, b"\x01")
    buf = bytearray(3)
    assert i2c.readfrom_into(0x27, buf) is None
    assert len(buf) == 3
    spi = SPI(0)
    spi.init(1000000, sck=Pin(2), mosi=Pin(3), miso=Pin(4))
    assert spi._sck is not None and spi._miso is not None
    assert machine.wake_pins() == ()
    assert machine.UART.RTS != machine.UART.CTS


def test_dac_i2s_sdcard_usbdevice():
    """DAC, I2S, SDCard and USBDevice behave as documented."""
    import machine
    dac = machine.DAC(machine.Pin(25))
    dac.write(255)
    raises(ValueError, dac.write, 256)

    i2s = machine.I2S(0, sck=machine.Pin(10), ws=machine.Pin(11), sd=machine.Pin(12),
                      mode=machine.I2S.TX, bits=16, format=machine.I2S.STEREO,
                      rate=22050, ibuf=2048)
    assert i2s.write(bytearray(64)) == 64
    capture = bytearray(b"\xff" * 8)
    assert i2s.readinto(capture) == 8 and capture == bytearray(8)
    samples = bytearray((1000).to_bytes(2, "little", signed=True) * 2)
    machine.I2S.shift(buf=samples, bits=16, shift=1)
    assert int.from_bytes(samples[:2], "little", signed=True) == 2000
    machine.I2S.shift(buf=samples, bits=16, shift=-2)
    assert int.from_bytes(samples[:2], "little", signed=True) == 500
    raises(ValueError, machine.I2S.shift, buf=samples, bits=24, shift=1)
    i2s.deinit()

    sd = machine.SDCard(slot=2)
    block = bytes(range(256)) * 2
    assert sd.writeblocks(3, block) == 0
    out = bytearray(512)
    assert sd.readblocks(3, out) == 0 and bytes(out) == block
    assert sd.ioctl(5, 0) == 512 and sd.ioctl(4, 0) == 2048

    usb = machine.USBDevice()
    assert usb is machine.USBDevice(), "USBDevice is a singleton"
    assert usb.active() is False
    usb.active(True)
    assert usb.active() is True
    assert usb.stall(1) is False
    usb.stall(1, True)
    assert usb.stall(1) is True


# --------------------------------------------------------------------------- network
def test_network_class_hierarchy_and_wlan():
    """AbstractNIC is the base of WLAN/LAN/WIZNET5K/PPP; WLAN.connect uses key=/bssid=."""
    import network
    for cls in (network.WLAN, network.LAN, network.WIZNET5K, network.PPP):
        assert issubclass(cls, network.AbstractNIC), cls
    wlan = network.WLAN(network.WLAN.IF_STA)
    wlan.active(True)
    wlan.connect("home", key="secret", bssid=b"\x00" * 6)
    assert wlan.isconnected() and wlan.config("ssid") == "home"
    wlan.config(pm=network.WLAN.PM_NONE, key="newkey")
    assert wlan.config("pm") == network.WLAN.PM_NONE and wlan.config("key") == "newkey"
    assert len({network.WLAN.PM_NONE, network.WLAN.PM_PERFORMANCE, network.WLAN.PM_POWERSAVE}) == 3
    assert network.WLAN.BANDWIDTH_20 != network.WLAN.BANDWIDTH_40
    wlan.ipconfig(addr4=("10.0.0.2", "255.255.255.0"))
    assert wlan.ifconfig()[0] == "10.0.0.2", "ifconfig/ipconfig share state"

    assert wlan.csi_available() == 0 and wlan.csi_read() is None
    wlan.csi_enable(buffer_size=8)
    assert wlan.csi_dropped() == 0
    wlan.csi_disable()
    network.WLAN(network.STA_IF).active(False)
    raises(OSError, network.WLAN(network.STA_IF).csi_enable)


def test_network_lan_wiznet_ppp():
    """LAN.config/status, WIZNET5K.regs and PPP.ipconfig work on the shared base."""
    import machine
    import network
    lan = network.LAN(0, phy_type=1, phy_addr=1)
    assert len(lan.config("mac")) == 6
    lan.config(trace=2, low_power=True)
    assert lan.config("trace") == 2 and lan.status() == network.STAT_IDLE
    lan.active(True)
    lan.connect()
    assert lan.status() == network.STAT_GOT_IP
    raises(ValueError, lan.config, "nope")

    nic = network.WIZNET5K(machine.SPI(0), machine.Pin(1), machine.Pin(2))
    assert nic.regs() is None

    ppp = network.PPP(machine.UART(1))
    ppp.ipconfig(addr4=("10.1.1.1", "255.0.0.0"))
    assert ppp.ipconfig("addr4")[0] == "10.1.1.1"


# --------------------------------------------------------------------------- small modules
def test_binascii_zlib_platform_micropython():
    """crc32, zlib.compress/decompress wbits, platform.processor, heap lock depth."""
    import binascii
    import micropython
    import platform
    import zlib
    assert binascii.crc32(b"hello") == 0x3610A686
    assert binascii.crc32(b"world", binascii.crc32(b"hello ")) == binascii.crc32(b"hello world")
    data = b"micropython " * 20
    for wbits in (15, -15, 31):
        assert zlib.decompress(zlib.compress(data, wbits), wbits) == data, wbits
    assert zlib.decompress(zlib.compress(data, 15), 0) == data
    assert platform.processor() == ""
    assert micropython.heap_locked() == 0
    assert micropython.heap_lock() == 1 and micropython.heap_lock() == 2
    assert micropython.heap_locked() == 2
    assert micropython.heap_unlock() == 1 and micropython.heap_unlock() == 0


def test_sys_extras():
    """sys.atexit returns the previous function; ps1/ps2/tracebacklimit exist."""
    assert sys.ps1 == ">>> " and sys.ps2 == "... " and sys.tracebacklimit == 1000
    previous = sys.atexit(None)
    first = lambda: None  # noqa: E731
    assert sys.atexit(first) is None
    assert sys.atexit(None) is first
    sys.atexit(previous)


def test_socket_stream_methods():
    """socket objects support read/readinto/readline/write like MicroPython streams."""
    import socket
    left, right = socket.socketpair()
    try:
        assert left.write(b"line one\nline two\n") == 18
        assert right.readline() == b"line one\n"
        buf = bytearray(4)
        assert right.readinto(buf) == 4 and buf == b"line"
        left.write(b"XY")
        assert right.read(6) == b" two\nX"
        left.close()
        assert right.read() == b"Y", "read() with no size reads to EOF"
    finally:
        right.close()
    assert isinstance(socket.IPPROTO_SEC, int)


def test_io_iobase_subclass():
    """A subclass implementing only readinto/write works with the stream layer."""
    import io

    class Counter(io.IOBase):
        """A readable stream of repeating bytes."""

        def readinto(self, buf):
            """Fill ``buf`` with 7s."""
            buf[:] = b"\x07" * len(buf)
            return len(buf)

    stream = Counter()
    assert stream.read(3) == b"\x07\x07\x07"
    assert stream.ioctl(1, 0) == 0
    raises(OSError, stream.ioctl, 99, 0)
    raises(OSError, io.IOBase().write, b"x")


def test_asyncio_loop_stream_wait_for_ms():
    """asyncio.Loop wraps the event loop; Stream replaces StreamReader/Writer."""
    import asyncio
    assert asyncio.StreamReader is asyncio.StreamWriter is asyncio.Stream
    loop = asyncio.get_event_loop()
    assert isinstance(loop, asyncio.Loop) and loop is asyncio.get_event_loop()

    async def quick():
        """Finish immediately."""
        return "done"

    async def slow():
        """Sleep far longer than the test timeout."""
        await asyncio.sleep(5)

    async def main():
        """Exercise wait_for_ms and a localhost Stream round trip."""
        assert await asyncio.wait_for_ms(quick(), 500) == "done"
        try:
            await asyncio.wait_for_ms(slow(), 20)
        except asyncio.TimeoutError:
            pass
        else:
            raise AssertionError("expected TimeoutError")

        async def serve(reader, writer):
            """Echo one line back, upper-cased."""
            line = await reader.readline()
            writer.write(line.upper())
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        assert reader is writer, "one Stream is both reader and writer"
        writer.write(b"ping\n")
        await writer.drain()
        assert await reader.readline() == b"PING\n"
        assert writer.get_extra_info("peername")[1] == port
        writer.close()
        await writer.wait_closed()
        server.close()

    loop.run_until_complete(main())


def test_ssl_psk_surface():
    """SSLContext gains psk_identity/psk_key/server_psk_keys and wrap_socket(client_id)."""
    import inspect
    import ssl
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert ctx.psk_identity is None and ctx.server_psk_keys is None
    ctx.psk_identity, ctx.psk_key = b"id", b"key"
    ctx.server_psk_keys = {b"id": b"key"}
    assert ctx.server_psk_keys.get(b"id") == b"key"
    assert "client_id" in inspect.signature(ssl.SSLContext.wrap_socket).parameters


def test_vfs_and_os_filesystem_classes():
    """vfs/os expose the filesystem classes and mount helpers; ROMFS is validated."""
    import os
    import vfs
    for name in ("VfsFat", "VfsLfs1", "VfsLfs2", "VfsPosix"):
        assert getattr(os, name) is getattr(vfs, name), name
    fs = vfs.VfsLfs1(object(), readsize=64)
    assert fs.readsize == 64 and vfs.VfsPosix("/tmp").root == "/tmp"
    os.mount(fs, "/__lfs1")
    try:
        assert (fs, "/__lfs1") in vfs.mount()
    finally:
        os.umount("/__lfs1")
    assert os.dupterm_notify(None) is None

    raises(OSError, vfs.VfsRom, b"not romfs")
    rom = vfs.VfsRom(b"\xd2\xcd\x31" + bytes(16))
    assert raises(OSError, rom.open, "/x", "w").errno == 30
    assert raises(OSError, rom.open, "/x", "r").errno == 2
    assert vfs.rom_ioctl(1) == 0
    raises(OSError, vfs.rom_ioctl, 2, 0)


# --------------------------------------------------------------------------- rp2
def test_pio_assembler_encodings():
    """The PIO assembler matches the documented example and datasheet encodings."""
    import rp2
    from rp2 import PIO
    assert rp2.asm_pio_encode("set(0, 1)", 0) == 57345, "documented example"
    assert rp2.asm_pio_encode("nop()", 0) == 0xA042
    assert rp2.asm_pio_encode("set(pins, 1).side(1)", 1) == 0xF001
    assert rp2.asm_pio_encode("set(x, 5)[3]", 0) == 0xE325  # 0xE000 | x(1)<<5 | 5 | 3<<8

    @rp2.asm_pio(set_init=PIO.OUT_LOW)
    def blink():
        """Blink with maximum delays."""
        wrap_target()
        set(pins, 1)[31]
        nop()[31]
        set(pins, 0)[31]
        nop()[31]
        wrap()

    assert list(blink) == [0xFF01, 0xBF42, 0xFF00, 0xBF42]
    assert len(blink) == 4 and blink.wrap_target == 0 and blink.wrap == 3

    @rp2.asm_pio(sideset_init=PIO.OUT_LOW)
    def everything():
        """Use every instruction type with labels."""
        label("top")
        pull()
        out(x, 8).side(1)
        mov(y, invert(x))
        wait(1, pin, 0)
        wait(0, irq, 2)
        in_(pins, 4)
        push(iffull, noblock)
        irq(block, rel(1))
        jmp(x_dec, "top")
        jmp("top")
        jmp(not_osre, "top")

    assert list(everything) == [0x80A0, 0x7028, 0xA049, 0x20A0, 0x2042, 0x4004,
                                0x8040, 0xC031, 0x0040, 0x0000, 0x00E0]


def test_pio_assembler_errors():
    """Bad programs raise PIOASMError."""
    import rp2
    raises(rp2.PIOASMError, rp2.asm_pio_encode, "set(pins, 99)", 0)
    raises(rp2.PIOASMError, rp2.asm_pio_encode, "set(pc, 1)", 0)
    raises(rp2.PIOASMError, rp2.asm_pio_encode, "set(pins, 1).side(1)", 0)
    raises(rp2.PIOASMError, rp2.asm_pio_encode, "set(pins, 1)[32]", 0)

    def unknown_label():
        """Jump to a label that does not exist."""
        jmp("nowhere")

    raises(rp2.PIOASMError, rp2.asm_pio(), unknown_label)


def test_pio_program_memory_and_state_machine():
    """PIO.add_program reuses/limits memory; StateMachine.init loads a program."""
    import rp2
    from rp2 import PIO, StateMachine

    @rp2.asm_pio()
    def tiny():
        """Two instructions."""
        nop()
        nop()

    pio = PIO(1)
    pio.remove_program()
    assert pio.add_program(tiny) == 0 and pio.add_program(tiny) == 0, "reused offset"
    pio.remove_program()
    raises(ValueError, pio.gpio_base, 5)
    pio.gpio_base(16)
    assert pio.gpio_base() == 16
    pio.add_program(tiny)
    raises(ValueError, pio.gpio_base, 0)  # must be set before programs are added
    pio.remove_program()
    pio.gpio_base(0)

    class Big:
        """A fake 40-word program."""

        def __len__(self):
            """Return 40 instructions."""
            return 40

    raises(OSError, pio.add_program, Big())
    assert PIO.JOIN_NONE != PIO.JOIN_TX != PIO.JOIN_RX

    sm = StateMachine(4, tiny, freq=1000000, set_base=None)
    assert sm.prog is tiny and sm.freq == 1000000 and sm.offset == 0
    sm.put(1)
    sm.put(2)
    assert sm.sent == [1, 2] and sm.tx_fifo() == 0
    assert sm.get() == 0, "empty RX FIFO returns 0 instead of blocking"
    assert sm.exec("set(x, 3)") is None
    raises(ValueError, StateMachine, 8)
    pio.remove_program()


def test_dma_transfer_and_ctrl():
    """DMA copies buffer to buffer, packs/unpacks ctrl, chains IRQs, and frees channels."""
    import rp2
    dma = rp2.DMA()
    src = bytearray(range(16))
    dst = bytearray(16)
    ctrl = dma.pack_ctrl(size=0, inc_read=True, inc_write=True)
    fields = dma.unpack_ctrl(ctrl)
    assert fields["size"] == 0 and fields["enable"] and fields["treq_sel"] == 0x3F
    assert dma.unpack_ctrl(dma.pack_ctrl(default=ctrl, bswap=True))["bswap"] is True
    raises(ValueError, dma.pack_ctrl, bogus=1)

    done = []
    dma.irq(lambda d: done.append(d.channel))
    dma.config(read=src, write=dst, count=16, ctrl=ctrl, trigger=True)
    assert dst == src and done == [dma.channel]
    assert dma.active() == 0 and dma.count == 0

    wide = rp2.DMA()
    words = bytearray(b"\x01\x02\x03\x04")
    out = bytearray(4)
    wide.config(read=words, write=out, count=1,
                ctrl=wide.pack_ctrl(size=2, bswap=True), trigger=True)
    assert out == bytearray(b"\x04\x03\x02\x01"), "bswap reverses a word"

    held = [rp2.DMA() for _ in range(12 - len(rp2.DMA._claimed))]
    raises(ValueError, rp2.DMA)
    for channel in held + [wide]:
        channel.close()
    dma.close()
    raises(ValueError, dma.active)
    assert rp2.DMA._claimed == set()


# --------------------------------------------------------------------------- new modules
def test_cryptolib_known_answers():
    """AES matches the FIPS-197 and SP 800-38A known-answer vectors."""
    import cryptolib
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    for key, expected in (
        ("000102030405060708090a0b0c0d0e0f", "69c4e0d86a7b0430d8cdb78070b4c55a"),
        ("000102030405060708090a0b0c0d0e0f1011121314151617", "dda97ca4864cdfe06eaf70a0ec0d7191"),
        ("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
         "8ea2b7ca516745bfeafc49904b496089"),
    ):
        cipher = cryptolib.aes(bytes.fromhex(key), 1).encrypt(plain)
        assert cipher.hex() == expected
        assert cryptolib.aes(bytes.fromhex(key), 1).decrypt(cipher) == plain

    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    text = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")
    cbc = cryptolib.aes(key, 2, bytes.fromhex("000102030405060708090a0b0c0d0e0f")).encrypt(text)
    assert cbc.hex() == "7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2"
    counter = bytes.fromhex("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff")
    ctr = cryptolib.aes(key, 6, counter).encrypt(text)
    assert ctr.hex() == "874d6191b620e3261bef6864990db6ce9806f66b7970fdff8617187bb9fffdff"
    assert cryptolib.aes(key, 6, counter).decrypt(ctr) == text
    buf = bytearray(text)
    cryptolib.aes(key, 1).encrypt(buf, buf)
    assert bytes(buf) != text, "in-place encryption"
    cipher_obj = cryptolib.aes(key, 1)
    cipher_obj.encrypt(text)
    raises(ValueError, cipher_obj.decrypt, text)
    raises(ValueError, cryptolib.aes, b"short", 1)
    raises(ValueError, cryptolib.aes, key, 2)


def test_btree_database():
    """btree stores sorted keys, supports ranges/flags, and persists to a stream."""
    import btree
    import io
    stream = io.BytesIO()
    db = btree.open(stream)
    for key in (b"b", b"a", b"d", b"c"):
        db[key] = key.upper()
    del db[b"d"]
    assert list(db) == [b"a", b"b", b"c"] and b"a" in db and b"d" not in db
    assert list(db.keys(b"a", b"c")) == [b"a", b"b"]
    assert list(db.keys(b"a", b"c", btree.INCL)) == [b"a", b"b", b"c"]
    assert list(db.keys(None, None, btree.DESC)) == [b"c", b"b", b"a"]
    assert list(db.items(b"b")) == [(b"b", b"B"), (b"c", b"C")]
    assert db.get(b"zz", b"none") == b"none"
    raises(KeyError, lambda: db[b"zz"])
    db.close()
    raises(ValueError, db.flush)
    assert dict(btree.open(stream).items()) == {b"a": b"A", b"b": b"B", b"c": b"C"}


def test_espnow_and_aioespnow():
    """ESPNow tracks peers/stats, receives injected packets; AIOESPNow shares state."""
    import asyncio
    import aioespnow
    import espnow
    esp = espnow.ESPNow()
    assert esp is espnow.ESPNow()
    esp.active(True)
    peer = b"\xaa" * 6
    esp.add_peer(peer, channel=3)
    assert esp.get_peer(peer)[2] == 3 and esp.peer_count() == (1, 0)
    raises(OSError, esp.add_peer, peer)
    raises(ValueError, esp.add_peer, b"short")
    esp.mod_peer(peer, channel=5)
    assert esp.get_peer(peer)[2] == 5
    assert esp.send(peer, b"hello") is True
    raises(ValueError, esp.send, peer, b"x" * (espnow.MAX_DATA_LEN + 1))
    assert esp.recv(0) == [None, None] and esp.any() is False
    esp._receive(peer, b"reply")
    assert esp.any() and esp.irecv(0)[1] == bytearray(b"reply")
    esp._receive(peer, b"into")
    holder = [bytearray(6), bytearray(32)]
    assert esp.recvinto(holder, 0) == 4 and bytes(holder[1][:4]) == b"into"
    assert esp.stats()[0] == 1 and esp.stats()[3] == 2
    esp.del_peer(peer)
    raises(OSError, esp.del_peer, peer)

    aio = aioespnow.AIOESPNow()
    assert aio is not esp and aio._queue is esp._queue

    async def main():
        """Receive and asend through the async interface."""
        esp._receive(b"\x01" * 6, b"async")
        mac, msg = await aio.arecv()
        assert mac == b"\x01" * 6 and msg == b"async"
        esp.add_peer(peer)
        assert await aio.asend(peer, b"x") is True
        esp.del_peer(peer)

    asyncio.run(main())


def test_esp32_module():
    """esp32: NVS round trips, Partition block device, singletons, heap info."""
    import esp32
    nvs = esp32.NVS("test_ns")
    nvs.set_i32("count", -42)
    nvs.set_blob("blob", b"abc")
    nvs.commit()
    assert esp32.NVS("test_ns").get_i32("count") == -42
    out = bytearray(8)
    assert nvs.get_blob("blob", out) == 3 and bytes(out[:3]) == b"abc"
    raises(OSError, nvs.get_blob, "blob", bytearray(1))
    nvs.erase_key("count")
    raises(OSError, nvs.get_i32, "count")
    raises(OverflowError, nvs.set_i32, "big", 2 ** 31)

    part = esp32.Partition.find(esp32.Partition.TYPE_DATA, label="vfs")[0]
    assert part.info()[4] == "vfs"
    part.writeblocks(2, b"\x5a" * 4096)
    got = bytearray(4096)
    part.readblocks(2, got)
    assert bytes(got) == b"\x5a" * 4096
    assert part.ioctl(5, 0) == 4096 and part.ioctl(4, 0) == part.info()[3] // 4096
    assert esp32.Partition(esp32.Partition.RUNNING).info()[0] == esp32.Partition.TYPE_APP
    raises(OSError, esp32.Partition, "no-such-partition")

    assert esp32.PCNT(0) is esp32.PCNT(0) and esp32.PCNT(0) is not esp32.PCNT(1)
    counter = esp32.PCNT(2)
    counter.value(7)
    assert counter.value(0) == 7 and counter.value() == 0
    assert esp32.raw_temperature() == 128
    total, free, largest, low = esp32.idf_heap_info(esp32.HEAP_DATA)[0]
    assert total > free > 0 and largest <= free
    total_runtime, tasks = esp32.idf_task_info()
    assert tasks and total_runtime > 0

    rmt = esp32.RMT(0, pin=None, resolution_hz=1_000_000)
    assert rmt.source_freq() == 80_000_000 and rmt.clock_div() == 80
    rmt.write_pulses((100, 200, 300), 1)
    assert rmt.pulses == [([100, 200, 300], 1)] and rmt.wait_done() is True
    ldo = esp32.LDO(3, 1800)
    raises(OSError, ldo.adjust_voltage, 1900)
    esp32.wake_on_ext0(None, 0)
    esp32.wake_on_gpio((1, 2), esp32.WAKEUP_ANY_HIGH)


def test_bluetooth_ble():
    """bluetooth: UUIDs, GATT handles/values, advertising, scan-done event, config."""
    import bluetooth
    assert bluetooth.UUID(0x180F) == bluetooth.UUID(0x180F) != bluetooth.UUID(0x180A)
    long_uuid = bluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
    assert len(bytes(long_uuid)) == 16 and long_uuid == bluetooth.UUID(bytes(long_uuid))
    assert repr(bluetooth.UUID(0x180F)) == "UUID(0x180F)"
    raises(ValueError, bluetooth.UUID, "too-short")

    ble = bluetooth.BLE()
    raises(OSError, ble.gap_advertise, 100000, b"adv")
    assert ble.active(True) is True
    assert ble.config("gap_name") == "MPY ESP32"
    ble.config(gap_name="emulator", mtu=64)
    assert ble.config("gap_name") == "emulator" and ble.config("mtu") == 64
    raises(ValueError, ble.config, "nonsense")

    services = ((bluetooth.UUID(0x180F), (
        (bluetooth.UUID(0x2A19), bluetooth.FLAG_READ | bluetooth.FLAG_NOTIFY,
         ((bluetooth.UUID(0x2902), bluetooth.FLAG_READ),)),
        (bluetooth.UUID(0x2A1A), bluetooth.FLAG_WRITE),
    )),)
    ((level, cccd, control),) = ble.gatts_register_services(services)
    assert (level, cccd, control) == (1, 2, 3), "chars then descriptors, in order"
    ble.gatts_write(level, b"\x55")
    assert ble.gatts_read(level) == b"\x55" and ble.gatts_read(control) == b""
    ble.gatts_notify(0, level, b"\x56")
    assert ble.gatts_read(level) == b"\x56"

    events = []
    ble.irq(lambda event, data: events.append(event))
    ble.gap_scan(500)
    assert events == [6], "scan completes with _IRQ_SCAN_DONE and finds nothing"
    ble.gap_advertise(250000, b"\x02\x01\x06")
    assert ble.advertising[0] == 250000
    ble.gap_advertise(None)
    assert ble.advertising is None
    assert ble.gap_disconnect(7) is False
    assert ble.l2cap_send(1, 1, b"x") is False


# --------------------------------------------------------------------------- stdlib compatibility
def test_stdlib_still_imports_with_mocks_installed():
    """The mocks are supersets of CPython's modules, so stdlib users keep working."""
    import collections.abc
    import email.parser
    import gzip
    import json
    import re
    import tarfile
    import urllib.request
    assert gzip.decompress(gzip.compress(b"abc")) == b"abc"
    assert re.compile(r"a b", re.VERBOSE).match("ab")
    assert json.loads(json.dumps({"k": [1, 2]})) == {"k": [1, 2]}
    assert isinstance({}, collections.abc.Mapping)
    assert email.parser.Parser().parsestr("Subject: hi\n\nbody")["Subject"] == "hi"
    assert tarfile and urllib.request


def main():
    """Run every ``test_*`` function in this file and report the result.

    Returns:
        int: 0 if all tests passed, otherwise 1.
    """
    tests = [(name, func) for name, func in sorted(globals().items())
             if name.startswith("test_") and callable(func)]
    failures = []
    for name, func in tests:
        try:
            func()
            print("  PASSED: " + name)
        except Exception as exc:  # noqa: BLE001 - report every failure
            failures.append((name, exc))
            print("  FAILED: {}: {}: {}".format(name, type(exc).__name__, exc))
    print("\nPassed: {}  Failed: {}".format(len(tests) - len(failures), len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
