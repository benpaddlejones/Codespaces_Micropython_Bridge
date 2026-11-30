"""Mock network module for MicroPython emulation."""

from typing import Optional

import state

# Network modes
STA_IF = 0
AP_IF = 1

# Status codes
STAT_IDLE = 0
STAT_CONNECTING = 1
STAT_GOT_IP = 3
STAT_WRONG_PASSWORD = 4
STAT_NO_AP_FOUND = 5
# Added in v1.25 for esp32. The docs do not state numeric values.
STAT_CONNECT_FAIL = 6


class AbstractNIC:
    """Base class documented for all network interfaces (WLAN, LAN, PPP, ...).

    Provides the common IP configuration state and the generic
    ``ifconfig()``/``ipconfig()`` implementations. Subclasses set
    ``_EVENT_PREFIX`` so emulator events are named after the interface.
    """

    _EVENT_PREFIX = "nic"

    def __init__(self, id=None, *args, **kwargs) -> None:
        """Create an interface object.

        Args:
            id: Interface identifier when more than one of this type exists.
            *args: Interface-specific positional arguments (ignored here).
            **kwargs: Interface-specific keyword arguments (ignored here).
        """
        self.interface_id = id
        self._active = False
        self._connected = False
        self._ip = "192.168.1.100"
        self._subnet = "255.255.255.0"
        self._gateway = "192.168.1.1"
        self._dns = "8.8.8.8"

    def active(self, is_active: Optional[bool] = None):
        """Activate or deactivate the interface, or query its state."""
        if is_active is not None:
            self._active = bool(is_active)
            state.emit_event(self._EVENT_PREFIX + "_active",
                             {"interface": self.interface_id, "active": self._active})
        return self._active

    def connect(self, service_id=None, key=None, **kwargs) -> None:
        """Connect to a network service (``key`` is the password)."""
        self._connected = True
        state.emit_event(self._EVENT_PREFIX + "_connect", {"interface": self.interface_id})

    def disconnect(self) -> None:
        """Disconnect from the network."""
        self._connected = False
        state.emit_event(self._EVENT_PREFIX + "_disconnect", {"interface": self.interface_id})

    def isconnected(self) -> bool:
        """Return True if the interface is connected."""
        return self._connected

    def scan(self, **kwargs) -> list:
        """Scan for services (none are available by default)."""
        return []

    def status(self, param: Optional[str] = None):
        """Return the interface status (or the value of ``param``)."""
        return STAT_GOT_IP if self._connected else STAT_IDLE

    def config(self, *args, **kwargs):
        """Get (one positional name) or set (keywords) interface parameters."""
        raise ValueError("unknown config key")

    def ifconfig(self, config: Optional[tuple] = None):
        """Get or set (ip, subnet, gateway, dns)."""
        if config is not None:
            self._ip, self._subnet, self._gateway, self._dns = config
            state.emit_event(self._EVENT_PREFIX + "_ifconfig", {"interface": self.interface_id, "config": config})
        return (self._ip, self._subnet, self._gateway, self._dns)
    
    def ipconfig(self, *args, **kwargs):
        """Get or set IP-level parameters using the v1.22+ ``ipconfig`` API.

        Recognised keys: ``addr4``, ``gw4``, ``dns``, ``has_dhcp4``.

        Args:
            *args: A single key string for a get.
            **kwargs: One or more ``key=value`` pairs to set; ``addr4`` may
                be a ``"a.b.c.d/prefix"`` string or an ``(ip, mask)`` tuple.

        Returns:
            The requested value when called with one positional key, else
            ``None``.
        """
        def _get(key):
            """Resolve a single ipconfig key against current state."""
            if key == "addr4":
                return (self._ip, self._subnet)
            if key == "gw4":
                return self._gateway
            if key == "dns":
                return self._dns
            if key == "has_dhcp4":
                return False
            raise ValueError("unknown ipconfig key: {}".format(key))

        if args and not kwargs:
            if len(args) != 1:
                raise ValueError("ipconfig() takes exactly one positional key")
            return _get(args[0])
        for key, value in kwargs.items():
            if key == "addr4":
                if isinstance(value, tuple):
                    self._ip, self._subnet = value
                elif isinstance(value, str) and "/" in value:
                    ip, _prefix = value.split("/", 1)
                    self._ip = ip
                else:
                    self._ip = value
            elif key == "gw4":
                self._gateway = value
            elif key == "dns":
                self._dns = value
            elif key == "has_dhcp4":
                pass  # No DHCP loop in the mock.
            else:
                raise ValueError("unknown ipconfig key: {}".format(key))
        if kwargs:
            state.emit_event(
                self._EVENT_PREFIX + "_ipconfig",
                {"interface": self.interface_id, "keys": list(kwargs)},
            )
        return None
    


