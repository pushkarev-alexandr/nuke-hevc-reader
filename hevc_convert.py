"""Nuke 16 import hooks. All node and Qt operations run on the main thread."""

import hashlib
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import nuke
from PySide6.QtCore import QProcess, QTimer


def _signature(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _owner(source):
    # Keep the identity in the MOV itself. Different extensions can share a stem.
    name = hashlib.sha256(source.name.lower().encode("utf-8")).hexdigest()
    return f"nuke-hevc:1:{name}:"


class Converter:
    def __init__(self, executable, plugins):
        self.exe = str(executable)
        self.cwd = str(plugins)
        self.scheduled = {}
        self.pending = {}
        self.auto_color = {}
        self.process = None
        self.task = None

    @lru_cache(maxsize=128)
    def _probe(self, path, signature):
        # Windows looks in the child working directory for Nuke's FFmpeg DLLs.
        result = subprocess.run(
            [self.exe, "--probe", str(path)], cwd=self.cwd, capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=15,
        )
        info = result.stdout.decode("utf-8", errors="replace").strip()
        # Only a tagged ProRes file has a stamp, matrix and transfer function.
        fields = info.rsplit("\t", 2)
        if len(fields) == 3:
            return tuple(fields)
        return info, None, None

    def hevc_source(self, path):
        if not path.lower().endswith((".mp4", ".mov", ".m4v")):
            return None
        source = Path(path).absolute()
        try:
            signature = _signature(source)
        except (OSError, ValueError):
            return None
        try:
            if self._probe(source, signature)[0] == "hevc":
                return source
        except (OSError, subprocess.SubprocessError) as error:
            nuke.warning(f"Cannot inspect {source}: {error}")

    def file_changed(self):
        if nuke.thisKnob().name() == "file":
            self.schedule_read()

    def forget_read(self):
        self.auto_color.pop(nuke.thisNode(), None)

    def _apply_color_settings(self, read, path, matrix, transfer):
        if transfer == "arib-std-b67":
            name, value = "colorspace", "HybridLogGamma"
        elif transfer != "smpte2084" and matrix in ("smpte170m", "bt470bg"):
            name, value = "mov64_ycbcr_matrix", "Rec 601"
        else:
            return
        knob = read.knob(name)
        # Index 0 is the automatic choice in both menus, even with custom defaults.
        if knob is not None and not knob.isAnimated() and knob.getValue() == 0 and value in knob.values():
            knob.setValue(value)
            self.auto_color[read] = path, name, value

    def schedule_read(self):
        read = nuke.thisNode()
        if not nuke.GUI:
            self._process(read)
            return
        # Coalesce creation and file changes until Read validation has finished.
        if not self.scheduled:
            QTimer.singleShot(0, self._flush)
        self.scheduled[read] = None

    def _flush(self):
        reads, self.scheduled = self.scheduled, {}
        for read in reads:
            self._process(read)

    def _process(self, read):
        try:
            path = read["file"].value()
            # Only undo our own setting when the user replaces the clip.
            previous = self.auto_color.get(read)
            if previous and path != previous[0]:
                _, name, value = self.auto_color.pop(read)
                knob = read.knob(name)
                if knob is not None and not knob.isAnimated() and knob.value() == value:
                    knob.setValue(0)
        except (ValueError, RuntimeError):
            return  # Deleted before the timer fired.
        source = self.hevc_source(path)
        if not source:
            return
        # Multiple Reads of a clip share one conversion. Run one encoder at a time.
        self.pending.setdefault(source, {})[read] = path
        if self.process is None:
            self._start()

    def _start(self):
        self.source = next(iter(self.pending))
        self.target = self.source.with_name(self.source.stem + "_converted.mov")
        self.temp = None
        try:
            self.signature = _signature(self.source)
            owner = _owner(self.source)
            self.stamp = f"{owner}{self.signature[0]}:{self.signature[1]}"
            self.previous = self._existing()
            if self.previous == self.stamp:
                self._finish()
                return
            if self.previous is not None and not self.previous.startswith(owner):
                raise RuntimeError(f"Won't overwrite an unrelated file: {self.target}")
            with tempfile.NamedTemporaryFile(dir=self.source.parent, prefix=".hevc-", suffix=".part",
                                             delete=False) as temp:
                self.temp = Path(temp.name)
            self.process = process = QProcess()
            process.setWorkingDirectory(self.cwd)
            process.readyReadStandardOutput.connect(self._progress)
            process.finished.connect(self._completed)
            process.errorOccurred.connect(self._error)
            if nuke.GUI:
                self.task = nuke.ProgressTask("HEVC to ProRes 4444")
                self.task.setMessage(self.source.name)
            process.start(self.exe, [str(self.source), str(self.temp), self.stamp])
            if not nuke.GUI:
                # Terminal Nuke has no interactive event loop.
                process.waitForFinished(-1)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            self._finish(str(error))

    def _existing(self):
        try:
            signature = _signature(self.target)
        except FileNotFoundError:
            return None
        return self._probe(self.target, signature)[0]

    def _progress(self):
        while self.process.canReadLine():
            percent = int(self.process.readLine().data())
            if self.task:
                self.task.setProgress(percent)
                if self.task.isCancelled():
                    self.process.kill()
                    break

    def _error(self, error):
        # A crashed or cancelled child will still emit finished.
        if error == QProcess.FailedToStart:
            self._finish(self.process.errorString())

    def _completed(self, code, status):
        if self.task and self.task.isCancelled():
            self._finish("Cancelled")
            return
        try:
            if code or status != QProcess.NormalExit:
                details = bytes(self.process.readAllStandardError()).decode("utf-8", errors="replace")
                raise RuntimeError(details.strip() or self.process.errorString())
            if _signature(self.source) != self.signature:
                raise RuntimeError("Source changed during conversion")
            current = self._existing()
            if current != self.stamp:
                if current != self.previous:
                    raise RuntimeError(f"Output changed during conversion: {self.target}")
                if current is None:
                    self.temp.rename(self.target)  # On Windows, never replaces an existing path.
                else:
                    self.temp.replace(self.target)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            self._finish(str(error))
        else:
            self._finish()

    def close(self):
        self.scheduled.clear()
        self.pending.clear()
        self.auto_color.clear()
        if self.process:
            self.process.blockSignals(True)
            self.process.kill()
            self.process.waitForFinished()
            self._cleanup()

    def _cleanup(self):
        self.task = None
        if self.process:
            self.process.deleteLater()
            self.process = None
        if self.temp:
            try:
                self.temp.unlink(missing_ok=True)
            except OSError as error:
                nuke.warning(f"Cannot remove {self.temp}: {error}")

    def _finish(self, error=None):
        reads = self.pending.pop(self.source)
        cancelled = self.task and self.task.isCancelled()
        self._cleanup()
        if error:
            if not cancelled:
                nuke.error(f"HEVC conversion failed for {self.source}\n{error}")
        else:
            # Share the cached MOV probe with the file-change callback and all waiting Reads.
            try:
                _, matrix, transfer = self._probe(self.target, _signature(self.target))
            except (OSError, subprocess.SubprocessError) as exc:
                nuke.warning(f"Cannot inspect color tags for {self.target}: {exc}")
                matrix = transfer = None
            path = self.target.as_posix()
            for read, original in reads.items():
                try:
                    # The user may have deleted the node or picked another clip.
                    if read["file"].value() != original:
                        continue
                    # fromUserText discovers the clip length but resets existing trims.
                    if any(read[k].value() != read["orig" + k].value() for k in ("first", "last")):
                        read["file"].setValue(path)
                    else:
                        read["file"].fromUserText(path)
                    self._apply_color_settings(read, path, matrix, transfer)
                except ValueError:
                    pass  # Nuke's Python handle outlived its node.
                except RuntimeError as exc:
                    nuke.error(f"Cannot load {self.target}: {exc}")
        if self.pending:
            self._start()
