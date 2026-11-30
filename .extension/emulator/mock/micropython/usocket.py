"""MicroPython `usocket` module emulator - wraps standard Python socket."""
from socket import *

# MicroPython's usocket is compatible with Python's socket
# Re-export everything from socket

# Documented as ``IPPROTO_SEC``; the docs give no numeric value.
IPPROTO_SEC = 256


def _sock_read(self, size: int = -1) -> bytes:
    """Read up to ``size`` bytes, or until EOF when ``size`` is omitted/negative."""
    if size is not None and size >= 0:
        return self.recv(size)
    chunks = []
    while True:
        chunk = self.recv(4096)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _sock_readinto(self, buf, nbytes: int = 0) -> int:
    """Read into ``buf`` (at most ``nbytes`` when given); return the byte count."""
    return self.recv_into(buf, nbytes) if nbytes else self.recv_into(buf)


def _sock_readline(self) -> bytes:
    """Read one line (including the trailing newline) from the socket."""
    line = bytearray()
    while True:
        byte = self.recv(1)
        if not byte:
            break
        line += byte
        if byte == b"\n":
            break
    return bytes(line)


def _sock_write(self, buf) -> int:
    """Write all of ``buf`` to the socket and return its length."""
    self.sendall(buf)
    return len(buf)


# MicroPython sockets are streams, so scripts may use read()/write() on them.
# The class is plain Python in CPython, so the methods can be attached.
socket.read = _sock_read
socket.readinto = _sock_readinto
socket.readline = _sock_readline
socket.write = _sock_write

__all__ = [
    'socket', 'AF_INET', 'AF_INET6', 'SOCK_STREAM', 'SOCK_DGRAM',
    'SOCK_RAW', 'SOL_SOCKET', 'SO_REUSEADDR', 'IPPROTO_TCP',
    'getaddrinfo', 'inet_aton', 'inet_ntoa', 'IPPROTO_SEC',
]
