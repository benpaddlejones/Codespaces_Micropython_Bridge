"""MicroPython ``bluetooth`` module emulator (BLE).

No radio exists in the emulator: advertising, GATT servers and the stored
characteristic values work locally, scans find nothing, and no central or
peripheral ever connects. Tests (or scripts) can inject controller events with
``BLE._inject(event, data)``.

See: https://docs.micropython.org/en/latest/library/bluetooth.html
"""
import state

# Characteristic flags for gatts_register_services().
FLAG_BROADCAST = 0x0001
FLAG_READ = 0x0002
FLAG_WRITE_NO_RESPONSE = 0x0004
FLAG_WRITE = 0x0008
FLAG_NOTIFY = 0x0010
FLAG_INDICATE = 0x0020
FLAG_AUTHENTICATED_SIGNED_WRITE = 0x0040

# IRQ event codes passed to the handler set with BLE.irq().
_IRQ_CENTRAL_CONNECT = 1
_IRQ_CENTRAL_DISCONNECT = 2
_IRQ_GATTS_WRITE = 3
_IRQ_SCAN_DONE = 6


class UUID:
    """A 16-bit, 32-bit or 128-bit Bluetooth UUID."""

    def __init__(self, value, /) -> None:
        """Create a UUID.

        Args:
            value: A 16/32-bit int, or a 128-bit UUID string such as
                ``"6E400001-B5A3-F393-E0A9-E50E24DCCA9E"`` (or 16 raw bytes).

        Raises:
            ValueError: If ``value`` is not a valid UUID.
        """
        if isinstance(value, int):
            if not 0 <= value < (1 << 32):
                raise ValueError("invalid UUID")
            self._bytes = value.to_bytes(2 if value < (1 << 16) else 4, "little")
        elif isinstance(value, (bytes, bytearray)):
            if len(value) not in (2, 4, 16):
                raise ValueError("invalid UUID")
            self._bytes = bytes(value)
        else:
            text = str(value).replace("-", "")
            if len(text) != 32:
                raise ValueError("invalid UUID")
            self._bytes = bytes.fromhex(text)[::-1]

    def __eq__(self, other) -> bool:
        """UUIDs are equal when their bytes are equal."""
        return isinstance(other, UUID) and self._bytes == other._bytes

    def __hash__(self) -> int:
        """Hash on the UUID bytes."""
        return hash(self._bytes)

    def __bytes__(self) -> bytes:
        """Return the little-endian UUID bytes."""
        return self._bytes

    def __repr__(self) -> str:
        """Return a readable form such as ``UUID(0x180F)``."""
        if len(self._bytes) <= 4:
            return "UUID(0x{:0{}X})".format(int.from_bytes(self._bytes, "little"), len(self._bytes) * 2)
        return "UUID('{}')".format(self._bytes[::-1].hex())


