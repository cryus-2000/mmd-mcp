# mmd-mcp — drive MikuMikuDance in the background

[中文说明](README_zh.md)

MikuMikuDance (MMD) has no API, so automating it usually means screen-driving tools that take
over your mouse and keyboard. **mmd-mcp** is an [MCP](https://modelcontextprotocol.io) server that
controls a real MMD 9.32 x64 (optionally with MikuMikuEffect / ray-mmd) by sending Windows
messages to its window and dialogs instead, so an AI agent (or a Python script) can load models,
motions, cameras, music and effects and export video while you keep using your PC.

- no synthesized mouse/keyboard input, never takes focus, no Windows "ding";
- MMD and every dialog it opens are parked off-screen the moment they appear;
- several independent MMD instances can run side by side (one per agent);
- renders queue machine-wide so two MMD renders never fight over the GPU;
- long renders are split automatically with physics warm-up, encoded and joined with audio.

Windows only. **Nothing from MMD, MME, ray-mmd, ffmpeg or any model/motion/music is included** —
see [Credits and third-party software](#credits-and-third-party-software).

## Setup
1. Download MikuMikuDance (x64) and copy `MikuMikuDance.exe` + its `Data` folder into `./MMD/`.
   Use a separate copy just for automation, not the MMD you use by hand.
   For effects, add MME's `d3d9.dll`, `MMEffect.dll`, `MMHack.dll` to the same folder.
2. Python 3.11+: `uv venv && uv pip install -e .` (or `pip install mcp pywin32 psutil`).
3. Install ffmpeg (for mp4 output).
4. Register the server, e.g. with Claude Code:
   ```
   claude mcp add -s user mmd -e MMD_FFMPEG=C:\path\to\ffmpeg.exe -- C:\path\to\.venv\Scripts\python.exe C:\path\to\mmd-mcp\server.py
   ```

| Environment variable | Default | Meaning |
|---|---|---|
| `MMD_EXE` | `./MMD/MikuMikuDance.exe` | MMD to control (also the template for named instances) |
| `MMD_FFMPEG` | `ffmpeg` on PATH | used for mp4 encoding, previews and audio conversion |
| `MMD_VCODEC` | `h264_nvenc` | ffmpeg encoder; use `libx264` without an NVIDIA GPU |
| `MMD_RAY_DIR` | `<MMD folder>/UserFile/ray-mmd` | ray-mmd folder for `mmd_setup_ray` |

## Tools and a typical flow
1. `mmd_start(instance="a")` – each instance name gets its own MMD copy under `instances/`.
   Calling it again re-attaches (MMD survives server restarts).
2. `mmd_new`, `mmd_load_model`, `mmd_load_motion(target="<model>")`, `mmd_load_motion(target="camera")`,
   `mmd_load_audio` (non-WAV is converted), `mmd_load_accessory`, `mmd_load_pose`.
3. `mmd_inspect(vmd, model_path=pmx)` – motion length, and morphs/bones the motion drives that the
   model lacks (expressions that would silently not play). `mmd_inspect(pmx)` lists material indices.
4. `mmd_set_output_size(1080, 1920)`, `mmd_view("axis", false)`, `mmd_set_physics(...)`, `mmd_set_frame`.
5. Effects (MME): save the project under an **ASCII-only path** (MME can't read an .emm elsewhere), then
   `mmd_setup_ray(pmm, sky="Sky Night")` or `mmd_set_effects([...])`; `mmd_effects()` shows the mapping.
   Per material: `{"object": "<model>", "tab": "MaterialMap", "subset": 10, "fx": "...\\material_skin.fx"}`.
6. `mmd_preview(frame)` returns the rendered frame as an image.
7. `mmd_render_video("...\\out.mp4", audio_path=wav)` → job id; then `mmd_job(id, wait_seconds=600)`.
   Raw AVI is split into segments under `max_avi_gb`; each segment starts 60 frames early so physics
   is continuous, and the warm-up frames are cut before the parts are joined.
8. `mmd_credits("...\\credits.md")` – credits draft from everything loaded, with model author comments
   and the readme/terms files found next to each asset.

Escape hatches for anything not wrapped: `mmd_menu_list`, `mmd_menu_command`, `mmd_dialog`
(read, fill and press any open dialog).

## As a Python library
```python
from mmdctl import MMD
m = MMD(r"C:\mmd-mcp\MMD\MikuMikuDance.exe"); m.start()
m.button("model_load", r"C:\...\model.pmx")
m.select_target("model"); m.menu("load_motion", r"C:\...\dance.vmd")
m.set_frame(120); m.render_picture(r"C:\out\f120.png")
m.render_avi(r"C:\out\clip.avi", 0, 300, fps=30)
```
`emm.py` reads/writes MME `.emm` files; `mmdfiles.py` reads VMD/PMX names and frame ranges.

## How it works / lessons
- Menu items are `WM_COMMAND` ids (identical in the English and Japanese UI); file dialogs are filled
  with `WM_SETTEXT` and confirmed with `BN_CLICKED`; simple OK/Yes pop-ups are answered and reported.
- A WinEvent hook moves each new MMD window off-screen before it is drawn.
- MMD is launched through WMI so it is not in the server's job object.
- Never *post* `VK_RETURN`/`WM_CHAR` to MMD: TranslateMessage turns it into a `'\r'` that the edit
  control answers with the Windows "ding". `set_frame` uses `SendMessage(WM_KEYDOWN)` instead.
- MME writes `<project>.emm` on save and reads it on open; effect changes = edit the .emm, then reopen.
- Not supported: timeline/keyframe editing (generate VMDs elsewhere and load them).

Dev helpers: `test_client.py steps.json` drives the server over stdio like an MCP client
(see `examples/`); `soundwatch.py` prints Windows system-sound events.

## Credits and third-party software
This repository contains only its own code. You need to obtain these yourself and follow their terms:

| Software | Author | Used for | Notes |
|---|---|---|---|
| MikuMikuDance 9.32 x64 | 樋口優 (Yu Higuchi) | the program being controlled | not redistributed; download from the official site |
| MikuMikuEffect (MME) x64 0.37 | 舞力介入P | effect support (optional) | not redistributed |
| ray-mmd 1.5.x | Rui ([ray-cast/ray-mmd](https://github.com/ray-cast/ray-mmd), MIT) | `mmd_setup_ray` (optional) | not redistributed |
| FFmpeg | FFmpeg developers (LGPL/GPL) | mp4 encoding, previews | not redistributed; use your own build |

Python dependencies: [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (MIT),
pywin32 (PSF), psutil (BSD-3-Clause); optional for `soundwatch.py`: pycaw (MIT), comtypes (MIT).

Models, motions, cameras and music you load are not part of this project. Check each one's terms
(many forbid redistribution or certain uses) and credit them in your videos — `mmd_credits` helps
you collect the list.

## License
MIT (see [LICENSE](LICENSE)). It covers this code only, not MMD, MME, ray-mmd, FFmpeg or any assets.
