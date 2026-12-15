"""MCP server: drive MikuMikuDance in the background (no screen takeover).

Run:  python server.py   (stdio MCP server, Windows only)
Env:  MMD_EXE      MikuMikuDance.exe to control (default: ./MMD/MikuMikuDance.exe next to this file)
      MMD_FFMPEG   ffmpeg.exe used to turn AVI into mp4 (default: ffmpeg on PATH)
      MMD_VCODEC   ffmpeg video encoder (default h264_nvenc; e.g. libx264 without an NVIDIA GPU)
      MMD_RAY_DIR  ray-mmd folder (default: <MMD folder>/UserFile/ray-mmd)
"""
import ctypes, json, os, subprocess, sys, threading, time, traceback, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import win32con, win32gui
from mcp.server.mcpserver import MCPServer as FastMCP, Image
import mmdctl
from mmdctl import CMD, CTL, MMD, MMDError, SCREEN, PHYSICS

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.environ.get("MMD_EXE", os.path.join(HERE, "MMD", "MikuMikuDance.exe"))
import shutil as _sh
FFMPEG = os.environ.get("MMD_FFMPEG") or _sh.which("ffmpeg") or "ffmpeg"
VCODEC = os.environ.get("MMD_VCODEC", "h264_nvenc")
OUT = os.path.join(HERE, "out")
os.makedirs(OUT, exist_ok=True)

mcp = FastMCP("mmd", instructions=(
    "Controls a MikuMikuDance instance hidden off-screen via window messages; it never "
    "moves the user's mouse or takes focus. Typical flow: mmd_start -> mmd_new -> "
    "mmd_load_model -> mmd_load_motion(target=model) -> mmd_load_motion(target='camera') -> "
    "mmd_load_audio -> mmd_set_output_size -> mmd_preview(frame) -> mmd_render_video. "
    "All paths must be absolute Windows paths. Renders run as background jobs: poll mmd_job."))

mmd = MMD(EXE)

import functools
from mcp.server.mcpserver.exceptions import ToolError


def tool(f):
    """Register a tool; any failure comes back to the model as readable text."""
    @functools.wraps(f)
    def w(*a, **k):
        try:
            return f(*a, **k)
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"{type(e).__name__}: {e}") from e
    return mcp.tool()(w)
jobs = {}


def _ok(**kw):
    return json.dumps(kw, ensure_ascii=False, indent=1)


def _busy():
    for j in jobs.values():
        if j["status"] == "running":
            raise MMDError(f"a render job is running ({j['id']}); wait for it or check mmd_job")


def _abs(path, must_exist=True):
    p = os.path.abspath(os.path.expanduser(path))
    if must_exist and not os.path.exists(p):
        raise MMDError(f"file not found: {p}")
    return p


@tool
def mmd_start(instance: str = "", attach_pid: int = 0) -> str:
    """Start (or re-attach to) a hidden off-screen MMD. instance = a short ASCII name: each name gets
    its own private MMD copy (instances\\<name> next to this server, MME included), so several
    Claude threads can each drive their own MMD without touching each other. Empty = the default
    copy. attach_pid attaches to an MMD already running (it will be moved off-screen)."""
    global mmd
    exe = EXE
    if instance:
        if not instance.isascii() or not instance.replace("_", "").replace("-", "").isalnum():
            raise MMDError("instance must be ASCII letters/digits/-/_")
        exe = _instance_exe(instance)
    if mmd.exe != exe:
        if mmd.alive() and any(j["status"] == "running" for j in jobs.values()):
            raise MMDError("a render job is running on the current instance")
        mmd = MMD(exe)
    if attach_pid:
        mmd.attach(attach_pid)
    elif not mmd.alive():
        import psutil
        mine = [p.pid for p in psutil.process_iter(['exe']) if (p.info['exe'] or '').lower() == exe.lower()]
        if mine:  # reuse the instance left by a previous server run
            mmd.attach(mine[0])
        else:
            mmd.start()
    return _ok(pid=mmd.pid, exe=exe, state=mmd.state())


