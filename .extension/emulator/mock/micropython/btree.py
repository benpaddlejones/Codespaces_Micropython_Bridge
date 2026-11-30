"""MicroPython ``btree`` module emulator: a sorted key/value database.

The database lives in memory and is written to the stream (pickled, so not
byte-compatible with a real BTree file) on ``flush()``/``close()``; an
existing non-empty stream is loaded on ``open()``.

See: https://docs.micropython.org/en/latest/library/btree.html
"""
import pickle

INCL = 1
DESC = 2


class _BTree:
    """An open BTree database (what ``btree.open()`` returns)."""

    def __init__(self, stream) -> None:
        """Load any existing contents from ``stream``.

        Args:
            stream: Random-access binary stream (an open file).
        """
        self._stream = stream
        self._data = {}
        self._closed = False
        stream.seek(0)
        raw = stream.read()
        if raw:
            self._data = pickle.loads(raw)

    def _check(self) -> None:
        """Raise ValueError if the database was closed."""
        if self._closed:
            raise ValueError("database is closed")

    def close(self) -> None:
        """Flush and close the database (the stream stays open)."""
        if not self._closed:
            self.flush()
            self._closed = True

    def flush(self) -> None:
        """Write the database to the underlying stream."""
        self._check()
        self._stream.seek(0)
        self._stream.write(pickle.dumps(self._data))
        if hasattr(self._stream, "flush"):
            self._stream.flush()

    def __getitem__(self, key: bytes) -> bytes:
        """Return the value for ``key`` or raise KeyError."""
        self._check()
        return self._data[key]

    def get(self, key: bytes, default=None, /):
        """Return the value for ``key``, or ``default`` if absent."""
        self._check()
        return self._data.get(key, default)

    def __setitem__(self, key: bytes, val: bytes) -> None:
        """Store ``val`` under ``key``."""
        self._check()
        self._data[key] = val

    def __delitem__(self, key: bytes) -> None:
        """Delete ``key`` (KeyError if absent)."""
        self._check()
        del self._data[key]

    def __contains__(self, key: bytes) -> bool:
        """Return True if ``key`` is in the database."""
        self._check()
        return key in self._data

    def __iter__(self):
        """Iterate over all keys in order."""
        return iter(self.keys())

    def _range(self, start_key=None, end_key=None, flags=0):
        """Return the sorted keys in the requested range."""
        self._check()
        keys = sorted(self._data)
        if flags & DESC:
            keys.reverse()
        out = []
        for key in keys:
            if flags & DESC:
                if start_key is not None and key > start_key:
                    continue
                if end_key is not None and (key < end_key or (key == end_key and not flags & INCL)):
                    continue
            else:
                if start_key is not None and key < start_key:
                    continue
                if end_key is not None and (key > end_key or (key == end_key and not flags & INCL)):
                    continue
            out.append(key)
        return out

    def keys(self, start_key=None, end_key=None, flags=0):
        """Iterate over keys in ``[start_key, end_key)`` (``INCL``/``DESC`` in ``flags``)."""
        return iter(self._range(start_key, end_key, flags))

    def values(self, start_key=None, end_key=None, flags=0):
        """Iterate over values for the keys in the given range."""
        return iter([self._data[k] for k in self._range(start_key, end_key, flags)])

    def items(self, start_key=None, end_key=None, flags=0):
        """Iterate over ``(key, value)`` pairs in the given range."""
        return iter([(k, self._data[k]) for k in self._range(start_key, end_key, flags)])


def open(stream, *, flags: int = 0, pagesize: int = 0, cachesize: int = 0,
         minkeypage: int = 0) -> _BTree:
    """Open a database on a random-access ``stream``.

    Args:
        stream: Binary stream such as an open file.
        flags: Currently unused.
        pagesize: Node page size, 512-65536 or 0 for the default.
        cachesize: Suggested cache size in bytes (accepted, no effect).
        minkeypage: Minimum number of keys per page (accepted, no effect).

    Returns:
        The database object.
    """
    return _BTree(stream)
