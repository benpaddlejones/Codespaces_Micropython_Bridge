"""MicroPython ``espnow`` module emulator (ESP32/ESP8266 ESP-NOW).

There is no radio in the emulator. Peers can be registered and messages are
"sent" (counted in ``stats()``), but nothing is received unless the script or
a test injects a packet with ``ESPNow._receive(mac, msg)``. Setting
``ESPNow.loopback = True`` makes every sent message arrive on this device too.

See: https://docs.micropython.org/en/latest/library/espnow.html
"""
import time

ADDR_LEN = 6
KEY_LEN = 16
MAX_DATA_LEN = 250
MAX_TOTAL_PEER_NUM = 20
MAX_ENCRYPT_PEER_NUM = 6

# Data-rate constants for ESPNow.config(rate=...). No numeric values are
# documented, so they simply need to be distinct.
RATE_1M = 1
RATE_2M = 2
RATE_5M = 3
RATE_6M = 4
RATE_11M = 5
RATE_12M = 6
RATE_24M = 7
RATE_54M = 8
RATE_LORA_250K = 9
RATE_LORA_500K = 10


def _check_mac(mac) -> bytes:
    """Return ``mac`` as bytes or raise ValueError if it is not 6 bytes."""
    mac = bytes(mac)
    if len(mac) != ADDR_LEN:
        raise ValueError("invalid mac address")
    return mac