def _instance_exe(name):
    import shutil
    d = os.path.join(HERE, "instances", name)
    exe = os.path.join(d, "MikuMikuDance.exe")
    if not os.path.exists(exe):
        src = os.path.dirname(EXE)
        os.makedirs(d, exist_ok=True)
        for f in os.listdir(src):
            s = os.path.join(src, f)
            if os.path.isfile(s):
                shutil.copy2(s, d)
        shutil.copytree(os.path.join(src, "Data"), os.path.join(d, "Data"), dirs_exist_ok=True)
    return exe

@tool
def mmd_stop() -> str:
    """Close the MMD instance this server started (unsaved changes are lost)."""
    _busy()
    mmd.quit()
    return _ok(stopped=True)


@tool
def mmd_status() -> str:
    """Current project title, loaded models/accessories, selected target, frame, open dialogs, jobs."""
    st = mmd.state() if mmd.alive() else dict(running=False)
    st["jobs"] = {k: {x: v[x] for x in ("status", "stage", "progress", "error") if x in v} for k, v in jobs.items()}
    return _ok(**st)


@tool
def mmd_new() -> str:
    """Start an empty project (discards the current one)."""
    _busy()
    return _ok(messages=mmd.menu("new"), state=mmd.state())


@tool
def mmd_open_project(pmm_path: str) -> str:
    """Open a .pmm project file."""
    _busy()
    return _ok(messages=mmd.menu("open", _abs(pmm_path)), state=mmd.state())


@tool
def mmd_save_project(pmm_path: str) -> str:
    """Save the project as a .pmm file (overwrites)."""
    _busy()
    p = _abs(pmm_path, False)
    if os.path.exists(p):  # avoid the overwrite prompt (a task dialog we cannot click)
        os.remove(p)
    return _ok(messages=mmd.menu("save_as", p), state=mmd.state())


@tool
def mmd_load_model(pmx_path: str) -> str:
    """Load a .pmx/.pmd model. It becomes the selected target."""
    _busy()
    _track("model", _abs(pmx_path))
    return _ok(messages=mmd.button("model_load", _abs(pmx_path)), state=mmd.state())


@tool
def mmd_load_motion(vmd_path: str, target: str = "") -> str:
    """Load a .vmd. target = model name (substring ok) for dance/facial motion, or 'camera'
    for camera/light motion. Empty target = currently selected one. Loaded at frame 0."""
    _busy()
    if target:
        mmd.select_target(target)
    mmd.set_frame(0)
    _track("camera" if (target or "").lower() == "camera" else "motion", _abs(vmd_path))
    return _ok(target=mmd.state()["selected"], messages=mmd.menu("load_motion", _abs(vmd_path)))


@tool
def mmd_load_pose(vpd_path: str, target: str = "") -> str:
    """Apply a .vpd pose to a model at the current frame."""
    _busy()
    if target:
        mmd.select_target(target)
    return _ok(messages=mmd.menu("load_pose", _abs(vpd_path)))


@tool
def mmd_load_audio(wav_path: str) -> str:
    """Load a .wav as the project's music (MMD only accepts WAV)."""
    _busy()
    p = _abs(wav_path)
    if not p.lower().endswith(".wav"):
        wav = os.path.join(OUT, os.path.splitext(os.path.basename(p))[0] + ".wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", p, "-ar", "44100", "-ac", "2", wav], check=True)
        p = wav
    _track("music", _abs(wav_path))
    return _ok(wav=p, messages=mmd.menu("load_wav", p))


@tool
def mmd_load_accessory(path: str) -> str:
    """Load an accessory (.x / .vac), e.g. a stage."""
    _busy()
    _track("accessory", _abs(path))
    return _ok(messages=mmd.button("acc_load", _abs(path)), state=mmd.state())


