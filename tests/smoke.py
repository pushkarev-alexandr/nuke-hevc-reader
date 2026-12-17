"""Run with Nuke -t tests/smoke.py, the plugin loaded and FFmpeg on PATH."""

import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import nuke
import nuke_internal
import nukescripts


HEVC_WIDTH = 320
HEVC_HEIGHT = 180
HEVC_FRAME_COUNT = 48
HEVC_SAMPLE_POINTS = ((235, 132), (37, 34), (137, 87))


def ffmpeg(*args):
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", *args], check=True, stdout=subprocess.PIPE
    ).stdout


def read_sample(read, channel, point, frame):
    x, y = point
    return read.sample(channel, x + 0.5, HEVC_HEIGHT - y - 0.5, frame=frame)


def reference_pixel(reference, point, frame):
    x, y = point
    offset = ((frame - 1) * HEVC_HEIGHT + y) * HEVC_WIDTH + x
    return struct.unpack_from("<HHH", reference, offset * 6)


def check_h264(path):
    read = nuke.nodes.Read()
    read["file"].fromUserText(path.as_posix())
    assert read["file_type"].value() == "mov", read["file_type"].value()
    assert not read.error() and read.lastFrame() == 8
    assert read.sample("red", 45.5, 20.5, frame=1) > 0.5
    nuke.delete(read)