class BLE:
    """The Bluetooth Low Energy controller."""

    def __init__(self) -> None:
        """Create the BLE object (inactive until ``active(True)``)."""
        self._active = False
        self._handler = None
        self._config = {
            "gap_name": "MPY ESP32", "mac": (0, b"\x02\x00\x00\x00\x00\x02"),
            "addr_mode": 0, "rxbuf": 512, "mtu": 128, "bond": True,
            "mitm": False, "io": 0, "le_secure": False,
        }
        self._values = {}
        self._buffers = {}
        self._next_handle = 1
        self.advertising = None
        self.connections = set()

    def _need_active(self) -> None:
        """Raise like the real stack when the controller is off."""
        if not self._active:
            raise OSError(19, "ENODEV")

    def _inject(self, event: int, data=None) -> None:
        """Deliver controller event ``event`` to the IRQ handler (tests/scripts)."""
        if self._handler is not None:
            self._handler(event, data)

    def active(self, active=None, /) -> bool:
        """Turn the controller on/off, or query its state."""
        if active is not None:
            self._active = bool(active)
            state.emit_event("ble_active", {"active": self._active})
        return self._active

    def config(self, *args, **kwargs):
        """Get ``config('mac')`` or set ``gap_name=``, ``mtu=``, ``bond=`` ..."""
        if args and not kwargs:
            if args[0] not in self._config:
                raise ValueError("unknown config param")
            return self._config[args[0]]
        for key, value in kwargs.items():
            if key not in self._config:
                raise ValueError("unknown config param")
            self._config[key] = value
        return None

    def irq(self, handler, /) -> None:
        """Set the event handler ``handler(event, data)`` (None clears it)."""
        self._handler = handler

    def gap_advertise(self, interval_us, adv_data=None, *, resp_data=None,
                      connectable: bool = True) -> None:
        """Start advertising every ``interval_us`` microseconds (None stops)."""
        self._need_active()
        if interval_us is None:
            self.advertising = None
        else:
            self.advertising = (interval_us, adv_data, resp_data, connectable)
        state.emit_event("ble_advertise", {"interval_us": interval_us})

    def gap_scan(self, duration_ms, interval_us=1280000, window_us=11250,
                 active=False, /) -> None:
        """Scan for devices; the emulator hears none and reports ``_IRQ_SCAN_DONE``."""
        self._need_active()
        if duration_ms:
            self._inject(_IRQ_SCAN_DONE, None)

    def gap_connect(self, addr_type, addr, scan_duration_ms=2000,
                    min_conn_interval_us=None, max_conn_interval_us=None, /) -> None:
        """Connect to a peripheral (it never answers in the emulator)."""
        self._need_active()

    def gap_disconnect(self, conn_handle, /) -> bool:
        """Disconnect ``conn_handle``; True if it was connected."""
        was = conn_handle in self.connections
        self.connections.discard(conn_handle)
        return was

    def gap_pair(self, conn_handle, /) -> None:
        """Start pairing with the peer."""
        self._need_active()

    def gap_passkey(self, conn_handle, action, passkey, /) -> None:
        """Respond to a passkey request."""
        self._need_active()

    def gatts_register_services(self, services_definition, /) -> tuple:
        """Register GATT services; return the value handles of each service.

        Args:
            services_definition: ``((service_uuid, (characteristics...)), ...)``
                with ``characteristic = (uuid, flags[, descriptors])``.

        Returns:
            tuple: One tuple of handles per service: its characteristics'
            value handles, then the handles of their descriptors.
        """
        self._need_active()
        result = []
        for _service_uuid, characteristics in services_definition:
            handles = []
            for characteristic in characteristics:
                handles.append(self._allocate())
                for _descriptor in (characteristic[2] if len(characteristic) > 2 else ()):
                    handles.append(self._allocate())
            result.append(tuple(handles))
        return tuple(result)

    def _allocate(self) -> int:
        """Return a fresh attribute value handle."""
        handle = self._next_handle
        self._next_handle += 1
        self._values[handle] = b""
        return handle

    def gatts_read(self, value_handle, /) -> bytes:
        """Read the local value of ``value_handle``."""
        return self._values[value_handle]

    def gatts_write(self, value_handle, data, send_update: bool = False, /) -> None:
        """Write the local value of ``value_handle`` (optionally notifying)."""
        self._values[value_handle] = bytes(data)

    def gatts_notify(self, conn_handle, value_handle, data=None, /) -> None:
        """Send a notification for ``value_handle`` to ``conn_handle``."""
        if data is not None:
            self._values[value_handle] = bytes(data)

    def gatts_indicate(self, conn_handle, value_handle, data=None, /) -> None:
        """Send an indication for ``value_handle`` to ``conn_handle``."""
        if data is not None:
            self._values[value_handle] = bytes(data)

    def gatts_set_buffer(self, value_handle, len, append: bool = False, /) -> None:
        """Set the write buffer size of ``value_handle``."""
        self._buffers[value_handle] = (len, append)

    def gattc_discover_services(self, conn_handle, uuid=None, /) -> None:
        """Discover services on the peer (no peer exists in the emulator)."""

    def gattc_discover_characteristics(self, conn_handle, start_handle, end_handle,
                                       uuid=None, /) -> None:
        """Discover characteristics on the peer."""

    def gattc_discover_descriptors(self, conn_handle, start_handle, end_handle, /) -> None:
        """Discover descriptors on the peer."""

    def gattc_read(self, conn_handle, value_handle, /) -> None:
        """Read a remote characteristic."""

    def gattc_write(self, conn_handle, value_handle, data, mode=0, /) -> None:
        """Write a remote characteristic."""

    def gattc_exchange_mtu(self, conn_handle, /) -> None:
        """Request an MTU exchange with the peer."""

    def l2cap_listen(self, psm, mtu, /) -> None:
        """Accept L2CAP channels on ``psm``."""
        self._need_active()

    def l2cap_connect(self, conn_handle, psm, mtu, /) -> None:
        """Open an L2CAP channel to the peer."""
        self._need_active()

    def l2cap_disconnect(self, conn_handle, cid, /) -> None:
        """Close an L2CAP channel."""

    def l2cap_send(self, conn_handle, cid, buf, /) -> bool:
        """Send on an L2CAP channel; True if accepted (no channels exist, so False)."""
        return False

    def l2cap_recvinto(self, conn_handle, cid, buf, /) -> int:
        """Receive from an L2CAP channel into ``buf``; returns the byte count (0)."""
        return 0
