"""MicroPython ``aioespnow`` module emulator: asyncio support for ESP-NOW."""
import asyncio

from espnow import ESPNow


class AIOESPNow(ESPNow):
    """ESP-NOW with ``asyncio``-friendly send/receive (singleton like ESPNow)."""

    async def arecv(self):
        """Wait for the next message and return ``[mac, msg]``."""
        while not self.any():
            await asyncio.sleep(0.01)
        return self.recv(0)

    async def airecv(self):
        """Like :meth:`arecv` but with reusable bytearrays."""
        while not self.any():
            await asyncio.sleep(0.01)
        return self.irecv(0)

    async def asend(self, mac, msg=None, sync: bool = True) -> bool:
        """Send ``msg`` to ``mac`` (see :meth:`ESPNow.send`)."""
        return self.send(mac, msg, sync)

    def __aiter__(self):
        """Iterate asynchronously over received messages."""
        return self

    async def __anext__(self):
        """Return the next received message."""
        return await self.airecv()
