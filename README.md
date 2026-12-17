# nuke-hevc-reader

Open **H.265 (HEVC)** clips in Nuke's standard `Read` node on Windows x64. The plugin supports MP4, MOV, and M4V files. Nuke continues to use its built-in reader for H.264.

The FFmpeg libraries shipped with Nuke already include an HEVC decoder, even in versions where the standard `Read` node does not support H.265. This plugin makes that capability available directly within Nuke.

Both the custom reader and the ProRes converter use Nuke's bundled FFmpeg libraries. No external FFmpeg installation, additional codec packs, or modifications to the Nuke installation are required.

| Nuke version | How Nuke opens H.265 |
|---|---|
| 15.1, 17.0, 17.1 | The plugin reads the original clip directly. The file path stays unchanged. |
| 16.0 | The plugin creates a ProRes 4444 copy alongside the original and updates the same `Read` node to use the copy. |
| 17.2 and later | The plugin stays inactive. Nuke handles HEVC playback directly. |

## Installation

1. Open **Releases** in this GitHub repository. Download `nuke-hevc-reader-windows-x64.zip` from **Assets** in the latest release.
2. Extract the archive and copy the `nuke-hevc-reader` folder into `%USERPROFILE%\.nuke`.
3. Open or create `%USERPROFILE%\.nuke\init.py` and add the following line.

   ```python
   nuke.pluginAddPath("./nuke-hevc-reader")
   ```

4. Restart Nuke. Drag a clip into the Node Graph, press `R` to browse for a file, or set the file path on an existing `Read` node.

To open a Nuke 15 or 17 script on another computer, install the plugin there and make sure the original clips are accessible.

## Automatic conversion in Nuke 16

For `shot.mp4`, the plugin creates **`shot_converted.mov`** in the same folder and leaves the original intact. Make sure you have write access to that folder and enough free space for ProRes 4444.

- Clips convert one at a time in the background. You can cancel the current conversion in the progress window.
- Nuke may display `unsupported codec` while the `Read` node still points to the original. The error clears when the plugin switches the node to the MOV.
- Pasting a node or opening a script that references an H.265 source also triggers conversion. **Wait for conversion to finish before saving the script.** Once saved, the script can use the MOV without the plugin.
- When you import the source again, the plugin reuses the MOV if the source filename, size, and modification time still match. If the source has changed, the plugin replaces the previous copy only after the new conversion succeeds. If an unrelated file already uses the output name, the plugin reports the conflict and leaves that file intact.

### Color settings

When the plugin switches a `Read` node to a new or cached ProRes file, it checks the MOV's color tags. For Rec.601 SDR footage, it sets **YCbCr Matrix** to **Rec 601**. For HLG footage, it sets **colorspace** to **HybridLogGamma**. The plugin only changes a menu if it is available and still set to its automatic option. It leaves PQ footage unchanged.

You can override either setting in `Read`. If you change clips in the same node, the plugin clears its own previous selection and keeps manual overrides. After you reopen a saved script, Nuke treats the saved selections as explicit settings. Switch them back to **default** before replacing the clip if you want automatic selection again.

## Limitations

- **Audio and alpha.** The plugin reads video only. In Nuke 16, the ProRes 4444 copy contains no audio or alpha channel.
- **Direct playback in Nuke 15 and 17.** The container must report a frame count. Seeking backward can be slow on long clips because the reader decodes from the start of the file.
- **Color levels in Nuke 16.** The converter maps full-range SDR to video levels for ProRes. It skips this adjustment for PQ and HLG footage.

### HDR in Nuke 16.0v7

BT.2020 HDR clips may still differ in color and brightness. The converter preserves the color metadata, but Nuke 16.0v7 uses the Rec.709 matrix and its `YCbCr Matrix` menu has no Rec.2020 option. The automatic HLG setting corrects the transfer curve only. If you open the ProRes file directly, you may need to select `HybridLogGamma` yourself.

In Nuke 18.0v1-Beta.2, the built-in `Read` node correctly identified the matrix and transfer curve for both the original HEVC clips and the converted MOV files.