class ESPNow:
    """The ESP-NOW interface (a singleton)."""

    loopback = False
    peers_table = {}
    _shared: dict = {}
    _by_class: dict = {}

    def __new__(cls):
        """Return the ESPNow object for ``cls`` (there is one per class).

        ``ESPNow()`` and its subclass ``aioespnow.AIOESPNow()`` are distinct
        objects but share all state, as the underlying driver is a singleton.
        """
        inst = cls._by_class.get(cls)
        if inst is None:
            inst = super().__new__(cls)
            inst.__dict__ = ESPNow._shared
            if not ESPNow._shared:
                inst._active = False
                inst._peers = {}
                inst._queue = []
                inst._config = {"rxbuf": 528, "timeout_ms": 300000, "rate": RATE_1M}
                inst._stats = [0, 0, 0, 0, 0]
                inst._pmk = None
                inst._irq = None
                inst.own_mac = b"\x02\x00\x00\x00\x00\x01"
            cls._by_class[cls] = inst
        return inst

    def active(self, flag=None) -> bool:
        """Initialise (``True``) or de-initialise (``False``) ESP-NOW; query with no argument."""
        if flag is not None:
            self._active = bool(flag)
        return self._active

    def config(self, *args, **kwargs):
        """Get ``config('rxbuf')`` or set ``rxbuf=``, ``timeout_ms=``, ``rate=``."""
        if args and not kwargs:
            if args[0] not in self._config:
                raise ValueError("unknown config key: {}".format(args[0]))
            return self._config[args[0]]
        for key, value in kwargs.items():
            if key not in self._config:
                raise ValueError("unknown config key: {}".format(key))
            self._config[key] = value
        return None

    def set_pmk(self, pmk) -> None:
        """Set the 16-byte primary master key used to encrypt the LMKs."""
        pmk = bytes(pmk)
        if len(pmk) != KEY_LEN:
            raise ValueError("pmk must be 16 bytes")
        self._pmk = pmk

    def add_peer(self, mac, lmk=None, channel=None, ifidx=None, encrypt=None) -> None:
        """Register peer ``mac`` (raises OSError if it already exists)."""
        mac = _check_mac(mac)
        if mac in self._peers:
            raise OSError(0x300B, "ESP_ERR_ESPNOW_EXIST")
        if len(self._peers) >= MAX_TOTAL_PEER_NUM:
            raise OSError(0x300A, "ESP_ERR_ESPNOW_FULL")
        self._peers[mac] = (mac, lmk, channel or 0, ifidx or 0, bool(encrypt))
        type(self).peers_table[mac] = [0, 0]

    def del_peer(self, mac) -> None:
        """Deregister peer ``mac``."""
        mac = _check_mac(mac)
        if mac not in self._peers:
            raise OSError(0x300C, "ESP_ERR_ESPNOW_NOT_FOUND")
        del self._peers[mac]
        type(self).peers_table.pop(mac, None)

    def mod_peer(self, mac, *args, **kwargs) -> None:
        """Change the parameters of registered peer ``mac``."""
        mac = _check_mac(mac)
        if mac not in self._peers:
            raise OSError(0x300C, "ESP_ERR_ESPNOW_NOT_FOUND")
        names = ("lmk", "channel", "ifidx", "encrypt")
        current = dict(zip(names, self._peers[mac][1:]))
        current.update(zip(names, args))
        current.update(kwargs)
        self._peers[mac] = (mac,) + tuple(current[n] for n in names)

    def get_peer(self, mac) -> tuple:
        """Return ``(mac, lmk, channel, ifidx, encrypt)`` for a registered peer."""
        mac = _check_mac(mac)
        if mac not in self._peers:
            raise OSError(0x300C, "ESP_ERR_ESPNOW_NOT_FOUND")
        return self._peers[mac]

    def get_peers(self) -> tuple:
        """Return the peer info of every registered peer."""
        return tuple(self._peers.values())

    def peer_count(self) -> tuple:
        """Return ``(total_peers, encrypted_peers)``."""
        return (len(self._peers), sum(1 for p in self._peers.values() if p[4]))

    def send(self, mac, msg=None, sync: bool = True) -> bool:
        """Send ``msg`` to ``mac`` (or to all peers with ``send(msg)``).

        Returns:
            bool: True when the packet was accepted for sending.
        """
        if msg is None:
            mac, msg = None, mac
        msg = bytes(msg)
        if len(msg) > MAX_DATA_LEN:
            raise ValueError("ESP_ERR_ESPNOW_ARG")
        if mac is not None:
            mac = _check_mac(mac)
            if mac not in self._peers and mac != b"\xff" * ADDR_LEN:
                raise OSError(0x300C, "ESP_ERR_ESPNOW_NOT_FOUND")
        elif not self._peers:
            raise OSError(0x300C, "ESP_ERR_ESPNOW_NOT_FOUND")
        self._stats[0] += 1
        self._stats[1] += 1
        if self.loopback:
            self._receive(self.own_mac, msg)
        return True

    def _receive(self, mac, msg) -> None:
        """Inject a received packet (used by tests and ``loopback``)."""
        self._queue.append((bytes(mac), bytes(msg)))
        self._stats[3] += 1
        if self._irq is not None:
            self._irq(self)

    def any(self) -> bool:
        """Return True if a message is waiting to be read."""
        return bool(self._queue)

    def _wait(self, timeout_ms) -> bool:
        """Wait up to ``timeout_ms`` for a message; True if one is available."""
        if timeout_ms is None:
            timeout_ms = self._config["timeout_ms"]
        deadline = time.monotonic() + (timeout_ms / 1000.0 if timeout_ms >= 0 else 0.0)
        while not self._queue:
            if timeout_ms == 0 or time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True

    def recv(self, timeout_ms=None):
        """Return ``[mac, msg]`` for the next message, or ``[None, None]`` on timeout."""
        if not self._wait(timeout_ms):
            return [None, None]
        mac, msg = self._queue.pop(0)
        return [mac, msg]

    def irecv(self, timeout_ms=None):
        """Like :meth:`recv` but returns mutable bytearrays."""
        mac, msg = self.recv(timeout_ms)
        if mac is None:
            return [None, None]
        return [bytearray(mac), bytearray(msg)]

    def recvinto(self, data, timeout_ms=None) -> int:
        """Receive into ``data = [peer, msg]``; return the message length (0 on timeout)."""
        if not self._wait(timeout_ms):
            return 0
        mac, msg = self._queue.pop(0)
        data[0][:len(mac)] = mac
        data[1][:len(msg)] = msg
        return len(msg)

    def irq(self, callback) -> None:
        """Call ``callback(espnow)`` whenever a message arrives."""
        self._irq = callback

    def stats(self) -> tuple:
        """Return ``(tx_pkts, tx_responses, tx_failures, rx_packets, rx_dropped_packets)``."""
        return tuple(self._stats)

    def __iter__(self):
        """Iterate over received ``(mac, msg)`` pairs."""
        return self

    def __next__(self):
        """Return the next received message."""
        return self.irecv()