@tool
def mmd_set_output_size(width: int, height: int) -> str:
    """Set the render/screen size in pixels (e.g. 1080x1920 for vertical video)."""
    _busy()
    msgs = mmd.fill_dialog(CMD["screen_size"], {SCREEN["width"]: width, SCREEN["height"]: height})
    return _ok(size=mmd.read_dialog(CMD["screen_size"]), messages=msgs)


@tool
def mmd_set_physics(mode: str) -> str:
    """Physics mode: 'onoff' (default MMD mode), 'anytime', 'trace', or 'none'."""
    _busy()
    return _ok(messages=mmd.menu(PHYSICS[mode]))


@tool
def mmd_toggle_view(option: str) -> str:
    """Toggle a View/Background menu option: axis, ground_shadow, self_shadow, antialias,
    info_display, black_bg, show_bg_image, show_bg_avi. (Toggles; check mmd_preview after.)"""
    _busy()
    return _ok(messages=mmd.menu(option))


@tool
def mmd_set_frame(frame: int) -> str:
    """Move the timeline to a frame."""
    _busy()
    mmd.set_frame(frame)
    return _ok(frame=mmd.state()["frame"])


@tool
def mmd_preview(frame: int = -1, max_width: int = 720) -> Image:
    """Render one frame to PNG and return it as an image (frame -1 = current)."""
    _busy()
    if frame >= 0:
        mmd.set_frame(frame)
    p = os.path.join(OUT, f"preview_{uuid.uuid4().hex[:6]}.png")
    mmd.render_picture(p)
    small = p[:-4] + "_s.jpg"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", p, "-vf", f"scale='min({max_width},iw)':-2",
                    "-q:v", "3", small], check=True)
    data = open(small, "rb").read()
    os.remove(small)
    return Image(data=data, format="jpeg")


@tool
def mmd_render_picture(png_path: str, frame: int = -1) -> str:
    """Render one full-size frame to an image file (.png/.bmp/.jpg)."""
    _busy()
    if frame >= 0:
        mmd.set_frame(frame)
    p = _abs(png_path, False)
    return _ok(path=p, messages=mmd.render_picture(p))


def _vopts(cq):
    if VCODEC == "h264_nvenc":
        return ["-c:v", VCODEC, "-preset", "p7", "-rc", "vbr", "-cq", str(cq), "-b:v", "0"]
    if VCODEC in ("libx264", "libx265"):
        return ["-c:v", VCODEC, "-preset", "slow", "-crf", str(cq)]
    return ["-c:v", VCODEC, "-q:v", "2"]


def _encode(src, dst, cq, skip=0, fps=30):
    vf = f"trim=start_frame={skip},setpts=N/({fps}*TB)" if skip else f"setpts=N/({fps}*TB)"
    cmd = [FFMPEG, "-v", "error", "-y", "-i", src, "-vf", vf, *_vopts(cq), "-pix_fmt", "yuv420p", "-r", str(fps), "-video_track_timescale", str(fps * 1000), "-an", dst]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode:
        raise MMDError("ffmpeg failed: " + p.stderr[-800:])


