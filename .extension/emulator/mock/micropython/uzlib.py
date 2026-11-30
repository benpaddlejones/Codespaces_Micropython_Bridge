"""MicroPython `zlib` module emulator - a superset of CPython's zlib.

The mock is installed as ``zlib``, so it re-exports everything from CPython's
zlib (stdlib modules such as gzip need ``Z_SYNC_FLUSH`` and friends) and only
overrides ``compress``/``decompress`` with the documented MicroPython
signatures ``compress(data, wbits=15, /)`` and ``decompress(data, wbits=15, /)``.
"""
from zlib import *  # noqa: F401,F403
from zlib import compress as _compress, decompress as _decompress

__all__ = ["compress", "decompress", "DecompIO"]


def compress(data: bytes, wbits: int = 15, /, **kwargs) -> bytes:
    """Compress ``data`` (v1.29 ``zlib.compress``).

    The second positional argument is ``wbits`` (MicroPython); CPython's
    ``level=`` is still accepted as a keyword for stdlib callers.

    Args:
        data: Bytes to compress.
        wbits: Window size: 9..15 for a zlib stream, negative for raw
            deflate, 25..31 for gzip (same convention as CPython).
        **kwargs: Extra CPython keyword arguments (for example ``level``).

    Returns:
        bytes: The compressed data.
    """
    options = dict(kwargs)
    options.setdefault("wbits", wbits)
    return _compress(data, **options)


def decompress(data: bytes, wbits: int = 15, /, *args, **kwargs) -> bytes:
    """Decompress ``data`` (v1.29 ``zlib.decompress``).

    Args:
        data: Compressed bytes.
        wbits: Window size / format, as for :func:`compress`; ``0`` reads the
            window size from the zlib header and 35-47 auto-detects zlib or gzip.
        *args: Extra CPython positional arguments (``bufsize``).
        **kwargs: Extra CPython keyword arguments.

    Returns:
        bytes: The decompressed data.
    """
    return _decompress(data, wbits, *args, **kwargs)


class DecompIO:
    """
    Streaming decompression wrapper.
    
    This allows decompressing data as a file-like stream.
    """
    
    def __init__(self, stream, wbits: int = 0):
        """
        Create a decompression stream.
        
        Args:
            stream: Input stream with compressed data
            wbits: Window size bits
        """
        self._stream = stream
        self._wbits = wbits
        self._buffer = b""
        self._finished = False
    
    def read(self, size: int = -1) -> bytes:
        """Read and decompress data from the stream."""
        if self._finished:
            return b""
        
        # Read all remaining data and decompress
        data = self._stream.read()
        if data:
            try:
                self._buffer = decompress(data, self._wbits)
            except Exception:
                self._buffer = b""
        
        self._finished = True
        
        if size < 0:
            return self._buffer
        else:
            result = self._buffer[:size]
            self._buffer = self._buffer[size:]
            return result
    
    def readinto(self, buf: bytearray) -> int:
        """Read decompressed data into a buffer."""
        data = self.read(len(buf))
        buf[:len(data)] = data
        return len(data)
