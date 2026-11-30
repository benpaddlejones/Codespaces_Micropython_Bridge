"""MicroPython `uio` module emulator - wraps standard Python io."""
import errno as _errno
import io as _io
# The mock is installed as ``io`` (see runner.py), so it must stay a superset
# of CPython's io: stdlib modules (gzip, urllib, tarfile ...) rely on names
# such as BufferedIOBase and TextIOWrapper.
from io import *  # noqa: F401,F403
from io import StringIO, BytesIO, FileIO

__all__ = ["StringIO", "BytesIO", "IOBase", "FileIO", "open"]


class IOBase(_io.RawIOBase):
    """MicroPython's minimal base class for custom streams.

    Subclasses override ``readinto``, ``write`` and ``ioctl``; the standard
    ``read()``/``readline()``/``close()``/``flush()`` come from the stream
    layer (here CPython's ``RawIOBase``), matching the docs.
    """

    def readinto(self, buf) -> int:
        """Read into ``buf``; return the byte count, 0 at EOF, or None if no data.

        Raises:
            OSError: ``EINVAL`` unless a subclass overrides this.
        """
        raise OSError(_errno.EINVAL, "readinto not implemented")

    def write(self, buf) -> int:
        """Write ``buf``; return the byte count or None if it cannot accept data.

        Raises:
            OSError: ``EINVAL`` unless a subclass overrides this.
        """
        raise OSError(_errno.EINVAL, "write not implemented")

    def ioctl(self, op: int, arg: int) -> int:
        """Control the stream: ``1`` flush, ``3`` poll, ``4`` close.

        Args:
            op: Operation number.
            arg: Operation argument (unused by the default implementation).

        Returns:
            int: ``0`` for the operations the default implementation accepts.

        Raises:
            OSError: ``EINVAL`` for an unknown operation.
        """
        if op in (1, 3, 4):
            return 0
        raise OSError(_errno.EINVAL, "unsupported ioctl")

# uio.open is the same as built-in open
open = open