def _render_job(job):
    try:
        def prog(fr, size):
            job["progress"] = f"{fr}, {size/1e6:.0f} MB" if isinstance(fr, str) and not fr.isdigit() else f"{size/1e6:.0f} MB written"
        segs = job["segments"]
        parts = []
        for i, (rs, s, e) in enumerate(segs):
            job["stage"] = f"rendering avi {i+1}/{len(segs)} (frames {s}-{e})"
            avi = job["avi"] if len(segs) == 1 else f"{os.path.splitext(job['avi'])[0]}_part{i:02d}.avi"
            r = mmd.render_avi(avi, rs, e, job["fps"], job["codec"], progress=prog)
            job.setdefault("avi_results", []).append(r)
            if job["mp4"]:
                job["stage"] = f"encoding {i+1}/{len(segs)}"
                part = f"{os.path.splitext(job['mp4'])[0]}_part{i:02d}.mp4"
                _encode(avi, part, job["cq"], skip=s - rs, fps=job["fps"])
                parts.append(part)
                if not job["keep_avi"]:
                    os.remove(avi)
        if job["mp4"]:
            job["stage"] = "joining + audio"
            lst = os.path.splitext(job["mp4"])[0] + "_parts.txt"
            open(lst, "w", encoding="utf-8").write("".join(f"file '{p}'\n" for p in parts))
            cmd = [FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst]
            if job["audio"]:
                cmd += ["-ss", f"{job['start'] / job['fps']:.3f}", "-i", job["audio"], "-map", "0:v", "-map", "1:a",
                        "-c:a", "aac", "-b:a", "192k", "-shortest"]
            cmd += ["-c:v", "copy", "-movflags", "+faststart", job["mp4"]]
            p = subprocess.run(cmd, capture_output=True, text=True)
            if p.returncode:
                raise MMDError("ffmpeg join failed: " + p.stderr[-800:])
            for p_ in parts + [lst]:
                os.remove(p_)
        job["status"] = "done"
        job["stage"] = "done"
    except Exception as e:
        job["status"] = "error"
        job["error"] = f"{e}\n{traceback.format_exc()[-1500:]}"
    job["seconds"] = round(time.time() - job["t0"], 1)


@tool
def mmd_render_video(out_path: str, start: int = 0, end: int = -1, fps: int = 30,
                     audio_path: str = "", codec: str = "", keep_avi: bool = False, quality_cq: int = 18,
                     max_avi_gb: float = 3.5, segment_warmup: int = 60) -> str:
    """Render frames start..end (end -1 = last keyframe) and produce out_path.
    .mp4 out_path: the AVI is encoded with NVENC H.264, audio_path muxed (offset by start), AVI deleted.
    Long/large renders are split automatically so no raw AVI exceeds max_avi_gb: each segment starts
    segment_warmup frames early (physics settles) and the warm-up frames are cut before joining.
    codec picks an MMD compressor by name (default AVI Raw). Renders from different threads queue
    (one MMD render on the GPU at a time). Returns a job id at once; poll mmd_job(job_id)."""
    _busy()
    mmd.need()
    out = _abs(out_path, False)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if end < 0:
        end = _last_frame()
    mp4 = out if out.lower().endswith(".mp4") else ""
    avi = (os.path.splitext(out)[0] + ".avi") if mp4 else out
    size = mmd.read_dialog(CMD["screen_size"])
    w, h = int(size[SCREEN["width"]]), int(size[SCREEN["height"]])
    per_frame = w * h * 4 + 32
    total = (end - start + 1) * per_frame
    seg_len = max(60, int(max_avi_gb * 1e9 / per_frame) - segment_warmup) if mp4 and not codec else end - start + 1
    segments, s = [], start
    while s <= end:
        e = min(end, s + seg_len - 1)
        segments.append((max(start if s == start else 0, s - (segment_warmup if s > start else 0)), s, e))
        s = e + 1
    import shutil
    free = shutil.disk_usage(os.path.dirname(out)).free
    need = (min(seg_len, end - start + 1) + segment_warmup) * per_frame if not codec else 0
    if need > free * 0.9:
        raise MMDError(f"not enough disk space for the raw AVI ({need/1e9:.1f} GB needed, {free/1e9:.1f} GB free)")
    job = dict(id=uuid.uuid4().hex[:8], status="running", stage="queued", progress="", t0=time.time(),
               start=start, end=end, fps=fps, codec=codec or None, avi=avi, mp4=mp4, segments=segments,
               audio=_abs(audio_path) if audio_path else "", keep_avi=keep_avi, cq=quality_cq)
    jobs[job["id"]] = job
    threading.Thread(target=_render_job, args=(job,), daemon=True).start()
    return _ok(job_id=job["id"], frames=[start, end], size=f"{w}x{h}",
               raw_total_gb=round(total / 1e9, 1), segments=segments, mp4=mp4 or None, avi=avi)

