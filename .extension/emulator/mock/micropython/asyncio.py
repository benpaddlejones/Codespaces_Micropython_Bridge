"""MicroPython ``asyncio`` (uasyncio v3) module emulator.

Wraps CPython's :mod:`asyncio` and adds MicroPython-specific surface such as
``sleep_ms`` and ``ThreadSafeFlag``. Targets MicroPython v1.23.0 API.

See: https://docs.micropython.org/en/latest/library/asyncio.html
"""
from __future__ import annotations

# The mock loads under sys.modules['asyncio'], shadowing the real CPython
# asyncio. The runner pre-stashes the real module under '_real_asyncio'
# precisely so we can pull the canonical implementation here.
import _real_asyncio as _asyncio

# Re-export everything CPython's asyncio exposes so internal cross-imports
# (e.g. `from asyncio import DefaultEventLoopPolicy` inside _LoopBoundMixin)
# resolve against the mock module. The MicroPython-specific additions below
# then override or add to that surface.
from _real_asyncio import *  # noqa: F401,F403

from typing import Any, Optional

import state

run = _asyncio.run
create_task = _asyncio.create_task
sleep = _asyncio.sleep
wait_for = _asyncio.wait_for
gather = _asyncio.gather
current_task = _asyncio.current_task
open_connection_cpython = _asyncio.open_connection
start_server_cpython = _asyncio.start_server

Event = _asyncio.Event
Lock = _asyncio.Lock
Queue = _asyncio.Queue
CancelledError = _asyncio.CancelledError


async def sleep_ms(ms: int) -> None:
    """Sleep for the given number of milliseconds.

    MicroPython-specific helper that simply forwards to :func:`asyncio.sleep`
    after converting milliseconds to seconds.

    Args:
        ms: Number of milliseconds to sleep.
    """
    await _asyncio.sleep(max(0, ms) / 1000.0)


async def wait_for_ms(awaitable, timeout: int):
    """Like :func:`wait_for` but ``timeout`` is an integer in milliseconds.

    Args:
        awaitable: Coroutine or task to wait for.
        timeout: Timeout in milliseconds.

    Returns:
        The result of ``awaitable``.

    Raises:
        asyncio.TimeoutError: If the timeout expires first.
    """
    return await _asyncio.wait_for(awaitable, timeout / 1000.0)


class Loop:
    """The object that schedules and runs tasks.

    MicroPython documents this as non-constructible: use
    :func:`get_event_loop`. Attributes not in the MicroPython API (for
    example ``call_later``) fall through to the underlying CPython loop so
    existing code keeps working.
    """

    def __init__(self, loop) -> None:
        """Wrap a CPython event loop (use :func:`get_event_loop` instead).

        Args:
            loop: The CPython event loop to drive.
        """
        self._loop = loop

    def create_task(self, coro):
        """Create a task from ``coro`` and return the new Task."""
        return self._loop.create_task(coro)

    def run_forever(self) -> None:
        """Run the loop until :meth:`stop` is called."""
        self._loop.run_forever()

    def run_until_complete(self, awaitable):
        """Run until ``awaitable`` completes and return its result."""
        return self._loop.run_until_complete(awaitable)

    def stop(self) -> None:
        """Stop :meth:`run_forever` at the next opportunity."""
        self._loop.stop()

    def close(self) -> None:
        """Close the loop."""
        self._loop.close()

    def set_exception_handler(self, handler) -> None:
        """Set the handler called for exceptions in tasks."""
        self._loop.set_exception_handler(handler)

    def get_exception_handler(self):
        """Return the current exception handler (None for the default)."""
        return self._loop.get_exception_handler()

    def default_exception_handler(self, context) -> None:
        """Run the default exception handler for ``context``."""
        self._loop.default_exception_handler(context)

    def call_exception_handler(self, context) -> None:
        """Call the current exception handler with ``context``."""
        self._loop.call_exception_handler(context)

    def __getattr__(self, name):
        """Fall back to the wrapped CPython loop for non-MicroPython names."""
        return getattr(self._loop, name)


_loop_wrapper = None


def get_event_loop(runq_len: int = 0, waitq_len: int = 0) -> Loop:
    """Return the event loop, creating it on first use.

    Args:
        runq_len: Ignored (MicroPython run-queue size).
        waitq_len: Ignored (MicroPython wait-queue size).

    Returns:
        Loop: The (single) event loop wrapper.
    """
    global _loop_wrapper
    cpython_loop = _asyncio.get_event_loop()
    if _loop_wrapper is None or _loop_wrapper._loop is not cpython_loop:
        _loop_wrapper = Loop(cpython_loop)
    return _loop_wrapper


