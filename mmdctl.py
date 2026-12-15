"""Drive MikuMikuDance (9.32 x64) in the background with Win32 messages.

No mouse or keyboard input is synthesized and the MMD window is never activated:
menu commands are posted as WM_COMMAND, dialogs are filled with WM_SETTEXT and
confirmed with BN_CLICKED, and every MMD window is parked off-screen.
"""
import ctypes, ctypes.wintypes as wt, os, subprocess, threading, time
import win32con, win32gui, win32process

user32 = ctypes.windll.user32
user32.GetDlgItem.restype = wt.HWND

# menu command ids (same in the English and Japanese UI)
CMD = dict(new=204, open=205, save=207, save_as=208, render_avi=223, render_picture=276,
           load_pose=202, load_motion=209, save_motion=210, load_wav=206, play_wav=284,
           no_wav=297, screen_size=212, physics_onoff=269, physics_anytime=265,
           physics_trace=270, physics_none=272, init_bodies=268, black_bg=282,
           load_bg_avi=213, load_bg_image=232, show_bg_avi=216, show_bg_image=233,
           self_shadow=279, antialias=277, ground_shadow=221, info_display=211,
           axis=215, edge_thickness=253, japanese_mode=260, exit=200)
PHYSICS = dict(onoff=269, anytime=265, trace=270, none=272)

# main window control ids
CTL = dict(model_combo=436, model_load=435, model_delete=437, acc_combo=471,
           acc_load=472, acc_delete=473, frame_edit=417, play=408,
           play_from=409, play_to=410)
AVI = dict(width=612, height=613, fps=611, start=609, end=610, wave=614, codec=628)
SCREEN = dict(width=621, height=622)

OFFSCREEN = (-8000, 0)


# ---------------------------------------------------------------- win32 helpers
def dlg_item(h, cid):
    return user32.GetDlgItem(h, cid) or 0


def windows_of(pid, visible_only=True):
    out = []
    def cb(h, _):
        if win32process.GetWindowThreadProcessId(h)[1] == pid and (
                not visible_only or win32gui.IsWindowVisible(h)):
            out.append(h)
        return True
    win32gui.EnumWindows(cb, None)
    return out


def children(h):
    out = []
    def cb(c, _):
        out.append(c)
        return True
    try:
        win32gui.EnumChildWindows(h, cb, None)
    except win32gui.error:
        pass
    return out


def text(h):
    return ctrl_text(h)


def ctrl_text(h):
    res = wt.DWORD()
    n = user32.SendMessageTimeoutW(h, win32con.WM_GETTEXTLENGTH, 0, 0, 2, 2000, ctypes.byref(res))
    n = res.value if n else 0
    b = ctypes.create_unicode_buffer(n + 2)
    user32.SendMessageTimeoutW(h, win32con.WM_GETTEXT, n + 2, b, 2, 2000, ctypes.byref(res))
    return b.value


def set_ctrl_text(h, s):
    user32.SendMessageW(h, win32con.WM_SETTEXT, 0, ctypes.c_wchar_p(str(s)))


def responsive(h, ms=3000):
    res = wt.DWORD()
    return bool(user32.SendMessageTimeoutW(h, 0, 0, 0, 2, ms, ctypes.byref(res)))


def hide_window(h):
    """Park a window off-screen at the bottom of the z-order without activating it."""
    try:
        l, t, r, b = win32gui.GetWindowRect(h)
        if l <= OFFSCREEN[0] + 10:
            return
        win32gui.SetWindowPos(h, win32con.HWND_BOTTOM, OFFSCREEN[0], OFFSCREEN[1], 0, 0,
                              win32con.SWP_NOACTIVATE | win32con.SWP_NOSIZE)
    except win32gui.error:
        pass


def combo_items(c):
    n = win32gui.SendMessage(c, win32con.CB_GETCOUNT, 0, 0)
    out = []
    for i in range(max(n, 0)):
        L = win32gui.SendMessage(c, win32con.CB_GETLBTEXTLEN, i, 0)
        b = ctypes.create_unicode_buffer(L + 2)
        user32.SendMessageW(c, win32con.CB_GETLBTEXT, i, b)
        out.append(b.value)
    return out


def combo_sel(c):
    return win32gui.SendMessage(c, win32con.CB_GETCURSEL, 0, 0)


def describe(h, depth=0):
    lines = [f"{'  '*depth}{hex(h)} {win32gui.GetClassName(h)} id={win32gui.GetDlgCtrlID(h)} {text(h)[:60]!r}"]
    for c in children(h):
        if win32gui.GetParent(c) == h:
            lines += describe(c, depth + 1)
    return lines