def check_hevc(path):
    read = nuke.nodes.Read(name="HEVC_Source")
    read["file"].fromUserText(path)
    assert read["file"].value() == path, read["file"].value()
    assert read["file_type"].value() == "hevc", read["file_type"].value()
    assert not read.error()
    assert (read.width(), read.height()) == (HEVC_WIDTH, HEVC_HEIGHT)
    assert (read.firstFrame(), read.lastFrame()) == (1, HEVC_FRAME_COUNT)
    assert read.metadata("input/frame_rate") == 24

    reference = ffmpeg(
        "-i", path, "-an",
        "-vf", "scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=neighbor+accurate_rnd,"
               "format=rgb48le",
        "-pix_fmt", "rgb48le", "-threads:v", "1", "-f", "rawvideo", "pipe:1",
    )
    assert len(reference) == HEVC_FRAME_COUNT * HEVC_WIDTH * HEVC_HEIGHT * 6

    # This point changes through the clip, so a reader stuck on frame 1 fails.
    first_point = HEVC_SAMPLE_POINTS[0]
    assert reference_pixel(reference, first_point, 1) != reference_pixel(reference, first_point, HEVC_FRAME_COUNT)

    read["raw"].setValue(True)
    for frame in [*range(1, HEVC_FRAME_COUNT + 1), HEVC_FRAME_COUNT // 2, 2, HEVC_FRAME_COUNT, 1]:
        for point in HEVC_SAMPLE_POINTS:
            expected = reference_pixel(reference, point, frame)
            for channel, value in zip(("red", "green", "blue"), expected):
                actual = read_sample(read, channel, point, frame)
                assert abs(actual - value / 65535) < 0.002, (frame, point, channel, actual, value)
        assert not read.error(), frame

    read["raw"].setValue(False)
    expected_red = reference_pixel(reference, first_point, 1)[0] / 65535
    linear_red = ((expected_red + 0.099) / 1.099) ** (1 / 0.45)
    actual_red = read_sample(read, "red", first_point, 1)
    assert abs(actual_red - linear_red) < 0.002, (actual_red, linear_red)
    return actual_red


def check_read_browser(source, h264):
    existing = {node.name() for node in nuke.allNodes("Read")}
    with patch.object(nuke_internal, "getClipname", return_value=[source, h264.as_posix()]) as picker:
        nukescripts.create_read()
        picker.assert_called_once()
        assert nuke_internal.getClipname is picker

    created = [node for node in nuke.allNodes("Read") if node.name() not in existing]
    assert len(created) == 2
    by_type = {node["file_type"].value(): node for node in created}
    assert set(by_type) == {"hevc", "mov"}, set(by_type)

    hevc = by_type["hevc"]
    assert hevc["file"].value() == source
    assert not hevc.error()
    assert (hevc["first"].value(), hevc["last"].value()) == (1, HEVC_FRAME_COUNT)
    point = HEVC_SAMPLE_POINTS[0]
    assert abs(read_sample(hevc, "red", point, 1) - read_sample(hevc, "red", point, HEVC_FRAME_COUNT)) > 0.01

    avc = by_type["mov"]
    assert not avc.error() and avc.lastFrame() == 8
    for node in created:
        nuke.delete(node)


def check_converted(read, target):
    assert read["file"].value() == target.as_posix(), read["file"].value()
    assert read["file_type"].value() == "mov"
    assert (read.firstFrame(), read.lastFrame()) == (1, HEVC_FRAME_COUNT)
    assert (read.width(), read.height()) == (HEVC_WIDTH, HEVC_HEIGHT)
    assert read.metadata("input/frame_rate") == 24
    point = HEVC_SAMPLE_POINTS[0]
    assert abs(read_sample(read, "red", point, 1) - read_sample(read, "red", point, 48)) > 0.01
    assert not read.error()


def check_full_range(fixture, folder):
    # Retag one frame without changing its samples or requiring an HEVC encoder.
    source = folder / "full.mp4"
    ffmpeg("-i", fixture, "-frames:v", "1", "-c:v", "copy", "-bsf:v",
           "hevc_metadata=video_full_range_flag=1", "-color_range", "pc", str(source))
    read = nuke.nodes.Read()
    read["file"].fromUserText(source.as_posix())
    target = folder / "full_converted.mov"
    assert read["file"].value() == target.as_posix() and not read.error()
    planes = ffmpeg("-i", str(target), "-frames:v", "1", "-pix_fmt", "yuv444p12le",
                    "-f", "rawvideo", "pipe:1")
    # Flat patches in the source, tested in YUV before Nuke's RGB transform.
    for x, y, luma, cb, cr in ((96, 92, 580, 216, 137), (190, 92, 164, 963, 440),
                               (314, 174, 680, 665, 64)):
        expected = (64 + luma * 876 / 1023, 512 + (cb - 512) * 896 / 1023,
                    512 + (cr - 512) * 896 / 1023)
        for plane, value in enumerate(expected):
            offset = ((plane * HEVC_HEIGHT + y) * HEVC_WIDTH + x) * 2
            actual = struct.unpack_from("<H", planes, offset)[0] / 4
            assert abs(actual - value) < 4, (x, y, plane, actual, value)
    nuke.delete(read)


def check_read_color(fixture, folder, h264):
    def tagged(name, matrix, transfer):
        source = folder / f"{name}.mp4"
        ffmpeg("-i", fixture, "-frames:v", "1", "-c:v", "copy", "-bsf:v",
               f"hevc_metadata=matrix_coefficients={matrix}:transfer_characteristics={transfer}",
               "-colorspace", str(matrix), "-color_trc", str(transfer), str(source))
        return source.as_posix()

    sdr = tagged("sdr601", 6, 1)
    hlg = tagged("hlg", 9, 18)
    pq = tagged("pq", 9, 16)
    read = nuke.nodes.Read(name="ColorTest")
    matrix = "mov64_ycbcr_matrix"
    read["file"].fromUserText(sdr)
    assert read[matrix].value() == "Rec 601" and read["colorspace"].getValue() == 0
    read["file"].fromUserText(hlg)
    assert read["colorspace"].value() == "HybridLogGamma" and read[matrix].getValue() == 0
    target = folder / "hlg_converted.mov"
    created = target.stat().st_mtime_ns
    read["file"].fromUserText(pq)
    assert read["colorspace"].getValue() == read[matrix].getValue() == 0
    read["file"].fromUserText(hlg)
    assert read["colorspace"].value() == "HybridLogGamma"
    assert target.stat().st_mtime_ns == created
    read["file"].fromUserText(h264.as_posix())
    assert read["colorspace"].getValue() == 0

    read["file"].fromUserText(sdr)
    read[matrix].setValue("Rec 709")
    read["colorspace"].setValue("sRGB")
    for path in (hlg, sdr):
        read["file"].fromUserText(path)
        assert read[matrix].value() == "Rec 709" and read["colorspace"].value() == "sRGB"

    animated = nuke.nodes.Read(file=sdr)
    animated[matrix].setExpression("2")
    animated["colorspace"].setExpression("0")
    animated["file"].fromUserText(hlg)
    assert animated[matrix].hasExpression() and animated["colorspace"].hasExpression()
    nuke.delete(animated)

    nuke.nodes.Read(name="AutoHLG", file=hlg)
    nuke.nodes.Read(name="Auto601", file=sdr)
    script = (folder / "color.nk").as_posix()
    nuke.scriptSaveAs(script)
    nuke.scriptClear()
    nuke.scriptOpen(script)
    assert nuke.toNode("AutoHLG")["colorspace"].value() == "HybridLogGamma"
    assert nuke.toNode("Auto601")[matrix].value() == "Rec 601"
    assert nuke.toNode("ColorTest")[matrix].value() == "Rec 709"
    nuke.scriptClear()


def check_auto_convert(fixture, h264):
    folder = h264.parent
    # Exercise Windows paths with spaces and a Cyrillic character.
    stem = "Shot \N{CYRILLIC CAPITAL LETTER ZHE} 01"
    source = folder / f"{stem}.mp4"
    target = folder / f"{stem}_converted.mov"
    shutil.copyfile(fixture, source)
    read = nuke.nodes.Read(name="Converted")
    read["file"].fromUserText(source.as_posix())
    check_converted(read, target)
    assert source.read_bytes() == Path(fixture).read_bytes()
    assert not list(folder.glob("*.part"))

    # Check the profile, pixel format and color tags with an independent decoder.
    info = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-i", str(target), "-f", "null", "-"],
        check=True, capture_output=True,
    ).stderr
    for tag in (b"prores (4444)", b"ap4h", b"yuv444p12le", b"bt709"):
        assert tag in info, info

    # Check both edge directions. Each 4:2:0 Cr sample becomes a 2x2 block
    # in 4:4:4. Compare the 12-bit decode to the fixture's 10-bit values.
    planes = ffmpeg("-i", str(target), "-frames:v", "1", "-pix_fmt", "yuv444p12le",
                    "-f", "rawvideo", "pipe:1")
    cr_offset = HEVC_WIDTH * HEVC_HEIGHT * 4  # 16-bit Y and full-width Cb
    for x, y, expected in ((156, 51, 951), (156, 52, 53), (157, 44, 959), (158, 44, 64)):
        for row in (2 * y, 2 * y + 1):
            offset = cr_offset + (row * HEVC_WIDTH + 2 * x) * 2
            for actual in struct.unpack_from("<HH", planes, offset):
                assert abs(actual / 4 - expected) < 16, (x, y, actual, expected)

    created = target.stat().st_mtime_ns
    with patch.object(nuke_internal, "getClipname", return_value=[source.as_posix(), h264.as_posix()]):
        nukescripts.create_read()
    reads = nuke.allNodes("Read")
    assert len(reads) == 3
    assert sum(r["file"].value() == target.as_posix() for r in reads) == 2
    assert sum(r["file"].value() == h264.as_posix() for r in reads) == 1
    assert target.stat().st_mtime_ns == created
    script = (folder / "test.nk").as_posix()
    nuke.scriptSaveAs(script)
    nuke.scriptClear()
    nuke.scriptOpen(script)
    check_converted(nuke.toNode("Converted"), target)
    nuke.scriptClear()

    # A pasted or saved Read may reference the HEVC original and have a custom trim.
    trimmed = folder / "trim.nk"
    trimmed.write_text(
        "Read {\n file {" + source.as_posix() + "}\n first 7\n last 30\n origfirst 1\n origlast 48\n}\n",
        encoding="utf-8",
    )
    nuke.scriptOpen(trimmed.as_posix())
    nuke.nodePaste(trimmed.as_posix())
    assert len(nuke.allNodes("Read")) == 2
    for read in nuke.allNodes("Read"):
        assert read["file"].value() == target.as_posix() and not read.error()
        assert (read["first"].value(), read["last"].value()) == (7, 30)
    nuke.scriptClear()

    # Modifying the original invalidates the MOV, but importing an unrelated
    # file with the same stem must never overwrite it.
    os.utime(source, (source.stat().st_atime, source.stat().st_mtime + 10))
    read = nuke.createNode("Read", "file {" + source.as_posix() + "}", inpanel=False)
    check_converted(read, target)
    assert target.stat().st_mtime_ns != created
    check_converted(nuke.nodes.Read(file=source.as_posix()), target)
    check_h264(h264)
    other = source.with_suffix(".m4v")
    shutil.copyfile(source, other)
    original = target.read_bytes()
    with patch.object(nuke, "error") as report:
        conflict = nuke.nodes.Read(file=other.as_posix())
        assert report.called
        assert conflict["file"].value() == other.as_posix()
    assert target.read_bytes() == original
    assert not list(folder.glob("*.part"))
    nuke.scriptClear()

    # Emulate GUI callbacks while pumping Qt events in terminal Nuke.
    from PySide6.QtCore import QCoreApplication
    import time

    with patch.object(nuke, "GUI", True):
        read = nuke.nodes.Read(file=source.as_posix())
        assert read["file"].value() == source.as_posix()  # Even a cache hit is deferred.
        QCoreApplication.processEvents()
        check_converted(read, target)
        changed = nuke.nodes.Read(file=source.as_posix())
        changed["file"].setValue(h264.as_posix())
        nuke.delete(nuke.nodes.Read(file=source.as_posix()))
        QCoreApplication.processEvents()
        assert changed["file"].value() == h264.as_posix()
    nuke.scriptClear()

    # A failed or cancelled transcode must leave the previous complete MOV intact.
    os.utime(source, (source.stat().st_atime, source.stat().st_mtime + 10))
    with patch.object(nuke, "GUI", True), patch.object(nuke, "ProgressTask") as progress:
        progress.return_value.isCancelled.return_value = True
        read = nuke.nodes.Read(file=source.as_posix())
        QCoreApplication.processEvents()
        deadline = time.monotonic() + 10
        while list(folder.glob("*.part")) and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
        assert progress.return_value.setProgress.called
        assert read["file"].value() == source.as_posix()
    assert not list(folder.glob("*.part"))
    assert target.read_bytes() == original
    nuke.scriptClear()
    check_full_range(fixture, folder)
    check_read_color(fixture, folder, h264)
    print("HEVC conversion passed: ProRes 4444, 12-bit decode, Rec.709, Full Range, Rec.601, HLG, PQ, manual overrides, Read, browser, timer, reload, reuse, cancellation and collision.")