def _last_frame():
    st = mmd.state()
    # the AVI dialog pre-fills the last keyframe; read it without rendering
    before = set(mmd.dialogs())
    win32gui.PostMessage(mmd.main, win32con.WM_COMMAND, CMD["render_avi"], 0)
    dlg = mmd.wait_new_dialog(before, 10, mmdctl.is_file_dialog)
    tmp = os.path.join(OUT, "_probe.avi")
    mmd.fill_file_dialog(dlg, tmp)
    avi = mmd.wait_new_dialog(before | {dlg}, 10, lambda h: not mmdctl.is_file_dialog(h))
    end = int(mmdctl.ctrl_text(mmdctl.dlg_item(avi, mmdctl.AVI["end"])).strip() or 0)
    mmd.press(avi, 2)
    mmd.wait_idle(0.3, 10)
    return end


@tool
def mmd_job(job_id: str, wait_seconds: int = 0) -> str:
    """Status of a render job; optionally wait up to wait_seconds (max 600) for it to finish."""
    job = jobs.get(job_id)
    if not job:
        raise MMDError(f"no such job; jobs: {list(jobs)}")
    t0 = time.time()
    while job["status"] == "running" and time.time() - t0 < min(wait_seconds, 600):
        time.sleep(1)
    return _ok(**{k: v for k, v in job.items() if k != "t0"}, elapsed=round(time.time() - job["t0"], 1))


# ---------------- MME effects ----------------
import emm as emmlib
MMD_DIR = os.path.dirname(EXE)


def _current_pmm():
    t = mmd.state()["title"]
    if "[" in t and t.endswith("]"):
        return t[t.index("[") + 1:-1]
    return ""


def _save_with_emm(pmm):
    """Save the project and wait for MME to write the matching .emm."""
    if any(ord(ch) > 127 for ch in pmm):
        raise MMDError(f"MME cannot read/write an .emm under a non-ASCII path: {pmm}. "
                       "Save the project under an ASCII path such as C:\\mmd\\render\\<name>.pmm")
    t0 = time.time()
    if os.path.exists(pmm):
        os.remove(pmm)
    mmd.menu("save_as", pmm)
    e = emmlib.emm_path(pmm)
    while time.time() - t0 < 20:
        if os.path.exists(e) and os.path.getmtime(e) >= t0 - 1:
            time.sleep(0.3)
            return e
        time.sleep(0.2)
    raise MMDError(f"MME did not write {e}; is MME installed next to {EXE}?")


def _fx_rel(fx):
    """Store fx paths the way MME does when possible (relative to the MMD folder)."""
    if fx.lower() in ("none", "hide", ""):
        return "none"
    p = os.path.abspath(fx)
    if not os.path.exists(p):
        raise MMDError(f"effect file not found: {p}")
    return p


@tool
def mmd_effects(pmm_path: str = "") -> str:
    """Show the MME effect mapping (.emm) of a project: objects (Pmd1/Acs2...) and, per tab
    (Main, MaterialMap, EnvLightMap, ...), which .fx each object uses. Default = current project."""
    pmm = _abs(pmm_path) if pmm_path else _current_pmm()
    if not pmm:
        raise MMDError("project not saved yet: call mmd_save_project first")
    e = emmlib.emm_path(pmm)
    if not os.path.exists(e):
        raise MMDError(f"no {e}: MME writes it when the project is saved (is MME installed?)")
    return _ok(emm=e, **emmlib.summary(emmlib.load(e)))