def is_file_dialog(h):
    return any(win32gui.GetClassName(c) in ("DUIViewWndClassName", "DirectUIHWND", "ComboBoxEx32")
               for c in children(h))


def file_name_edit(dlg):
    # Vista+ dialog: ... FloatNotifySink > ComboBox > Edit(1001) ; fallback: classic ids
    for c in children(dlg):
        if win32gui.GetClassName(c) == "Edit":
            p = win32gui.GetParent(c)
            if win32gui.GetClassName(p) == "ComboBox" and win32gui.GetClassName(win32gui.GetParent(p)) in (
                    "FloatNotifySink", "ComboBoxEx32") and win32gui.GetDlgCtrlID(win32gui.GetParent(p)) != 41477:
                return c
    for cid in (1148, 1152):
        h = dlg_item(dlg, cid)
        if h:
            if win32gui.GetClassName(h) == "Edit":
                return h
            for c in children(h):
                if win32gui.GetClassName(c) == "Edit":
                    return c
    raise RuntimeError("no filename edit in file dialog")


class MMDError(RuntimeError):
    pass


class render_slot:
    """Machine-wide lock so MMD renders started through mmdctl (any thread/process)
    run one at a time instead of fighting over the GPU."""
    def __init__(self, progress=None):
        self.progress = progress

    def __enter__(self):
        import win32event
        self.h = win32event.CreateMutex(None, False, "Local\\mmdctl_render_slot")
        while True:
            r = win32event.WaitForSingleObject(self.h, 2000)
            if r in (win32event.WAIT_OBJECT_0, 0x80):  # acquired / abandoned by a dead owner
                return self
            if self.progress:
                self.progress("waiting for another MMD render to finish", 0)

    def __exit__(self, *a):
        import win32event
        win32event.ReleaseMutex(self.h)
        self.h.Close()


# ---------------------------------------------------------------- hider thread
class Hider(threading.Thread):
    """Keeps every top-level window of the MMD process off-screen (fast poll)."""
    def __init__(self, pid):
        super().__init__(daemon=True)
        self.pid = pid
        self.stop = False

    def run(self):
        # 1) event hook: hide a window the moment it is shown (no visible flash)
        threading.Thread(target=self._hook, daemon=True).start()
        # 2) slow poll as a safety net
        while not self.stop:
            try:
                for h in windows_of(self.pid):
                    hide_window(h)
            except Exception:
                pass
            time.sleep(0.05)

    def _hook(self):
        WINEVENTPROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)
        def cb(hook, event, hwnd, obj, child, thread, ms):
            if obj != 0 or not hwnd:  # OBJID_WINDOW only
                return
            try:
                if not win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE) & win32con.WS_CHILD:
                    hide_window(hwnd)
            except Exception:
                pass
        self._cb = WINEVENTPROC(cb)
        # EVENT_OBJECT_CREATE..EVENT_OBJECT_SHOW, only this process, out of context
        h = user32.SetWinEventHook(0x8000, 0x8002, 0, self._cb, self.pid, 0, 0)
        msg = wt.MSG()
        while not self.stop and user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWinEvent(h)