class Stream:
    """A TCP stream connection acting as both reader and writer.

    ``StreamReader`` and ``StreamWriter`` alias this class, as in MicroPython.
    """

    def __init__(self, reader=None, writer=None) -> None:
        """Wrap a CPython reader/writer pair.

        Args:
            reader: CPython ``asyncio.StreamReader`` (or None for write-only).
            writer: CPython ``asyncio.StreamWriter`` (or None for read-only).
        """
        self._reader = reader
        self._writer = writer

    def get_extra_info(self, v: str):
        """Return extra information about the stream (``peername``)."""
        return self._writer.get_extra_info(v) if self._writer else None

    def close(self) -> None:
        """Close the stream."""
        if self._writer:
            self._writer.close()

    async def wait_closed(self) -> None:
        """Wait until the stream is closed."""
        if self._writer:
            await self._writer.wait_closed()

    async def read(self, n: int = -1) -> bytes:
        """Read up to ``n`` bytes (until EOF when ``n`` is -1)."""
        return await self._reader.read(n)

    async def readinto(self, buf) -> int:
        """Read into ``buf`` and return the number of bytes read."""
        data = await self._reader.read(len(buf))
        buf[:len(data)] = data
        return len(data)

    async def readexactly(self, n: int) -> bytes:
        """Read exactly ``n`` bytes."""
        return await self._reader.readexactly(n)

    async def readline(self) -> bytes:
        """Read one line including its newline."""
        return await self._reader.readline()

    def write(self, buf) -> None:
        """Buffer ``buf`` for sending; await :meth:`drain` to flush."""
        self._writer.write(buf)

    async def drain(self) -> None:
        """Flush the write buffer."""
        await self._writer.drain()


StreamReader = Stream
StreamWriter = Stream


async def open_connection(host, port, ssl=None, server_hostname=None):
    """Open a TCP connection and return ``(stream, stream)``.

    Args:
        host: Host name or address.
        port: TCP port.
        ssl: Optional SSL context or True.
        server_hostname: Host name for certificate checks.

    Returns:
        tuple: The same :class:`Stream` twice (reader and writer).
    """
    reader, writer = await open_connection_cpython(
        host, port, ssl=ssl, server_hostname=server_hostname)
    stream = Stream(reader, writer)
    return stream, stream


async def start_server(callback, host, port, backlog=5, ssl=None):
    """Start a TCP server calling ``callback(stream, stream)`` per connection.

    Args:
        callback: Coroutine function taking the reader and writer.
        host: Address to bind.
        port: TCP port.
        backlog: Listen backlog.
        ssl: Optional SSL context.

    Returns:
        The CPython ``Server`` object (has ``close()``/``wait_closed()``).
    """
    async def handle(reader, writer):
        """Wrap the CPython pair in a Stream for the user callback."""
        stream = Stream(reader, writer)
        await callback(stream, stream)

    return await start_server_cpython(handle, host, port, backlog=backlog, ssl=ssl)


class ThreadSafeFlag:
    """MicroPython's ``asyncio.ThreadSafeFlag`` primitive.

    A one-shot event that can be set from any thread (including an ISR on
    real hardware) and awaited from a coroutine. ``wait()`` clears the flag
    on return, matching the MicroPython contract.
    """

    def __init__(self) -> None:
        """Create a new flag in the cleared state."""
        self._event = _asyncio.Event()

    def set(self) -> None:
        """Set the flag and wake any awaiter.

        Safe to call from synchronous code; in the emulator there is no ISR
        context to worry about.
        """
        self._event.set()
        state.emit_event("asyncio_flag", {"action": "set"})

    def clear(self) -> None:
        """Reset the flag to the unset state.

        MicroPython itself does not expose ``clear()`` publicly, but several
        community ports do; including it keeps the mock useful for tests.
        """
        self._event.clear()
        state.emit_event("asyncio_flag", {"action": "clear"})

    async def wait(self) -> None:
        """Wait until the flag is set, then clear it before returning."""
        state.emit_event("asyncio_flag", {"action": "wait"})
        await self._event.wait()
        self._event.clear()


__all__ = [
    "run",
    "create_task",
    "sleep",
    "sleep_ms",
    "wait_for",
    "wait_for_ms",
    "Loop",
    "Stream",
    "gather",
    "current_task",
    "get_event_loop",
    "open_connection",
    "start_server",
    "Event",
    "Lock",
    "Queue",
    "StreamReader",
    "StreamWriter",
    "CancelledError",
    "ThreadSafeFlag",
]