class WLAN(AbstractNIC):
    """Mock WLAN interface."""

    _EVENT_PREFIX = "wlan"

    # Preferred interface identifiers since v1.25 (same values as
    # network.STA_IF / network.AP_IF, which remain available).
    IF_STA = STA_IF
    IF_AP = AP_IF

    # Power-management modes for config(pm=...). The docs give no values.
    PM_NONE = 0
    PM_PERFORMANCE = 1
    PM_POWERSAVE = 2
    # esp32 only: 802.11 protocol bitmap and channel bandwidth.
    PROTOCOL_DEFAULT = 7
    PROTOCOL_LR = 8
    BANDWIDTH_20 = 1
    BANDWIDTH_40 = 2
    BANDWIDTH_80 = 3
    BANDWIDTH_160 = 4
    BANDWIDTH_80_80 = 5

    # config() keys named in the docs, mapped to the legacy mock keys.
    _CONFIG_ALIASES = {"ssid": "essid", "key": "password", "security": "authmode"}
    
    def __init__(self, interface_id: int):
        """Create a WLAN interface object.

        Args:
            interface_id: network.STA_IF (station) or network.AP_IF (access point).
        """
        super().__init__(interface_id)
        self._ssid = None
        self._bssid = None
        # Persistent config state. Keys mirror the documented config()
        # parameter names so callers can round-trip values.
        self._config = {
            "mac": b"\x02\x00\x00\x00\x00\x01",
            "essid": None,
            "channel": 1,
            "hidden": False,
            "authmode": 3,  # WPA2_PSK
            "password": "",
            "txpower": 17,
            "pm": 0,
            "hostname": "micropython",
            "reconnects": -1,
            "protocol": 7,
            "bandwidth": 1,
        }
        state.emit_event("wlan_init", {"interface": interface_id})
    
    def active(self, is_active: Optional[bool] = None):
        """Activate or deactivate the network interface."""
        if is_active is not None:
            self._active = is_active
            state.emit_event("wlan_active", {"interface": self.interface_id, "active": is_active})
        return self._active
    
    def connect(self, ssid: Optional[str] = None, key: Optional[str] = None, *,
                bssid: Optional[bytes] = None):
        """Connect to a wireless access point.

        Args:
            ssid: Network name (the previous one is reused when omitted).
            key: Password.
            bssid: Optional BSSID (MAC address) to connect to a specific AP.
        """
        if ssid is not None:
            self._ssid = ssid
        self._bssid = bssid
        self._connected = True
        state.emit_event("wlan_connect", {
            "interface": self.interface_id,
            "ssid": self._ssid,
            "ip": self._ip,
            "subnet": self._subnet,
            "gateway": self._gateway,
        })
    
    def disconnect(self):
        """Disconnect from the wireless access point."""
        self._connected = False
        self._ssid = None
        state.emit_event("wlan_disconnect", {"interface": self.interface_id})
    
    def isconnected(self) -> bool:
        """Check if connected to a wireless access point."""
        return self._connected
    
    def status(self, param: Optional[str] = None):
        """Get the status of the wireless interface."""
        if param == "rssi":
            return -50  # Mock signal strength
        return STAT_GOT_IP if self._connected else STAT_IDLE
    
    def config(self, *args, **kwargs):
        """Get or set general network interface parameters.

        Args:
            *args: Single key string for a get; multiple are not supported
                by MicroPython either.
            **kwargs: One or more ``key=value`` pairs to set.

        Returns:
            The requested value when called with a single positional key,
            otherwise ``None``.
        """
        if args and not kwargs:
            if len(args) != 1:
                raise ValueError("config() takes exactly one positional key")
            key = self._CONFIG_ALIASES.get(args[0], args[0])
            if key == "essid":
                return self._ssid if self._ssid is not None else self._config["essid"]
            if key not in self._config:
                raise ValueError("unknown config key: {}".format(key))
            return self._config[key]
        kwargs = {self._CONFIG_ALIASES.get(k, k): v for k, v in kwargs.items()}
        for key, value in kwargs.items():
            if key == "essid":
                self._ssid = value
            if key not in self._config and key != "essid":
                raise ValueError("unknown config key: {}".format(key))
            self._config[key] = value
        if kwargs:
            state.emit_event(
                "wlan_config",
                {"interface": self.interface_id, "keys": list(kwargs)},
            )
        return None

    def csi_enable(self, buffer_size: int = 16) -> None:
        """Enable Channel State Information capture (esp32).

        Args:
            buffer_size: Number of frames the circular buffer holds.

        Raises:
            OSError: If the interface is not active (as on real hardware).
        """
        if not self._active:
            raise OSError(22, "EINVAL")
        self._csi = {"size": buffer_size, "frames": [], "dropped": 0}

    def csi_disable(self) -> None:
        """Disable CSI capture and free its buffer."""
        self._csi = None

    def csi_read(self, result=None):
        """Read one CSI frame, or None when none is buffered.

        The emulator receives no Wi-Fi frames, so this is always None.
        """
        return None

    def csi_available(self) -> int:
        """Return the number of buffered CSI frames."""
        csi = getattr(self, "_csi", None)
        return len(csi["frames"]) if csi else 0

    def csi_dropped(self) -> int:
        """Return the number of CSI frames dropped on buffer overflow."""
        csi = getattr(self, "_csi", None)
        return csi["dropped"] if csi else 0

    def scan(self):
        """Scan for available wireless networks."""
        # Return mock networks
        state.emit_event("wlan_scan", {"interface": self.interface_id})
        return [
            (b"MockNetwork1", b"\x00\x11\x22\x33\x44\x55", 6, -45, 3, False),
            (b"MockNetwork2", b"\xaa\xbb\xcc\xdd\xee\xff", 11, -60, 4, False),
        ]