# ---------------------------------------------------------------- controller
class MMD:
    def __init__(self, exe):
        self.exe = exe
        self.pid = None
        self.main = None
        self.proc = None
        self.hider = None
        self.lock = threading.RLock()
        self.log = []

    # ---- process
    def start(self, timeout=40):
        if self.alive():
            return self.main
        # Start through WMI so MMD is not in the MCP server's job object: it (and the loaded
        # project) survives a server restart, and the next mmd_start re-attaches to it.
        # ShowWindow 7 = SW_SHOWMINNOACTIVE: never flashes over the user's desktop.
        import pythoncom, win32com.client
        pythoncom.CoInitialize()
        wmi = win32com.client.GetObject("winmgmts:")
        su = wmi.Get("Win32_ProcessStartup").SpawnInstance_()
        su.ShowWindow = 7
        proc = wmi.Get("Win32_Process")
        params = proc.Methods_("Create").InParameters.SpawnInstance_()
        params.CommandLine = f'"{self.exe}"'
        params.CurrentDirectory = os.path.dirname(self.exe)
        params.ProcessStartupInformation = su
        out = proc.ExecMethod_("Create", params)
        if out.ReturnValue != 0:
            raise MMDError(f"could not start MMD (WMI code {out.ReturnValue})")
        self.attach(int(out.ProcessId), timeout)
        return self.main

    def attach(self, pid, timeout=40):
        self.pid = pid
        if self.hider:
            self.hider.stop = True
        self.hider = Hider(pid)
        self.hider.start()
        t0 = time.time()
        while time.time() - t0 < timeout:
            for h in windows_of(pid):
                if win32gui.GetClassName(h) == "Polygon Movie Maker" and win32gui.GetMenu(h):
                    self.main = h
                    if win32gui.IsIconic(h):
                        # restore without activation (rendering needs a non-minimized window)
                        win32gui.ShowWindow(h, win32con.SW_SHOWNOACTIVATE)
                    hide_window(h)
                    self.wait_idle(2)
                    return h
            time.sleep(0.05)
        raise MMDError("MMD main window did not appear")

    def alive(self):
        return bool(self.main) and win32gui.IsWindow(self.main)

    def quit(self):
        if self.pid:
            import psutil
            try:
                psutil.Process(self.pid).kill()
            except psutil.Error:
                pass
        if self.hider:
            self.hider.stop = True
        self.main = None

    def need(self):
        if not self.alive():
            raise MMDError("MMD is not running; call mmd_start first")

    # ---- dialogs
    def dialogs(self):
        return [h for h in windows_of(self.pid)
                if h != self.main and win32gui.GetClassName(h) == "#32770"]

    def dialog_info(self, h):
        return dict(hwnd=h, title=text(h),
                    text=" ".join(text(c) for c in children(h)
                                  if win32gui.GetClassName(c) == "Static" and text(c)).strip(),
                    buttons={win32gui.GetDlgCtrlID(c): text(c) for c in children(h)
                             if win32gui.GetClassName(c) == "Button" and text(c)})

    def press(self, parent, cid):
        b = dlg_item(parent, cid)
        try:
            win32gui.PostMessage(parent, win32con.WM_COMMAND, (win32con.BN_CLICKED << 16) | cid, b)
        except win32gui.error:
            pass  # dialog already closed

    def wait_new_dialog(self, before, timeout, pred=None):
        t0 = time.time()
        while time.time() - t0 < timeout:
            for h in self.dialogs():
                if h not in before and (pred is None or pred(h)):
                    hide_window(h)
                    time.sleep(0.05)
                    return h
            time.sleep(0.02)
        return None

    def fill_file_dialog(self, dlg, path, timeout=15):
        set_ctrl_text(file_name_edit(dlg), path)
        time.sleep(0.05)
        self.press(dlg, 1)
        t0 = time.time()
        while win32gui.IsWindow(dlg) and win32gui.IsWindowVisible(dlg):
            if time.time() - t0 > timeout:
                raise MMDError(f"file dialog did not accept {path}")
            # "overwrite?" confirmation from the save dialog
            for h in self.dialogs():
                if h != dlg and not is_file_dialog(h) and win32gui.GetParent(h) in (dlg, 0) \
                        and (dlg_item(h, 6) or "替换" in self.dialog_info(h)["text"] or "replace" in self.dialog_info(h)["text"].lower()):
                    self.press(h, 6 if dlg_item(h, 6) else 1)
            time.sleep(0.03)

    def auto_answer(self, h, answers=None):
        """Answer an informational/confirmation dialog with OK/Yes. Returns its info."""
        info = self.dialog_info(h)
        ids = list(info["buttons"])
        choice = None
        if answers:
            for key, cid in answers.items():
                if key in info["title"] or key in info["text"]:
                    choice = cid
        if choice is None:
            choice = 1 if 1 in ids else 6 if 6 in ids else (ids[0] if ids else 2)
        self.press(h, choice)
        info["answered"] = info["buttons"].get(choice, choice)
        self.log.append(info)
        return info

    def wait_idle(self, quiet=0.6, timeout=60, answers=None, keep=()):
        """Answer pop-ups until MMD has had no dialog for `quiet` seconds and responds."""
        msgs, handled = [], set()
        t0 = last = time.time()
        while time.time() - t0 < timeout:
            ds = [h for h in self.dialogs() if h not in keep]
            pending = [h for h in ds if h not in handled and not is_file_dialog(h)]
            for h in pending:
                hide_window(h)
                time.sleep(0.1)
                msgs.append(self.auto_answer(h, answers))
                handled.add(h)
                last = time.time()
            if ds:
                last = time.time()
            if time.time() - last > quiet and responsive(self.main, 500):
                return msgs
            time.sleep(0.05)
        raise MMDError(f"MMD did not become idle; open dialogs: {[self.dialog_info(h) for h in self.dialogs()]}")

    def action(self, trigger, path=None, file_timeout=15, idle_timeout=120, answers=None):
        """Post a command, fill the file dialog it opens (if path), answer pop-ups."""
        with self.lock:
            self.need()
            self.wait_idle(0.2, 30)
            before = set(self.dialogs())
            trigger()
            if path is not None:
                dlg = self.wait_new_dialog(before, file_timeout, is_file_dialog)
                if not dlg:
                    # a confirmation may come first (e.g. 'new' discards the project)
                    msgs = self.wait_idle(0.3, 10, answers)
                    dlg = self.wait_new_dialog(before, file_timeout, is_file_dialog)
                    if not dlg:
                        raise MMDError(f"no file dialog appeared; messages: {msgs}")
                self.fill_file_dialog(dlg, path)
            return self.wait_idle(0.8, idle_timeout, answers)

    def menu(self, name_or_id, path=None, **kw):
        cid = CMD.get(name_or_id, name_or_id) if isinstance(name_or_id, str) else name_or_id
        return self.action(lambda: win32gui.PostMessage(self.main, win32con.WM_COMMAND, cid, 0), path, **kw)

    def button(self, name, path=None, **kw):
        cid = CTL[name]
        return self.action(lambda: self.press(self.main, cid), path, **kw)

    # ---- state
    def state(self):
        self.need()
        mc = dlg_item(self.main, CTL["model_combo"])
        ac = dlg_item(self.main, CTL["acc_combo"])
        models = combo_items(mc)
        return dict(
            title=text(self.main),
            models=models[1:],
            selected=models[combo_sel(mc)] if combo_sel(mc) >= 0 else None,
            accessories=combo_items(ac),
            frame=ctrl_text(dlg_item(self.main, CTL["frame_edit"])).strip(),
            play_range=[ctrl_text(dlg_item(self.main, CTL["play_from"])).strip(),
                        ctrl_text(dlg_item(self.main, CTL["play_to"])).strip()],
            open_dialogs=[self.dialog_info(h) for h in self.dialogs()],
        )

    def select_target(self, target):
        """target: 'camera' or a model name / index (1-based in the model list)."""
        mc = dlg_item(self.main, CTL["model_combo"])
        items = combo_items(mc)
        if target in (None, "camera", "camera/light/accessory", 0):
            idx = 0
        elif isinstance(target, int):
            idx = target
        else:
            hits = [i for i, s in enumerate(items) if i and s == target] or \
                   [i for i, s in enumerate(items) if i and target.lower() in s.lower()]
            if not hits:
                raise MMDError(f"model {target!r} not loaded; loaded: {items[1:]}")
            idx = hits[-1]
        win32gui.SendMessage(mc, win32con.CB_SETCURSEL, idx, 0)
        win32gui.SendMessage(self.main, win32con.WM_COMMAND, (win32con.CBN_SELCHANGE << 16) | CTL["model_combo"], mc)
        time.sleep(0.2)
        return items[idx]

    def set_frame(self, frame):
        e = dlg_item(self.main, CTL["frame_edit"])
        set_ctrl_text(e, int(frame))
        # MMD applies the typed frame on Enter. Deliver WM_KEYDOWN with SendMessage, never
        # PostMessage: a posted key goes through MMD's TranslateMessage, which turns it into a
        # WM_CHAR '\r' that the edit control answers with the Windows "ding" (system sound).
        res = wt.DWORD()
        user32.SendMessageTimeoutW(e, win32con.WM_KEYDOWN, win32con.VK_RETURN, 0x1C0001, 2, 5000, ctypes.byref(res))
        user32.SendMessageTimeoutW(e, win32con.WM_KEYUP, win32con.VK_RETURN, 0xC01C0001, 2, 5000, ctypes.byref(res))
        self.wait_idle(0.3, 20)

    # ---- dialogs with fields
    def fill_dialog(self, menu_id, fields, ok=1, checks=None, combos=None):
        """Open a settings dialog via menu, set edit fields {id: value}, press OK."""
        with self.lock:
            self.need()
            before = set(self.dialogs())
            win32gui.PostMessage(self.main, win32con.WM_COMMAND, menu_id, 0)
            dlg = self.wait_new_dialog(before, 10)
            if not dlg:
                raise MMDError("settings dialog did not open")
            self._fill(dlg, fields, checks, combos)
            self.press(dlg, ok)
            return self.wait_idle(0.8, 60)

    def _fill(self, dlg, fields=None, checks=None, combos=None):
        for cid, v in (fields or {}).items():
            set_ctrl_text(dlg_item(dlg, cid), v)
        for cid, v in (checks or {}).items():
            b = dlg_item(dlg, cid)
            cur = win32gui.SendMessage(b, win32con.BM_GETCHECK, 0, 0)
            if bool(cur) != bool(v):
                win32gui.SendMessage(b, win32con.BM_SETCHECK, 1 if v else 0, 0)
                win32gui.SendMessage(dlg, win32con.WM_COMMAND, (win32con.BN_CLICKED << 16) | cid, b)
        for cid, v in (combos or {}).items():
            c = dlg_item(dlg, cid)
            items = combo_items(c)
            idx = v if isinstance(v, int) else next((i for i, s in enumerate(items) if v.lower() in s.lower()), None)
            if idx is None:
                raise MMDError(f"option {v!r} not available; choices: {items}")
            win32gui.SendMessage(c, win32con.CB_SETCURSEL, idx, 0)
            win32gui.SendMessage(dlg, win32con.WM_COMMAND, (win32con.CBN_SELCHANGE << 16) | cid, c)

    def read_dialog(self, menu_id):
        """Open a dialog, read its edits/combos, cancel it."""
        with self.lock:
            before = set(self.dialogs())
            win32gui.PostMessage(self.main, win32con.WM_COMMAND, menu_id, 0)
            dlg = self.wait_new_dialog(before, 10)
            out = {}
            for c in children(dlg):
                cls = win32gui.GetClassName(c)
                cid = win32gui.GetDlgCtrlID(c)
                if cls == "Edit":
                    out[cid] = ctrl_text(c).strip()
                elif cls == "ComboBox":
                    out[cid] = dict(items=combo_items(c), sel=combo_sel(c))
            self.press(dlg, 2)
            t0 = time.time()
            while win32gui.IsWindow(dlg) and time.time() - t0 < 5:
                time.sleep(0.05)
            self.wait_idle(0.3, 10)
            return out

    # ---- rendering
    def render_avi(self, path, start, end, fps=30, codec=None, wave=False, timeout=6 * 3600, progress=None):
        """Render frames start..end to an AVI. Blocks until the file is complete."""
        with self.lock, render_slot(progress):
            self.need()
            self.wait_idle(0.2, 30)
            if os.path.exists(path):
                os.remove(path)
            before = set(self.dialogs())
            win32gui.PostMessage(self.main, win32con.WM_COMMAND, CMD["render_avi"], 0)
            dlg = self.wait_new_dialog(before, 10, is_file_dialog)
            if not dlg:
                raise MMDError("AVI save dialog did not open")
            self.fill_file_dialog(dlg, path)
            avi = self.wait_new_dialog(before | {dlg}, 10, lambda h: not is_file_dialog(h))
            if not avi:
                raise MMDError("AVI settings dialog did not open")
            info = {k: ctrl_text(dlg_item(avi, v)).strip() for k, v in AVI.items() if k not in ("wave", "codec")}
            codecs = combo_items(dlg_item(avi, AVI["codec"]))
            self._fill(avi, {AVI["fps"]: fps, AVI["start"]: int(start), AVI["end"]: int(end)},
                       checks={AVI["wave"]: wave}, combos={AVI["codec"]: codec} if codec else None)
            chosen = codecs[combo_sel(dlg_item(avi, AVI["codec"]))]
            self.press(avi, 1)
            t0 = time.time()
            # rendering runs inside MMD's message loop; wait for the file to stop growing
            last_size, stable_since = -1, None
            time.sleep(1.0)
            while time.time() - t0 < timeout:
                for h in self.dialogs():
                    if h not in before:
                        hide_window(h)
                        if not is_file_dialog(h) and h != avi:
                            self.auto_answer(h)
                size = os.path.getsize(path) if os.path.exists(path) else 0
                fr = ctrl_text(dlg_item(self.main, CTL["frame_edit"])).strip()
                if progress:
                    progress(fr, size)
                if size != last_size:
                    last_size, stable_since = size, time.time()
                elif size > 0 and time.time() - stable_since > 3 and responsive(self.main, 300):
                    break
                time.sleep(0.5)
            else:
                raise MMDError("AVI render timed out")
            return dict(path=path, bytes=os.path.getsize(path), codec=chosen,
                        size=f"{info['width']}x{info['height']}", seconds=round(time.time() - t0, 1),
                        codecs_available=codecs)

    def render_picture(self, path):
        if os.path.exists(path):
            os.remove(path)
        msgs = self.menu("render_picture", path)
        # effects (MME) can make the write lag behind the dialog; wait until the file is stable
        t0, last = time.time(), -1
        while time.time() - t0 < 60:
            size = os.path.getsize(path) if os.path.exists(path) else -1
            if size > 0 and size == last:
                try:
                    with open(path, "rb+"):
                        return msgs
                except OSError:
                    pass
            last = size
            time.sleep(0.3)
        raise MMDError(f"picture was not written: {path}")