def main():
    source = (Path(__file__).resolve().parent / "fixtures" / "hevc-main10.mp4").as_posix()
    with tempfile.TemporaryDirectory(prefix="nuke-hevc-test-", ignore_cleanup_errors=True) as directory:
        h264 = Path(directory) / "h264.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=96x64:rate=24", "-frames:v", "8",
               "-c:v", "libx264", str(h264))
        check_h264(h264)
        if nuke.NUKE_VERSION_MAJOR == 16:
            check_auto_convert(source, h264)
            return
        check_read_browser(source, h264)
        first_frame_sample = check_hevc(source)

        # Switching readers must not write the internal hevc: prefix into the node.
        read = nuke.toNode("HEVC_Source")
        read["file"].fromUserText(h264.as_posix())
        assert read["file"].value() == h264.as_posix()
        assert read["file_type"].value() == "mov" and read.lastFrame() == 8
        assert not read.error()
        read["file"].fromUserText(source)
        assert read["file"].value() == source, read["file"].value()
        assert read["file_type"].value() == "hevc" and read.lastFrame() == HEVC_FRAME_COUNT
        assert not read.error()

        script = (Path(directory) / "hevc.nk").as_posix()
        nuke.scriptSaveAs(script)
        assert b"hevc:" not in Path(script).read_bytes()
        nuke.scriptClear()
        nuke.scriptOpen(script)
        reopened = nuke.toNode("HEVC_Source")
        assert reopened["file"].value() == source
        reopened_red = read_sample(reopened, "red", HEVC_SAMPLE_POINTS[0], 1)
        assert abs(reopened_red - first_frame_sample) < 1e-5
        assert not reopened.error()
        nuke.scriptClear()

    print(f"HEVC smoke test passed: {HEVC_FRAME_COUNT} frames, RGB reference, out-of-order reads, codec switching, original paths, Read browser and script reload.")


main()