# Mock ethernet interface
class LAN(AbstractNIC):
    """Mock LAN interface (Ethernet)."""

    _EVENT_PREFIX = "lan"
    # ref_clk_mode values documented for the generic port.
    IN = 0
    OUT = 1

    def __init__(self, id=0, *, phy_type=None, phy_addr=None, ref_clk_mode=None, **kwargs):
        """Create a mock LAN (Ethernet) interface.

        Args:
            id: Ethernet port number.
            phy_type: PHY driver name (accepted, no effect).
            phy_addr: PHY address (accepted, no effect).
            ref_clk_mode: Reference-clock direction (accepted, no effect).
            **kwargs: Port-specific arguments (the esp32 constructor differs).
        """
        super().__init__(id)
        self._lan_config = {"mac": b"\x02\x00\x00\x00\x01\x00", "trace": 0, "low_power": False}
        state.emit_event("lan_init", {})

    def config(self, *args, **kwargs):
        """Get ``config("mac")`` or set ``trace=``/``low_power=``.

        Raises:
            ValueError: For an unknown parameter name.
        """
        if args and not kwargs:
            key = args[0]
            if key not in self._lan_config:
                raise ValueError("unknown config key: {}".format(key))
            return self._lan_config[key]
        for key, value in kwargs.items():
            if key not in ("trace", "low_power"):
                raise ValueError("unknown config key: {}".format(key))
            self._lan_config[key] = value
        return None

    def status(self, param=None):
        """Return the LAN status (``STAT_GOT_IP`` when connected)."""
        return STAT_GOT_IP if self._connected else STAT_IDLE


