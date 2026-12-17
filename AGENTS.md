# Working on nuke-hevc-reader

This is a Nuke plugin for Windows x64. Keep all project documentation, code comments, and messages in English. Keep [README.md](README.md) focused on installation, usage, and limitations. Use the standard `Read` interface without adding menus, tabs, or switches.

- Create commits only when the user requests them.
- Launch Nuke with an empty `NUKE_PATH` to avoid loading studio plugins from the network drive. Load the plugin through a temporary user profile for testing.

## How imports work

`init.py` calls `nuke_hevc.install()`. The Nuke `major.minor` version determines the binary path. Keep H.264 playback on Nuke's built-in reader.

### Nuke 15.1, 17.0, and 17.1

- [nuke_hevc.py](nuke_hevc.py) loads `hevcReader.dll` and registers only `filenameFilter`. The exported function `nuke_hevc_can_read` checks the codec in the container metadata without decoding frames.
- Keep the `hevc:` prefix internal. [HevcReader.cpp](src/HevcReader.cpp) strips it before opening the file. Never write it into `Read.file` or a saved `.nk` script. Previous `knobChanged` and `onScriptLoad` handlers could persist the prefix when switching codecs.

### Nuke 16.0

- Build only `hevcConverter.exe`. Load [hevc_convert.py](hevc_convert.py) and its PySide6 dependency only for Nuke 16. Run both `--probe` and conversion with the Nuke installation's `plugins` directory as the working directory so Windows can find the FFmpeg DLLs.
- In **16.0v7**, creating a `Read` node with `R` calls `filenameFilter`, but Nuke opens the original path. This also happened without the plugin in the GUI and in terminal mode (`-t`) with H.264 in MP4 and MOV, plus PNG, EXR, JPEG, TIFF, and DPX images. Path substitution worked in 15.1v10, 17.0v2, and 17.1v2. Other 16.x builds remain untested.
- Keep both `onCreate` and `knobChanged`. The initial file assignment through `R` skips `knobChanged`, while `nuke.nodes.Read(file=...)` may trigger `onCreate` before the path is set. In the GUI, `QTimer.singleShot(0, ...)` groups repeated events for each node and defers updates until validation finishes, even for cached MOV files. Terminal mode runs synchronously.
- Share one conversion across all nodes waiting for the same source. Before updating a node, check that it still exists and its path is unchanged. Use `fromUserText` to detect clip length and `setValue` to preserve an existing trim.
- Protect unrelated MOV files from overwrites. The MOV `comment` contains a hash of the source filename including its extension, plus the source size and modification time. Write to a temporary `.part` file first. When a script closes, stop the process, clear the queues, and remove the temporary file.

### Decoding and color

- Both binaries use [HevcDecoder.h](src/HevcDecoder.h). Numeric enum values in Foundry's FFmpeg builds can differ from the public headers. Use names to identify codecs and select output pixel formats.
- The reader and [converter](src/HevcConverter.cpp) use `SWS_POINT | SWS_ACCURATE_RND` to preserve sharp color edges. The converter sends `yuv444p10le` to `prores_ks` with the 4444 profile.
- Keep the explicit level conversion for full-range SDR YUV. In 16.0v7, setting the range after `sws_getContext` can leave 10-bit YUV levels unchanged. Skip this step for limited-range, PQ, and HLG footage.

## Build

Use CMake 3.24 or later, the matching Nuke NDK, and Visual Studio with C++ tools. Run [scripts/build.ps1](scripts/build.ps1) from the repository root in PowerShell. For each supported branch, the script selects the highest stable `v` number under `%ProgramFiles%` with a `cmake/NukeConfig.cmake` file. Each branch has its own build directory.

The default build skips missing branches with a warning and fails if none are available. An explicit branch or exact version must be installed with its SDK. Prerelease builds are excluded.

| Tested Nuke version | Visual Studio | FFmpeg headers | Output in `plugins/<major.minor>/` |
|---|---|---|---|
| 15.1v10 | 2019 | 4.2 | `hevcReader.dll` |
| 16.0v7 | 2022 | 6.1.1 | `hevcConverter.exe` |
| 17.0v2, 17.1v2 | 2022 | 6.1.1 | `hevcReader.dll` |

```powershell
# Build all installed supported branches
.\scripts\build.ps1

# Build just one version by branch or full version
.\scripts\build.ps1 -Version 17.1
.\scripts\build.ps1 -Version 17.1v2
```

[CMakeLists.txt](CMakeLists.txt) detects FFmpeg DLL names from the dependencies of Nuke's `movReader.dll` and generates import libraries. CMake downloads the FFmpeg source archive for the headers and verifies its SHA-256 checksum. To use local headers, pass `-DNUKEHEVC_FFMPEG_HEADERS=...`.

## Testing and releases

[tests/smoke.py](tests/smoke.py) requires `ffmpeg.exe` on `PATH` with `libx264` and `hevc_metadata`. Keep the [48-frame HEVC Main 10 Rec.709 fixture](tests/fixtures/hevc-main10.mp4) in the repository.

Run tests in a separate PowerShell session. Adjust the example versions below to match the installations selected by the build script. To test a release archive, set `HEVC_TEST_PLUGIN` to the extracted folder containing `init.py`.

```powershell
$env:NUKE_PATH = ''
$env:NO_USER_PLUGINS = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:HEVC_TEST_PLUGIN = (Get-Location).Path
$profileDir = Join-Path $env:TEMP ("nuke-hevc-" + [guid]::NewGuid().ToString('N'))
$env:HOME = $env:USERPROFILE = $profileDir
New-Item -ItemType Directory -Path "$profileDir\.nuke" | Out-Null
'import os, nuke, pathlib; nuke.pluginAddPath(pathlib.Path(os.environ["HEVC_TEST_PLUGIN"]).as_posix())' |
    Set-Content -LiteralPath "$profileDir\.nuke\init.py" -Encoding ascii
foreach ($target in '15.1v10', '16.0v7', '17.0v2', '17.1v2') {
    $branch = $target.Split('v')[0]
    & "$env:ProgramFiles\Nuke$target\Nuke$branch.exe" -t tests/smoke.py
    if ($LASTEXITCODE) { throw "Smoke test failed for Nuke $target" }
}
```

- The smoke test checks RGB values, seeking, codec switching, and saved paths for the DLL reader. In Nuke 16, it checks ProRes 4444, full-range conversion, reuse, filename conflicts, cancellation, and trim preservation. A temporary `unsupported codec` error is expected in Nuke 16 until the MOV loads.
- After changing import behavior, test `R`, dragging files into the Node Graph, changing a file path, pasting nodes, and opening a script in the GUI. For Nuke 16, use a copy of the fixture in a temporary folder because the converter writes the MOV next to it.
- Run `.\scripts\package-release.ps1` to package a release. Extract `dist/nuke-hevc-reader-windows-x64.zip` and check that `nuke-hevc-reader` contains `LICENSE`, the three Python files and all four binaries listed above. The script packages only the branches present in `plugins`.
