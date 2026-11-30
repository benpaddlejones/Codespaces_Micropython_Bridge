"""Type stubs for MicroPython sys module."""
from typing import Any, Callable, List, Tuple, Optional

class _Implementation:
    """Object describing the running interpreter (``sys.implementation``)."""
    name: str
    version: Tuple[int, int, int]
    _machine: str
    _build: str  # "<BOARD>[-<VARIANT>]", added in v1.25
    _mpy: int
    _thread: str  # "GIL" or "unsafe"; only when threading is enabled (v1.26)

# Module attributes
argv: List[str]
byteorder: str
implementation: _Implementation
maxsize: int
modules: dict[str, Any]
path: List[str]
platform: str
ps1: str
ps2: str
stderr: Any
stdin: Any
stdout: Any
version: str
version_info: Tuple[int, int, int]

def exit(retval: int = ...) -> None:
    """Terminate the current program with the given exit code."""
    ...

def atexit(func: Optional[Any] = ...) -> Optional[Any]:
    """Register cleanup function to call on exit."""
    ...

def print_exception(exc: BaseException, file: Any = ...) -> None:
    """Print exception with traceback to a file-like object."""
    ...


ps1: str
ps2: str
tracebacklimit: int

def atexit(func: Optional[Callable[[], None]]) -> Optional[Callable[[], None]]:
    """Register ``func`` to run at termination; returns the previous one."""
    ...