@tool
def mmd_set_effects(assignments: list[dict], pmm_path: str = "") -> str:
    """Assign MME effects, then reload the project so MME applies them.
    Each assignment: {"object": "MyModel" (path substring) or "Pmd2", "fx": "C:\\...\\x.fx" or "none",
    "tab": "Main" | "MaterialMap" | "EnvLightMap" | ... (default Main),
    "subset": material index for a per-material effect (optional), "show": true/false (optional)}.
    The project is saved first (MME then writes every tab of the loaded effects into the .emm)."""
    _busy()
    pmm = _abs(pmm_path, False) if pmm_path else _current_pmm()
    if not pmm:
        raise MMDError("project not saved yet: call mmd_save_project first")
    if os.path.normcase(pmm) == os.path.normcase(_current_pmm()):
        _save_with_emm(pmm)
    e = emmlib.emm_path(pmm)
    if not os.path.exists(e):
        raise MMDError(f"MME did not write {e}; is MME installed in {MMD_DIR}?")
    doc = emmlib.load(e)
    done = []
    for a in assignments:
        key = emmlib.resolve_object(doc, a["object"])
        sec = emmlib.section_for(a.get("tab", "Main"))
        if sec not in doc["sections"]:
            raise MMDError(f"tab {a.get('tab')!r} not in the .emm; tabs: {emmlib.tabs(doc)}. "
                           "Load the effect that owns it (e.g. ray.x) and save first.")
        k = key + (f"[{int(a['subset'])}]" if a.get("subset") is not None else "")
        if "fx" in a:
            emmlib.put(doc, sec, k, _fx_rel(a["fx"]))
            if a["fx"].lower() not in ("none", "hide", ""):
                _track("effect", _abs(a["fx"]))
        if a.get("show") is not None and sec != "Effect":
            if a["show"]:
                emmlib.delete(doc, sec, key + ".show")
            else:
                emmlib.put(doc, sec, key + ".show", "false")
        done.append(dict(object=key, path=emmlib.objects(doc)[key], tab=a.get("tab", "Main"), set=k))
    emmlib.save(doc, e)
    msgs = mmd.menu("open", pmm)
    return _ok(applied=done, emm=e, reload_messages=msgs)


@tool
def mmd_setup_ray(pmm_path: str, sky: str = "Sky Night", ray_dir: str = "", material_fx: str = "") -> str:
    """Set up ray-mmd on the current project: load ray.x, ray_controller.pmx and a skybox
    (folder name under ray-mmd\\Skybox, e.g. 'Sky Night', 'Helipad GoldenHour', 'Sky Hemisphere'),
    give every other model material_fx (default Materials\\material_2.0.fx) in MaterialMap,
    wire the skybox (Main + EnvLightMap + MaterialMap), save as pmm_path and reload.
    Afterwards refine per model/material with mmd_set_effects (e.g. Materials\\Skin, Hair)."""
    _busy()
    rd = ray_dir or os.environ.get("MMD_RAY_DIR") or os.path.join(os.path.dirname(EXE), "UserFile", "ray-mmd")
    if not os.path.exists(os.path.join(rd, "ray.x")):
        raise MMDError(f"ray-mmd not found in {rd}; pass ray_dir or set MMD_RAY_DIR")
    skyd = os.path.join(rd, "Skybox", sky)
    _track("effect", os.path.join(rd, "ray.fx"))
    sky_pmx = next((os.path.join(skyd, f) for f in os.listdir(skyd) if f.lower().endswith(".pmx")), None)
    if not sky_pmx:
        raise MMDError(f"no skybox .pmx in {skyd}")
    st = mmd.state()
    if not any(a.lower().startswith("ray") for a in st["accessories"]):
        mmd.button("acc_load", os.path.join(rd, "ray.x"))
    if not any("controller" in m.lower() for m in st["models"]):
        mmd.button("model_load", os.path.join(rd, "ray_controller.pmx"))
    mmd.button("model_load", sky_pmx)
    p = _abs(pmm_path, False)
    doc = emmlib.load(_save_with_emm(p))
    objs = emmlib.objects(doc)
    mat = material_fx or os.path.join(rd, "Materials", "material_2.0.fx")
    sky_key = next(k for k, v in objs.items() if os.path.normcase(v).endswith(os.path.normcase(os.path.relpath(sky_pmx, os.path.dirname(EXE)))) or os.path.normcase(v) == os.path.normcase(sky_pmx))
    base = os.path.splitext(sky_pmx)[0]
    light = next((os.path.join(skyd, f) for f in sorted(os.listdir(skyd)) if f.lower().endswith(".fx") and "lighting" in f.lower() and "rotation" not in f.lower()), "")
    asg = [dict(object=sky_key, tab="Main", fx=base + ".fx"),
           dict(object=sky_key, tab="MaterialMap", fx=os.path.join(rd, "Materials", "material_skybox.fx"))]
    if os.path.exists(light):
        asg.append(dict(object=sky_key, tab="EnvLightMap", fx=light))
    for k, v in objs.items():
        if k.startswith("Pmd") and k != sky_key and "ray_controller" not in v.lower():
            asg.append(dict(object=k, tab="MaterialMap", fx=mat))
    return mmd_set_effects(asg, p)


