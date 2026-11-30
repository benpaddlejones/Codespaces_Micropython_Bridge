"""MicroPython `uos` module emulator - wraps standard Python os."""
from os import *

_VFS_NAMES = ("VfsFat", "VfsLfs1", "VfsLfs2", "VfsPosix")


def __getattr__(name):
    """Resolve the deprecated ``os.Vfs*`` aliases to the ``vfs`` module classes."""
    if name in _VFS_NAMES:
        import vfs
        return getattr(vfs, name)
    raise AttributeError("module 'os' has no attribute {!r}".format(name))


def mount(fsobj, mount_point, *, readonly=False):
    """Mount a filesystem (deprecated alias of :func:`vfs.mount`)."""
    import vfs
    return vfs.mount(fsobj, mount_point, readonly=readonly)


def umount(mount_point):
    """Unmount a filesystem (deprecated alias of :func:`vfs.umount`)."""
    import vfs
    return vfs.umount(mount_point)


def dupterm_notify(obj_in, /):
    """Notify the REPL that ``obj_in`` has data ready (no effect in the emulator)."""
    return None


# MicroPython-specific functions that map to os equivalents
def ilistdir(path="."):
    """Iterate over directory entries (MicroPython-style)."""
    import os
    for name in os.listdir(path):
        full_path = os.path.join(path, name)
        if os.path.isdir(full_path):
            yield (name, 0x4000, 0)  # directory
        else:
            stat = os.stat(full_path)
            yield (name, 0x8000, stat.st_size)  # file

def dupterm(stream, index=0):
    """Duplicate terminal - stub for emulator."""
    pass
