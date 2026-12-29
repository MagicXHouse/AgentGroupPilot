"""Find the CLI bundled with the current user's Codex installation."""
import ctypes
import os
from pathlib import Path


def _packages():
    """Ask Windows for registered packages, even if this process inherited an old PATH."""
    if os.name != 'nt':
        return
    family = 'OpenAI.Codex_2p2nqsd0c76g0'
    insufficient_buffer = 122
    try:
        kernel = ctypes.WinDLL('kernel32')
        count, size = ctypes.c_uint32(), ctypes.c_uint32()
        byref = ctypes.byref
        query = kernel.GetPackagesByPackageFamily
        if query(family, byref(count), None, byref(size), None) != insufficient_buffer:
            return
        names = (ctypes.c_wchar_p * count.value)()
        buffer = ctypes.create_unicode_buffer(size.value)
        if query(family, byref(count), names, byref(size), buffer):
            return

        def version(name):
            return tuple(map(int, name.split('_')[1].split('.')))

        for name in sorted(names[:count.value], key=version, reverse=True):
            length = ctypes.c_uint32()
            if kernel.GetPackagePathByFullName(name, byref(length), None) != insufficient_buffer:
                continue
            root = ctypes.create_unicode_buffer(length.value)
            if not kernel.GetPackagePathByFullName(name, byref(length), root):
                yield Path(root.value) / 'app' / 'resources' / 'codex.exe'
    except (AttributeError, OSError):
        # Registration can disappear during an update. Retry on the next check.
        return


def _candidates(saved):
    yield saved
    yield os.getenv('AGP_CODEX') or ''
    yield from _packages()
    # Never silently switch a previously configured executable to a PATH lookalike.
    if saved:
        return
    cwd = Path.cwd()
    names = ('codex.exe', 'codex.cmd') if os.name == 'nt' else ('codex',)
    for folder in os.get_exec_path():
        root = Path(folder.strip('"'))
        if root.is_absolute() and root != cwd:
            for name in names:
                yield root / name


def valid(value):
    try:
        path = Path(value or '')
        return path.is_absolute() and path.is_file()
    except (OSError, ValueError):
        return False


def resolve(saved=''):
    """Prefer valid user settings. Never cache a missing file or a versioned directory."""
    return next((str(path) for path in _candidates(saved) if valid(path)), '')