# ---------------- checks, view options, credits ----------------
import mmdfiles

loaded = []  # every asset loaded through this server, for the credits list


def _track(kind, path):
    if path and path not in [p for _, p in loaded]:
        loaded.append((kind, path))


@tool
def mmd_inspect(path: str, model_path: str = "") -> str:
    """Read a .vmd or .pmx without MMD. VMD: last frame, camera/bone/morph key counts.
    PMX: name, author comment, material list (index = subset number for mmd_set_effects),
    bones, morphs. VMD + model_path: which bones/morphs the motion uses that the model lacks
    (e.g. missing facial morphs that make expressions silently not play)."""
    p = _abs(path)
    if p.lower().endswith(".vmd"):
        v = mmdfiles.read_vmd(p)
        res = dict(model_name=v["model_name"], last_frame=v["last_frame"],
                   seconds_at_30fps=round(v["last_frame"] / 30, 2), camera_keys=v["camera_keys"],
                   light_keys=v["light_keys"], bones=len(v["bones"]), morphs=sorted(v["morphs"]))
        if model_path:
            res["vs_model"] = mmdfiles.check_motion(p, _abs(model_path))
        return _ok(**res)
    m = mmdfiles.read_pmx(p)
    return _ok(name=m["name"], comment=m["comment"][:1500], vertices=m["vertices"],
               materials={i: n for i, n in enumerate(m["materials"])},
               bones=len(m["bones"]), morphs=m["morphs"])


VIEW = dict(axis=215, ground_shadow=221, self_shadow=279, antialias=277, info_display=211,
            black_bg=282, show_bg_image=233, show_bg_avi=216, mipmap=298, effects=None)


@tool
def mmd_view(option: str, on: bool) -> str:
    """Set a display/render option to on or off (only toggles when needed): axis (grid +
    axis lines, turn off before rendering), ground_shadow, self_shadow, antialias,
    info_display, black_bg, show_bg_image, show_bg_avi, mipmap, effects (MME on/off)."""
    _busy()
    mmd.need()
    items = json.loads(mmd_menu_list())["items"]
    if option == "effects":
        it = next((i for i in items if "Enable Effect" in i["path"] or "エフェクト使用" in i["path"]), None)
    else:
        it = next((i for i in items if i["id"] == VIEW[option]), None)
    if not it:
        raise MMDError(f"menu item for {option!r} not found")
    if it["checked"] != on:
        mmd.menu(it["id"])
    now = next(i for i in json.loads(mmd_menu_list())["items"] if i["id"] == it["id"])
    return _ok(option=option, on=now["checked"], menu=it["path"])


@tool
def mmd_credits(out_md: str = "") -> str:
    """Draft a 借物表 (credits list) from every model/motion/audio/accessory/effect loaded in
    this session, with each model's embedded author comment and the readme/terms files
    found next to each asset. Writes Markdown to out_md if given. Check the terms yourself."""
    lines = ["# 借物表 (draft)", ""]
    for kind, p in loaded:
        lines.append(f"## {kind}: {os.path.basename(p)}")
        lines.append(f"- path: `{p}`")
        if p.lower().endswith(".pmx"):
            try:
                c = mmdfiles.read_pmx(p)["comment"].strip()
                if c:
                    lines.append("- model comment: " + c.replace("\r", "").replace("\n", " / ")[:400])
            except Exception:
                pass
        folder = os.path.dirname(p)
        docs = []
        for d in (folder, os.path.dirname(folder)):
            for f in sorted(os.listdir(d)):
                if os.path.splitext(f)[1].lower() in (".txt", ".md", ".pdf", ".html") or \
                        any(k in f.lower() for k in ("readme", "利用規約", "說明", "说明", "読んで", "license", "terms")):
                    docs.append(os.path.join(d, f))
            if docs:
                break
        for dpath in docs[:6]:
            lines.append(f"- terms/readme: `{dpath}`")
        lines.append("")
    text = "\n".join(lines)
    if out_md:
        open(_abs(out_md, False), "w", encoding="utf-8").write(text)
    return text


