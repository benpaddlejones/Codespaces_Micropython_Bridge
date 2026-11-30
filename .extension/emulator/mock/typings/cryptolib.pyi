"""Type stubs for MicroPython cryptolib module (generated from the emulator mock)."""
from typing import Any, Callable, Optional, Union

MODE_CBC: int

MODE_CTR: int

MODE_ECB: int

class aes:
    """An AES cipher object (lower-case, as in MicroPython)."""
    def __init__(self, key, mode: int, IV=...) -> None: ...
    def encrypt(self, in_buf, out_buf=...): ...
    def decrypt(self, in_buf, out_buf=...): ...
