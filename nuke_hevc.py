import ctypes
import os
from functools import lru_cache
from pathlib import Path

import nuke


def install():
    if (nuke.NUKE_VERSION_MAJOR, nuke.NUKE_VERSION_MINOR) >= (17, 2):
        return

    branch = f"{nuke.NUKE_VERSION_MAJOR}.{nuke.NUKE_VERSION_MINOR}"
    plugin_dir = Path(__file__).resolve().parent / "plugins" / branch
    nuke_plugin_dir = Path(nuke.env["ExecutablePath"]).parent / "plugins"
    if nuke.NUKE_VERSION_MAJOR == 16:
        executable = plugin_dir / "hevcConverter.exe"
        if not executable.is_file():
            nuke.warning(f"HEVC auto-conversion unavailable: missing {executable}")
            return
        from hevc_convert import Converter

        converter = Converter(executable, nuke_plugin_dir)
        nuke.addOnCreate(converter.schedule_read, nodeClass="Read")
        nuke.addKnobChanged(converter.file_changed, nodeClass="Read")
        nuke.addOnDestroy(converter.forget_read, nodeClass="Read")
        nuke.addOnScriptClose(converter.close)
        return

    reader_dll = plugin_dir / "hevcReader.dll"
    if not reader_dll.is_file():
        return

    nuke.pluginAddPath(f"./plugins/{branch}")
    with os.add_dll_directory(str(nuke_plugin_dir)):
        plugin = ctypes.CDLL(str(reader_dll))
        nuke.load("hevcReader")
    can_read = plugin.nuke_hevc_can_read
    can_read.argtypes = [ctypes.c_char_p]
    can_read.restype = ctypes.c_int

    @lru_cache(maxsize=128)
    def is_hevc(path, size, modified, created):
        return bool(can_read(path.encode("utf-8")))

    def route_hevc(path):
        # Select the NDK reader without changing the Read node's stored filename.
        if path.lower().startswith("hevc:") or not path.lower().endswith((".mp4", ".mov", ".m4v")):
            return path
        try:
            stat = os.stat(path)
        except (OSError, ValueError):
            return path
        if is_hevc(os.path.abspath(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns):
            return "hevc:" + path
        return path

    nuke.addFilenameFilter(route_hevc)