class WIZNET5K(AbstractNIC):
    """Mock WIZnet W5x00 Ethernet adaptor driver."""

    _EVENT_PREFIX = "wiznet5k"

    def __init__(self, spi, pin_cs, pin_rst) -> None:
        """Create a WIZNET5K driver object.

        Args:
            spi: SPI bus the module is wired to.
            pin_cs: Chip-select pin.
            pin_rst: Reset pin.
        """
        super().__init__(0)
        self._spi = spi
        self._pin_cs = pin_cs
        self._pin_rst = pin_rst
        state.emit_event("wiznet5k_init", {})

    def regs(self) -> None:
        """Dump the WIZnet5x00 registers (nothing to dump in the emulator)."""
        return None


class PPP(AbstractNIC):
    """Mock PPP network interface over a serial stream (v1.24+).

    Optional on rp2 and stm32; enabled by default on rp2 boards with
    networking since v1.29.
    """

    _EVENT_PREFIX = "ppp"

    SEC_NONE = 0
    SEC_PAP = 1
    SEC_CHAP = 2

    def __init__(self, stream) -> None:
        """Create a PPP interface.

        Args:
            stream: Serial stream (typically a ``machine.UART``) carrying PPP.
        """
        super().__init__(0)
        self._stream = stream
        state.emit_event("ppp_init", {})

    def connect(self, security: int = SEC_NONE, user=None, key=None) -> None:
        """Start the (asynchronous) PPP connection.

        Args:
            security: ``PPP.SEC_NONE``, ``PPP.SEC_PAP`` or ``PPP.SEC_CHAP``.
            user: Username for PAP/CHAP.
            key: Password for PAP/CHAP.
        """
        self._connected = True
        state.emit_event("ppp_connect", {"security": security})

    def disconnect(self) -> None:
        """Close the PPP connection."""
        self._connected = False
        state.emit_event("ppp_disconnect", {})

    def isconnected(self) -> bool:
        """Return True if PPP is connected."""
        return self._connected

    def status(self) -> int:
        """Return 1 when connected, else 0 (the docs leave this open)."""
        return 1 if self._connected else 0

    def config(self, *args, **kwargs):
        """Get (``config("stream")``) or set (``config(stream=...)``) options."""
        if kwargs:
            if "stream" in kwargs:
                self._stream = kwargs["stream"]
            return None
        if args and args[0] == "stream":
            return self._stream
        raise ValueError("unknown config param")

    def poll(self, irq_arg=None) -> None:
        """Process pending PPP data (``irq_arg`` is ignored)."""
        return None


_global_ipconfig = {"dns": "0.0.0.0", "prefer": 4}


def ipconfig(*args, **kwargs):
    """Get or set global IP settings (v1.24+).

    Documented parameters are ``dns`` (IPv4 or IPv6 address) and ``prefer``
    (``4`` or ``6``).

    Args:
        *args: A single parameter name to read.
        **kwargs: ``param=value`` pairs to set.

    Returns:
        The requested value for a get, else ``None``.

    Raises:
        ValueError: For an unknown parameter or invalid ``prefer`` value.
    """
    if kwargs:
        for key, value in kwargs.items():
            if key not in _global_ipconfig:
                raise ValueError("unknown config param")
            if key == "prefer":
                value = int(value)
                if value not in (4, 6):
                    raise ValueError("prefer must be 4 or 6")
            _global_ipconfig[key] = value
        return None
    if len(args) == 1:
        if args[0] not in _global_ipconfig:
            raise ValueError("unknown config param")
        return _global_ipconfig[args[0]]
    raise TypeError("ipconfig() takes one parameter name or keyword settings")


# Helper functions
def hostname(name: Optional[str] = None) -> str:
    """Get or set the network hostname."""
    return "micropython" if name is None else name


def country(code: Optional[str] = None) -> str:
    """Get or set the two-letter country code."""
    return "US" if code is None else code