# ---------------- escape hatches (for MME menus and anything not wrapped) ----------------
@tool
def mmd_menu_list() -> str:
    """List every main-menu item with its command id (includes items added by MME)."""
    mmd.need()
    out = []
    def walk(hm, path):
        for i in range(win32gui.GetMenuItemCount(hm)):
            b = ctypes.create_unicode_buffer(256)
            ctypes.windll.user32.GetMenuStringW(hm, i, b, 256, win32con.MF_BYPOSITION)
            sub = win32gui.GetSubMenu(hm, i)
            if sub:
                walk(sub, path + [b.value])
            elif b.value:
                st = ctypes.windll.user32.GetMenuState(hm, i, win32con.MF_BYPOSITION)
                out.append(dict(id=win32gui.GetMenuItemID(hm, i), path=" > ".join(path + [b.value]),
                                checked=bool(st & win32con.MF_CHECKED)))
    walk(win32gui.GetMenu(mmd.main), [])
    return _ok(items=out)


@tool
def mmd_menu_command(command_id: int, file_path: str = "") -> str:
    """Run a menu command by id (see mmd_menu_list). If it opens a file dialog, file_path fills it.
    Simple OK/Yes pop-ups are answered automatically; settings dialogs stay open for mmd_dialog."""
    _busy()
    mmd.need()
    if file_path:
        return _ok(messages=mmd.menu(command_id, file_path))
    before = set(mmd.dialogs())
    win32gui.PostMessage(mmd.main, win32con.WM_COMMAND, command_id, 0)
    time.sleep(1.0)
    new = [mmd.dialog_info(h) for h in mmd.dialogs() if h not in before]
    return _ok(new_dialogs=new, note="use mmd_dialog to read/fill/close dialogs" if new else "")


@tool
def mmd_dialog(hwnd: int = 0, set_text: dict | None = None, check: dict | None = None,
               select: dict | None = None, press: int = 0) -> str:
    """Inspect or operate an open MMD dialog. hwnd 0 = list open dialogs with all controls.
    set_text {control_id: text}, check {control_id: bool}, select {combo_id: index or text},
    press = button id to click (1 OK, 2 Cancel)."""
    mmd.need()
    if not hwnd:
        res = []
        for h in mmd.dialogs():
            ctrls = []
            for c in mmdctl.children(h):
                cls = win32gui.GetClassName(c)
                d = dict(id=win32gui.GetDlgCtrlID(c), cls=cls, text=mmdctl.text(c)[:80])
                if cls == "ComboBox":
                    d["items"] = mmdctl.combo_items(c)[:40]
                    d["sel"] = mmdctl.combo_sel(c)
                if cls == "Button":
                    d["checked"] = win32gui.SendMessage(c, win32con.BM_GETCHECK, 0, 0)
                ctrls.append(d)
            res.append(dict(hwnd=h, title=mmdctl.text(h), file_dialog=mmdctl.is_file_dialog(h), controls=ctrls))
        return _ok(dialogs=res)
    conv = lambda d: {int(k): v for k, v in (d or {}).items()}
    mmd._fill(hwnd, conv(set_text), conv(check), conv(select))
    if press:
        mmd.press(hwnd, press)
        time.sleep(0.5)
    return _ok(done=True, open_dialogs=[mmd.dialog_info(h) for h in mmd.dialogs()])


if __name__ == "__main__":
    mcp.run()
