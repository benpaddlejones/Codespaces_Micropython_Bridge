"""MicroPython ``vfs`` module emulator (v1.20+).

Provides ``mount`` / ``umount`` and stub block-device-backed filesystem
classes (``VfsFat``, ``VfsLfs2``) sufficient for tests that exercise the
filesystem-management API surface.

See: https://docs.micropython.org/en/latest/library/vfs.html
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import state

# Module-level registry of currently mounted filesystems. Keys are mount
# points, values are ``(fsobj, readonly)`` tuples.
_mounts: Dict[str, Tuple[Any, bool]] = {}


def mount(
    fsobj: Any = None, mount_point: Optional[str] = None, *, readonly: bool = False
) -> Optional[List[Tuple[Any, str]]]:
    """Mount a filesystem object at ``mount_point``, or list the mounts.

    Called with no arguments (v1.25+) it returns a list of
    ``(fsobj, mount_point)`` tuples for every active mount.

    Args:
        fsobj: Filesystem object exposing the VFS protocol.
        mount_point: Absolute mount point path (e.g. ``"/sd"``).
        readonly: When true, mount as read-only.

    Returns:
        list | None: The active mounts when called with no arguments.

    Raises:
        OSError: When ``mount_point`` is already mounted.
        TypeError: When only one of ``fsobj`` and ``mount_point`` is given.
    """
    if fsobj is None and mount_point is None:
        return [(fs, point) for point, (fs, _ro) in _mounts.items()]
    if fsobj is None or mount_point is None:
        raise TypeError("mount() takes no arguments or both fsobj and mount_point")
    if mount_point in _mounts:
        raise OSError(17, "EEXIST")
    _mounts[mount_point] = (fsobj, readonly)
    state.emit_event(
        "vfs",
        {"op": "mount", "mount_point": mount_point, "readonly": readonly},
    )


def umount(mount_point: str) -> None:
    """Unmount the filesystem mounted at ``mount_point``.

    Args:
        mount_point: Mount point previously passed to :func:`mount`.

    Raises:
        OSError: When ``mount_point`` is not currently mounted.
    """
    if mount_point not in _mounts:
        raise OSError(2, "ENOENT")
    del _mounts[mount_point]
    state.emit_event("vfs", {"op": "umount", "mount_point": mount_point})


class _VfsBase:
    """Shared stub behaviour for VFS classes.

    The emulator does not implement real block-device filesystems; instead
    every method records its invocation and returns benign defaults.
    """

    def __init__(self, block_device: Any) -> None:
        """Store the backing block device reference.

        Args:
            block_device: Object implementing the MicroPython block-device
                protocol (``readblocks``/``writeblocks``/``ioctl``).
        """
        self.block_device = block_device
        self._cwd = "/"

    @classmethod
    def mkfs(cls, block_device: Any) -> None:
        """Format ``block_device`` with a fresh filesystem.

        Args:
            block_device: Backing block device.
        """
        state.emit_event("vfs", {"op": "mkfs", "fs": cls.__name__})

    def statvfs(self, path: str) -> Tuple[int, int, int, int, int, int, int, int, int, int]:
        """Return a ``statvfs`` 10-tuple for ``path``.

        Args:
            path: Path inside the filesystem.

        Returns:
            A 10-tuple of zeros mirroring the layout of the real ``statvfs``.
        """
        return (0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

    def chdir(self, path: str) -> None:
        """Change the current working directory of the filesystem.

        Args:
            path: Target directory path.
        """
        self._cwd = path

    def getcwd(self) -> str:
        """Return the current working directory.

        Returns:
            The stored cwd path.
        """
        return self._cwd


class VfsFat(_VfsBase):
    """Stub FAT filesystem backed by an arbitrary block device."""


class VfsLfs2(_VfsBase):
    """Stub LittleFS v2 filesystem backed by an arbitrary block device."""

    def __init__(
        self,
        block_device: Any,
        readsize: int = 32,
        progsize: int = 32,
        lookahead: int = 32,
        mtime: bool = True,
    ) -> None:
        """Store LittleFS-specific tuning parameters.

        Args:
            block_device: Backing block device.
            readsize: Read buffer size in bytes.
            progsize: Program (write) buffer size in bytes.
            lookahead: Lookahead buffer size in bytes.
            mtime: When true, store modification timestamps.
        """
        super().__init__(block_device)
        self.readsize = readsize
        self.progsize = progsize
        self.lookahead = lookahead
        self.mtime = mtime


class VfsLfs1(_VfsBase):
    """Stub LittleFS v1 filesystem backed by an arbitrary block device."""

    def __init__(
        self,
        block_device: Any,
        readsize: int = 32,
        progsize: int = 32,
        lookahead: int = 32,
    ) -> None:
        """Store LittleFS-specific tuning parameters.

        Args:
            block_device: Backing block device.
            readsize: Read buffer size in bytes.
            progsize: Program (write) buffer size in bytes.
            lookahead: Lookahead buffer size in bytes.
        """
        super().__init__(block_device)
        self.readsize = readsize
        self.progsize = progsize
        self.lookahead = lookahead


class VfsPosix(_VfsBase):
    """Filesystem object that accesses the host POSIX filesystem."""

    def __init__(self, root: Any = None) -> None:
        """Create a POSIX filesystem rooted at ``root``.

        Args:
            root: Host directory to use as the filesystem root, or None for
                the current directory.
        """
        super().__init__(None)
        self.root = root


_ROMFS_MAGIC = b"\xd2\xcd\x31"


class VfsRom(_VfsBase):
    """Read-only ROMFS filesystem (validates the image header only).

    The emulator does not parse ROMFS contents: ``open()`` of any path raises
    ``OSError(ENOENT)`` and write modes raise ``OSError(EROFS)``.
    """

    def __init__(self, buffer: Any) -> None:
        """Validate the ROMFS magic bytes.

        Args:
            buffer: bytes-like object holding a ROMFS image.

        Raises:
            OSError: ``ENODEV`` if ``buffer`` is too small or not ROMFS.
        """
        data = bytes(buffer[:len(_ROMFS_MAGIC)])
        if data != _ROMFS_MAGIC:
            raise OSError(19, "ENODEV")
        super().__init__(buffer)

    def open(self, path: str, mode: str = "r") -> Any:
        """Open a file read-only.

        Args:
            path: File path inside the image.
            mode: Open mode; anything but reading raises ``EROFS``.

        Raises:
            OSError: ``EROFS`` for write modes, otherwise ``ENOENT``.
        """
        if any(flag in mode for flag in "wa+x"):
            raise OSError(30, "EROFS")
        raise OSError(2, "ENOENT")


def rom_ioctl(op: int, *args: Any) -> Any:
    """Access the device's ROM partitions (ROMFS ports only).

    The emulator has no ROM partitions: operation ``1`` reports ``0`` and
    every other operation raises ``OSError(EINVAL)``.

    Args:
        op: Operation number (see the MicroPython docs).
        *args: Operation arguments.

    Returns:
        int: ``0`` partitions for ``op == 1``.

    Raises:
        OSError: ``EINVAL`` for any other operation.
    """
    if op == 1:
        return 0
    raise OSError(22, "EINVAL")


__all__ = [
    "mount", "umount", "VfsFat", "VfsLfs1", "VfsLfs2", "VfsPosix", "VfsRom",
    "rom_ioctl",
]
