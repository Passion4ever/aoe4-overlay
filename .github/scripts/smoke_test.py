#!/usr/bin/env python3
"""AoE4 Overlay 的 Windows 冒烟测试（在 GitHub Actions 的 Windows runner 上运行）。

做的事：预先写好配置 → 启动 exe → 等横幅渲染 → 收集证据并对基本不变量做断言。
证据有三个互相独立的来源，放在一起才能说明「横幅真的画在了对的位置」：
  1. 程序自己导出的诊断信息（`exe --dump-diagnostics <目录>`）；
  2. 本脚本用 Win32 API 从外部查到的窗口矩形、可见性、窗口样式；
  3. 整屏截图，以及它与「程序没运行时的截图」的差异区域（横幅实际画出来的范围）。

依次跑这些配置：
  A. runner 的初始分辨率与缩放：居中 / 左上 / 右上 各启动一次，再打开设置窗口；
  B. 程序运行中把分辨率改掉：不重启，看横幅能否自己回到正确位置；
  C. 程序运行中把系统缩放改掉（如 150%）：同上；然后在新缩放下重新启动三种对齐。
  D. 程序运行中重启资源管理器（任务栏重建）：程序不能卡死，横幅不占任务栏按钮，托盘图标还在。
B、C 依赖 runner 的虚拟显示器是否支持，改不了就如实记为「跳过」，不算失败。

用法：python smoke_test.py --exe <exe 路径> --out <输出目录>
      加 --external-only 时只用 2、3 两个来源判断横幅有没有画出来，可以拿去测没有诊断导出的旧版本（对照实验）。
任何一条断言不成立时以退出码 1 结束；证据文件无论成败都会写出来。
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageChops, ImageGrab

# runner 的控制台默认不是 UTF-8，不改的话打印中文会抛异常
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ── Win32 准备 ───────────────────────────────────────────────────────────────
user32 = ctypes.WinDLL("user32", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

# 本进程必须是「每显示器 DPI 感知」，否则系统缩放不是 100% 时拿到的坐标是被虚拟化过的。
try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    shcore.SetProcessDpiAwareness(2)

RECT = wintypes.RECT
POINT = wintypes.POINT


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]


class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPositionX", wintypes.LONG),
        ("dmPositionY", wintypes.LONG),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.MonitorFromPoint.argtypes = [POINT, wintypes.DWORD]
user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.EnumDisplaySettingsW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DEVMODEW)]
user32.ChangeDisplaySettingsW.argtypes = [ctypes.POINTER(DEVMODEW), wintypes.DWORD]
user32.ChangeDisplaySettingsW.restype = wintypes.LONG
user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
shcore.GetDpiForMonitor.argtypes = [wintypes.HMONITOR, ctypes.c_int, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)]
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

GWL_EXSTYLE = -20
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x8, 0x20, 0x80000, 0x08000000
WM_CLOSE = 0x0010
ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
SPI_GETLOGICALDPIOVERRIDE, SPI_SETLOGICALDPIOVERRIDE = 0x009E, 0x009F
DPI_STEPS = [100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500]

OVERLAY_TITLE = "AoE4 Overlay"
SETTINGS_TITLE = "AoE4 Overlay 设置"
EDGE_MARGIN = 2  # 程序里「贴边」留的可见边距（物理像素），见 lib.rs 的 fit_overlay


def rect_dict(r):
    return {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom,
            "width": r.right - r.left, "height": r.bottom - r.top}


def primary_monitor():
    """主显示器的矩形、工作区和有效 DPI（物理像素）。"""
    hmon = user32.MonitorFromPoint(POINT(0, 0), 1)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
    dx, dy = wintypes.UINT(0), wintypes.UINT(0)
    shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
    return {"monitor": rect_dict(mi.rcMonitor), "work": rect_dict(mi.rcWork), "dpi": dx.value,
            "scale_percent": round(dx.value * 100 / 96)}


def window_info(title):
    """从外部查一个窗口：找不到返回 None。所有矩形都是屏幕坐标、物理像素。"""
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return None
    wr, cr, pt = RECT(), RECT(), POINT(0, 0)
    user32.GetWindowRect(hwnd, ctypes.byref(wr))
    user32.GetClientRect(hwnd, ctypes.byref(cr))
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    client = RECT(pt.x, pt.y, pt.x + cr.right, pt.y + cr.bottom)
    frame = RECT()
    dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame))  # EXTENDED_FRAME_BOUNDS
    cloaked = wintypes.DWORD(0)
    dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    return {
        "hwnd": int(hwnd),
        "visible": bool(user32.IsWindowVisible(hwnd)),
        "minimized": bool(user32.IsIconic(hwnd)),
        "cloaked": int(cloaked.value),
        "window": rect_dict(wr),
        "client": rect_dict(client),
        "dwm_frame": rect_dict(frame),
        "topmost": bool(ex & WS_EX_TOPMOST),
        "click_through": bool(ex & WS_EX_TRANSPARENT) and bool(ex & WS_EX_LAYERED),
        "no_activate": bool(ex & WS_EX_NOACTIVATE),
        "is_foreground": int(user32.GetForegroundWindow() or 0) == int(hwnd),
    }


def responsive(hwnd, timeout_ms=2000):
    """窗口所属的线程（就是程序的主线程）还在不在处理消息：发一条空消息，限时等它返回。"""
    result = ctypes.c_size_t(0)
    fn = user32.SendMessageTimeoutW
    fn.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    fn.restype = ctypes.c_size_t
    SMTO_ABORTIFHUNG = 0x0002
    return bool(fn(hwnd, 0x0000, 0, 0, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)))


def change_points(samples):
    """[(秒, 值), ...] 只留下值发生变化的那些点，方便人看。"""
    out = []
    for t, v in samples:
        if not out or out[-1][1] != v:
            out.append([t, v])
    return out


def grab():
    """整屏截图。CAPTUREBLT 才能把分层（点击穿透）窗口截进来。"""
    return ImageGrab.grab(include_layered_windows=True).convert("RGB")


def diff_stats(shot, base, client, ring=3):
    """横幅实际画出来的范围：截图与「程序没运行时的截图」的差异。

    只看屏幕上半部分（任务栏上的时钟、托盘图标会变，不算）。
    返回：差异明显的像素的外接矩形、它在窗口客户区内的覆盖率、落在客户区之外的差异像素数。
    """
    if shot.size != base.size:
        return {"error": f"截图尺寸不一致 {shot.size} vs {base.size}"}
    w, h = shot.size
    top_half = (0, 0, w, h // 2)
    d = ImageChops.difference(shot, base).convert("L").crop(top_half)
    strong = d.point(lambda v: 255 if v > 24 else 0)
    weak = d.point(lambda v: 255 if v > 6 else 0)
    out = {"strong_bbox": strong.getbbox(), "weak_bbox": weak.getbbox()}
    cl, ct = max(client["left"], 0), max(client["top"], 0)
    cr, cb = min(client["right"], w), min(client["bottom"], h // 2)
    if cr > cl and cb > ct:
        count = lambda img: img.histogram()[255]
        strong_total = count(strong)
        strong_inside = count(strong.crop((cl, ct, cr, cb)))
        out["coverage_in_client"] = round(strong_inside / ((cr - cl) * (cb - ct)), 3)
        # 明显差异里有多大比例落在客户区内：接近 1 说明画出来的东西就在窗口里，屏幕别处没变
        out["strong_inside_ratio"] = round(strong_inside / strong_total, 4) if strong_total else 0
        # 客户区之外的轻微差异：把客户区涂黑后还剩多少（系统给窗口画的边线 / 阴影会出现在这里）
        outside = weak.copy()
        outside.paste(0, (cl, ct, cr, cb))
        out["outside_pixels"] = count(outside)
        out["outside_bbox"] = outside.getbbox()
        # 系统会贴着客户区外沿画一圈 1~2px 的边线（Windows 11 一代的窗口描边）。它不属于横幅内容，
        # 单独数出来：ring_pixels = 紧贴客户区外 ring 像素内的明显差异；far_pixels = 再往外的（应当接近 0）。
        rl, rt = max(cl - ring, 0), max(ct - ring, 0)
        rr, rb = min(cr + ring, w), min(cb + ring, h // 2)
        strong_ring = count(strong.crop((rl, rt, rr, rb)))
        out["ring_pixels"] = strong_ring - strong_inside
        out["far_pixels"] = strong_total - strong_ring
        out["strong_near_ratio"] = round(strong_ring / strong_total, 4) if strong_total else 0
    return out


# ── 显示模式 / 缩放 ───────────────────────────────────────────────────────────
def current_mode():
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    user32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, ctypes.byref(dm))
    return dm.dmPelsWidth, dm.dmPelsHeight


def list_modes():
    modes, i = {}, 0
    while True:
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not user32.EnumDisplaySettingsW(None, i, ctypes.byref(dm)):
            break
        key = (dm.dmPelsWidth, dm.dmPelsHeight)
        # 同一分辨率取色深、刷新率最高的那个
        if key not in modes or (dm.dmBitsPerPel, dm.dmDisplayFrequency) > (modes[key].dmBitsPerPel, modes[key].dmDisplayFrequency):
            modes[key] = dm
        i += 1
    return modes


def set_resolution(width, height):
    dm = list_modes().get((width, height))
    if dm is None:
        return False, "显示器不提供这个分辨率"
    rc = user32.ChangeDisplaySettingsW(ctypes.byref(dm), 0)
    time.sleep(3)
    return (rc == 0 and current_mode() == (width, height)), f"ChangeDisplaySettings 返回 {rc}"


def set_scale(percent):
    """运行中改主显示器的系统缩放（不用注销）。返回 (是否生效, 说明)。"""
    rel = ctypes.c_int(0)
    if not user32.SystemParametersInfoW(SPI_GETLOGICALDPIOVERRIDE, 0, ctypes.byref(rel), 0):
        return False, "读不到当前缩放设置"
    recommended_idx = -rel.value  # 系统推荐缩放在 DPI_STEPS 里的下标
    if percent not in DPI_STEPS or not (0 <= recommended_idx < len(DPI_STEPS)):
        return False, f"推荐缩放下标异常 {recommended_idx}"
    target_rel = DPI_STEPS.index(percent) - recommended_idx
    ok = user32.SystemParametersInfoW(SPI_SETLOGICALDPIOVERRIDE, ctypes.c_uint(target_rel & 0xFFFFFFFF).value, None, 1)
    time.sleep(4)
    now = primary_monitor()["scale_percent"]
    return (bool(ok) and now == percent), f"推荐 {DPI_STEPS[recommended_idx]}%，设置后实际 {now}%"


# ── 被测程序 ──────────────────────────────────────────────────────────────────
class App:
    def __init__(self, exe, out):
        self.exe, self.out, self.proc = str(exe), Path(out), None
        self.dump_error = None  # 最近一次导出诊断失败的原因
        self.config_path = Path(os.environ["APPDATA"]) / "com.aoe4.overlay" / "config.json"

    def launch(self, profile_id, position, zoom=75):
        self.kill()
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps({
            "profile_id": str(profile_id), "position": position, "opacity": 100, "zoom": zoom,
            "hotkey": "", "badge_style": "default", "monitor": "",
        }), encoding="utf-8")
        # 程序没有控制台；把它的标准错误接到文件上，万一崩溃能看到它自己打印的原因
        self.out.mkdir(parents=True, exist_ok=True)
        self.stderr_path = self.out / "app-stderr.log"
        log = open(self.stderr_path, "ab")
        self.proc = subprocess.Popen([self.exe], stdout=log, stderr=log)
        log.close()

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def exit_note(self):
        """进程已经不在了的话，给出退出码和它最后打印的内容。"""
        if self.proc is None or self.proc.poll() is None:
            return ""
        code = self.proc.returncode & 0xFFFFFFFF
        tail = ""
        try:
            tail = Path(self.stderr_path).read_text(encoding="utf-8", errors="replace")[-600:].strip()
        except OSError:
            pass
        return f"退出码 0x{code:08X}" + (f"；最后的输出：{tail}" if tail else "；没有任何输出")

    def kill(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            self.proc = None
            time.sleep(1.5)  # 等 WebView2 子进程和单实例锁释放

    def dump(self, dest):
        """让正在运行的实例导出诊断信息到 dest，返回解析后的 JSON（失败返回 None）。"""
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / "diagnostics.json"
        if target.exists():
            target.unlink()
        try:
            done = subprocess.run([self.exe, "--dump-diagnostics", str(dest.resolve())], timeout=20)
        except subprocess.TimeoutExpired:
            # 第二个进程是靠给正在运行的实例发窗口消息来转交命令的；它卡住说明那个实例没在处理消息
            self.dump_error = "转交命令的进程 20 秒没有退出"
            return None
        for _ in range(50):
            if target.exists():
                try:
                    data = json.loads(target.read_text(encoding="utf-8"))
                    self.dump_error = None
                    return data
                except (ValueError, OSError):
                    pass
            time.sleep(0.2)
        self.dump_error = f"转交命令的进程已退出（退出码 {done.returncode}），但 10 秒内没有写出文件"
        return None

    def open_settings(self):
        """再启动一次不带参数：单实例机制会让已运行的实例打开设置窗口。"""
        subprocess.run([self.exe], timeout=20)


# ── 断言 ──────────────────────────────────────────────────────────────────────
class Report:
    def __init__(self):
        self.scenarios = []

    def scenario(self, name):
        s = {"name": name, "checks": [], "facts": {}, "skipped": None}
        self.scenarios.append(s)
        return s

    @staticmethod
    def check(s, label, ok, detail=""):
        s["checks"].append({"label": label, "ok": bool(ok), "detail": str(detail)})
        print(f"  [{'通过' if ok else '失败'}] {label}  {detail}", flush=True)

    def failed(self):
        return [(s["name"], c) for s in self.scenarios for c in s["checks"] if not c["ok"]]


def guarded(fn):
    """让一个场景里的脚本异常只算这个场景失败，后面的场景照常跑。"""
    def wrapper(report, s, *args, **kwargs):
        try:
            return fn(report, s, *args, **kwargs)
        except Exception:  # noqa: BLE001
            report.check(s, "本场景的检查完整执行", False, traceback.format_exc())
            return None, None
    return wrapper


def alignment_error(position, client, mon):
    """可见横幅（客户区）相对显示器的贴边误差，物理像素。0 表示完全符合预期。"""
    left_gap = client["left"] - mon["left"]
    right_gap = mon["right"] - client["right"]
    if position == "top-left":
        return abs(left_gap - EDGE_MARGIN), f"左边距 {left_gap}px（预期 {EDGE_MARGIN}）"
    if position == "top-right":
        return abs(right_gap - EDGE_MARGIN), f"右边距 {right_gap}px（预期 {EDGE_MARGIN}）"
    return abs(left_gap - right_gap), f"左边距 {left_gap}px / 右边距 {right_gap}px（预期相等）"


def wait_for(app, dest, position, timeout, need_scale=None):
    """等横幅渲染出来并稳定在正确位置；返回 (诊断JSON, 窗口信息, 用时秒数)。

    「稳定」= 连续三次采样（间隔 1.5 秒）窗口矩形不变，且程序报告最近一次贴合没有再动窗口。
    """
    t0, last, same = time.time(), None, 0
    diag = win = None
    app.pings = []
    while time.time() - t0 < timeout:
        if not app.alive():
            break
        win = window_info(OVERLAY_TITLE)
        if win is None:
            # 窗口还没建出来：这时程序可能还没注册单实例，不能发导出命令（会变成两个实例）
            time.sleep(0.5)
            continue
        app.pings.append((round(time.time() - t0, 1), responsive(win["hwnd"])))
        diag = app.dump(dest)
        fit = (diag or {}).get("last_fit") or {}
        rendered = bool(win and win["visible"] and fit and fit.get("bar", {}).get("width", 0) > 50)
        if rendered:
            mon = primary_monitor()
            err, _ = alignment_error(position, win["client"], mon["monitor"])
            scale_ok = need_scale is None or (
                abs((diag["overlay"] or {}).get("scale_factor", 0) - need_scale) < 0.01
                and abs((fit.get("dpr") or 0) - need_scale) < 0.01)  # 页面的 DPR 也要跟上，否则贴合是按旧视口算的
            key = (json.dumps(win["window"]), json.dumps(win["client"]))
            same = same + 1 if key == last else 1
            last = key
            if same >= 3 and fit.get("changed") is False and err <= 1 and scale_ok:
                return diag, win, round(time.time() - t0, 1)
        time.sleep(1.5)
    return diag, win, round(time.time() - t0, 1)


@guarded
def verify_overlay(report, s, app, dest, position, base, timeout=90, need_scale=None):
    """采集一份完整证据并做全部断言。base 是同一显示模式下程序没运行时的截图（可为 None，稍后补）。"""
    dest = Path(dest)
    diag, win, took = wait_for(app, dest, position, timeout, need_scale)
    time.sleep(1.0)
    shot = grab()
    shot.save(dest / "screen.png")
    mon = primary_monitor()
    (dest / "win32.json").write_text(json.dumps({"overlay": win, "primary": mon}, ensure_ascii=False, indent=2), encoding="utf-8")
    C = report.check
    C(s, "进程仍在运行", app.alive(), app.exit_note())
    C(s, "横幅窗口存在", win is not None)
    C(s, "诊断信息导出成功", diag is not None, "" if diag is not None else app.dump_error)
    if win:
        pings = getattr(app, "pings", [])
        s["facts"]["主线程响应情况（秒, 是否响应；只列变化点）"] = change_points(pings)
        C(s, "程序主线程一直在处理消息（没有卡死）", bool(pings) and all(v for _, v in pings),
          f"探测 {len(pings)} 次，无响应 {sum(1 for _, v in pings if not v)} 次")
    if win and not diag:
        # 导出不了：再盯 60 秒，看主线程是暂时忙还是一直卡着
        t0, later = time.time(), []
        while time.time() - t0 < 60:
            later.append((round(time.time() - t0, 1), responsive(win["hwnd"])))
            time.sleep(3)
        s["facts"]["其后 60 秒的主线程响应情况"] = change_points(later)
        s["facts"]["60 秒后再导出一次"] = "成功" if app.dump(dest) else f"仍失败：{app.dump_error}"
    if not win or not diag:
        return shot, win
    fit = diag.get("last_fit") or {}
    page = diag.get("page") or {}
    s["facts"]["页面加载事件"] = diag.get("page_load")
    s["facts"]["页面自检"] = page or None
    C(s, "横幅页面已启动并能与程序通信", page.get("stage") == "running", f'stage={page.get("stage")}')
    C(s, "横幅页面没有脚本报错", page.get("errors") == [], page.get("errors"))
    pf = page.get("fetch") or {}
    C(s, "页面拉到了对局数据", pf.get("hasGame") is True and (pf.get("status") == 200 or pf.get("via") == "app"), pf)
    if pf.get("status") != 200:
        # 页面直连没成功：记下脚本自己请求同一个接口的结果，区分「网络/接口问题」和「程序问题」；
        # 再用页面的浏览器标识重放一次，看拒绝是不是冲着这个标识来的
        pid = diag.get("config", {}).get("profile_id")
        s["facts"]["页面直连 aoe4world 的结果"] = {k: pf.get(k) for k in ("status", "error") if pf.get(k) is not None}
        s["facts"]["是否改由程序代为请求成功"] = pf.get("via") == "app" and pf.get("hasGame") is True
        s["facts"]["脚本直接请求同一接口"] = probe_api(pid)
        if page.get("ua"):
            s["facts"]["脚本带上页面的浏览器标识和来源再请求"] = probe_api(pid, page["ua"], page.get("origin"))
    ov = diag.get("overlay") or {}
    client, m = win["client"], mon["monitor"]
    border = (win["window"]["width"] - client["width"]) / 2
    s["facts"].update({
        "等待秒数": took, "显示器": f'{m["width"]}x{m["height"]} @ {mon["scale_percent"]}%',
        "客户区": f'({client["left"]},{client["top"]}) {client["width"]}x{client["height"]}',
        "外框": f'({win["window"]["left"]},{win["window"]["top"]}) {win["window"]["width"]}x{win["window"]["height"]}',
        "单侧不可见边框": border, "顶部内缩": client["top"] - win["window"]["top"],
        "dpr": fit.get("dpr"), "缩放因子": ov.get("scale_factor"),
        "bar(CSS)": fit.get("bar"), "viewport(CSS)": fit.get("viewport"), "贴合次数": fit.get("count"),
        "WebView2": diag.get("webview"),
    })
    C(s, "横幅已渲染（前端量到了横幅尺寸）", fit.get("bar", {}).get("width", 0) > 50, fit.get("bar"))
    C(s, "窗口可见（外部查询）", win["visible"] and not win["minimized"] and not win["cloaked"],
      f'visible={win["visible"]} minimized={win["minimized"]} cloaked={win["cloaked"]}')
    C(s, "窗口可见（程序自报）", ov.get("visible") is True)
    C(s, "窗口置顶", win["topmost"])
    C(s, "窗口点击穿透", win["click_through"])
    C(s, "没有抢占前台", not win["is_foreground"])
    C(s, "可见横幅完全在显示器内",
      client["left"] >= m["left"] and client["top"] >= m["top"] and client["right"] <= m["right"] and client["bottom"] <= m["bottom"],
      s["facts"]["客户区"])
    C(s, "宽高在合理区间", 200 <= client["width"] <= m["width"] and 20 <= client["height"] <= 400,
      f'{client["width"]}x{client["height"]}')
    err, text = alignment_error(position, client, m)
    C(s, f"水平对齐正确（{position}）", err <= 1, text)
    C(s, "贴顶", 0 <= client["top"] - m["top"] <= 3, f'顶边距 {client["top"] - m["top"]}px')
    vp, bar = fit.get("viewport", {}), fit.get("bar", {})
    C(s, "视口与横幅等大（窗口贴合内容）",
      abs(vp.get("width", 0) - bar.get("width", -9)) <= 1 and abs(vp.get("height", 0) - bar.get("height", -9)) <= 1,
      f"viewport={vp} bar={bar}")
    inner = ov.get("inner") or {}
    C(s, "程序自报的客户区与外部查询一致",
      inner.get("width") == client["width"] and inner.get("height") == client["height"], f"自报 {inner}")
    C(s, "已收敛（最近一次贴合没有再动窗口）", fit.get("changed") is False, f'changed={fit.get("changed")}')
    if need_scale is not None:
        C(s, f"程序感知到的缩放因子为 {need_scale}", abs(ov.get("scale_factor", 0) - need_scale) < 0.01, ov.get("scale_factor"))
        C(s, f"页面的 DPR 为 {need_scale}（贴合是按新视口算的）", abs((fit.get("dpr") or 0) - need_scale) < 0.01, fit.get("dpr"))
    if base is not None:
        verify_pixels(report, s, dest, shot, base, win)
    return shot, win


@guarded
def verify_pixels(report, s, dest, shot, base, win):
    """用截图差异确认横幅真的画出来了，而且就画在窗口客户区里。"""
    client = win["client"]
    client_text = f'({client["left"]},{client["top"]}) {client["width"]}x{client["height"]}'
    ring = max(2, round(primary_monitor()["dpi"] / 96 * 2))
    st = diff_stats(shot, base, client, ring)
    s["facts"]["截图差异"] = st
    # 放大的横幅特写，方便人眼看
    pad = 14
    box = (max(client["left"] - pad, 0), max(client["top"] - pad, 0),
           min(client["right"] + pad, shot.width), min(client["bottom"] + pad, shot.height))
    crop = shot.crop(box)
    crop.resize((crop.width * 3, crop.height * 3), Image.NEAREST).save(Path(dest) / "banner_x3.png")
    if "error" in st:
        report.check(s, "截图可比较", False, st["error"])
        return
    bb = st.get("strong_bbox")
    report.check(s, "截图里横幅区域确实有内容", bb is not None and st.get("coverage_in_client", 0) >= 0.5,
                 f'客户区内变化像素占比 {st.get("coverage_in_client")}')
    if bb:
        # 外接矩形要能罩住客户区的大部分（横幅铺满了窗口），且明显差异基本都在客户区里（没画到别处去）
        ix = min(bb[2], client["right"]) - max(bb[0], client["left"])
        iy = min(bb[3], client["bottom"]) - max(bb[1], client["top"])
        covers = ix >= 0.9 * client["width"] and iy >= 0.8 * client["height"]
        # 贴着客户区外沿的那圈系统边线不算画错地方（单独记为事实），再往外就不该有明显差异了
        report.check(s, "画出来的范围与窗口客户区吻合", covers and st.get("strong_near_ratio", 0) >= 0.97,
                     f"差异外接矩形 {bb}，客户区 {client_text}，明显差异落在客户区及其外沿 {ring}px 内的比例 {st.get('strong_near_ratio')}")
        s["facts"]["客户区外沿的系统边线（像素数）"] = st.get("ring_pixels")
        # 一圈 1px 的边线大约是「周长」这么多像素；关掉窗口阴影后应当接近 0
        perimeter = 2 * (client["width"] + client["height"])
        report.check(s, "窗口四周没有系统画的边线", st.get("ring_pixels", perimeter) < 0.3 * perimeter,
                     f'客户区外沿 {ring}px 内的明显差异 {st.get("ring_pixels")} 像素（一圈 1px 边线约 {perimeter} 像素）')
        s["facts"]["更远处的明显差异（像素数，应接近 0）"] = st.get("far_pixels")


@guarded
def verify_settings(report, s, app, dest):
    """设置窗口：能打开、完整落在工作区内。"""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    app.open_settings()
    win = None
    for _ in range(40):
        win = window_info(SETTINGS_TITLE)
        if win and win["visible"]:
            break
        time.sleep(0.5)
    time.sleep(2.0)  # 等 fit_settings 的第二次贴合
    win = window_info(SETTINGS_TITLE)
    diag = app.dump(dest)
    shot = grab()
    shot.save(dest / "screen.png")
    mon = primary_monitor()
    (dest / "win32.json").write_text(json.dumps({"settings": win, "primary": mon}, ensure_ascii=False, indent=2), encoding="utf-8")
    C = report.check
    C(s, "设置窗口出现且可见", bool(win and win["visible"]))
    if not win:
        return
    f, w = win["dwm_frame"], mon["work"]
    s["facts"].update({"窗口可见外框": f'({f["left"]},{f["top"]}) {f["width"]}x{f["height"]}',
                       "客户区": f'{win["client"]["width"]}x{win["client"]["height"]}',
                       "工作区": f'({w["left"]},{w["top"]}) {w["width"]}x{w["height"]}',
                       "显示器": f'{mon["monitor"]["width"]}x{mon["monitor"]["height"]} @ {mon["scale_percent"]}%'})
    C(s, "设置窗口完全在工作区内",
      f["left"] >= w["left"] and f["top"] >= w["top"] and f["right"] <= w["right"] and f["bottom"] <= w["bottom"],
      s["facts"]["窗口可见外框"])
    scale = mon["dpi"] / 96
    css_w = round(win["client"]["width"] / scale, 1)
    s["facts"]["客户区宽度折合逻辑像素"] = css_w  # 设计值 400；若 WebView2 的 DPR 与系统缩放不同会偏离
    C(s, "设置窗口大小在合理区间", 300 <= css_w <= 560 and win["client"]["height"] / scale >= 300,
      f'{win["client"]["width"]}x{win["client"]["height"]}px')
    crop = shot.crop((max(f["left"], 0), max(f["top"], 0), min(f["right"], shot.width), min(f["bottom"], shot.height)))
    crop.save(dest / "settings.png")
    C(s, "诊断信息里设置窗口可见", bool(diag and (diag.get("settings") or {}).get("visible")))
    user32.PostMessageW(win["hwnd"], WM_CLOSE, 0, 0)
    time.sleep(1.0)


@guarded
def verify_remote_data(report, s, app, dest):
    """在线数据：在真实的 Tauri + WebView2 页面里，各数据源到底读不读得到。

    让横幅页面把每个数据源各读一次（exe --probe-remote-data），结果随诊断信息导出。
    Gitee 接口那一路是国内用户实际走的，读不到算失败；GitHub raw 是备用，只记录。
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run([app.exe, "--probe-remote-data"], timeout=20)
    except subprocess.TimeoutExpired:
        pass
    rd = None
    for _ in range(45):
        time.sleep(1.0)
        rd = (app.dump(dest) or {}).get("remote_data")
        if isinstance(rd, dict) and isinstance(rd.get("sources"), list) and len(rd["sources"]) >= 2:
            break
    C = report.check
    got = isinstance(rd, dict) and isinstance(rd.get("sources"), list)
    C(s, "页面回报了探测结果", got, "" if got else f"remote_data={rd}")
    if not got:
        return
    s["facts"]["页面来源"] = rd.get("origin")
    s["facts"]["本机缓存"] = rd.get("cache")
    by_kind = {x.get("kind"): x for x in rd["sources"]}
    for kind, x in by_kind.items():
        s["facts"][f"数据源 {kind}"] = x
    gitee = by_kind.get("gitee") or {}
    C(s, "Gitee 接口读取并校验成功", gitee.get("ok") is True and bool(gitee.get("rev")), gitee)
    raw = by_kind.get("raw") or {}
    s["facts"]["GitHub raw（备用，不判失败）"] = "成功" if raw.get("ok") else f"失败：{raw.get('error')}"
    cache = rd.get("cache") or {}
    C(s, "启动时已把在线数据存进本机缓存（rev 非空）", bool(cache.get("rev")), cache)


@guarded
def verify_external(report, s, app, dest, base, timeout=90):
    """只靠外部查询判断横幅有没有画出来：不调用程序的任何诊断功能，所以旧版本也能用同一把尺子量。

    两条判据：窗口客户区离开了启动时的占位大小（600x140 逻辑像素）；截图里客户区确实有内容。
    """
    dest = Path(dest)
    mon = primary_monitor()
    scale = mon["dpi"] / 96
    placeholder = (round(600 * scale), round(140 * scale))
    t0, win, last, same, history = time.time(), None, None, 0, []
    while time.time() - t0 < timeout and app.alive():
        win = window_info(OVERLAY_TITLE)
        if win:
            size = (win["client"]["width"], win["client"]["height"])
            if not history or history[-1][1] != list(size):
                history.append([round(time.time() - t0, 1), list(size)])
            same = same + 1 if size == last else 1
            last = size
            if same >= 3 and size != placeholder:
                break
        time.sleep(1.5)
    time.sleep(1.0)
    shot = grab()
    shot.save(dest / "screen.png")
    (dest / "win32.json").write_text(json.dumps({"overlay": win, "primary": mon}, ensure_ascii=False, indent=2), encoding="utf-8")
    C = report.check
    C(s, "进程仍在运行", app.alive(), app.exit_note())
    C(s, "横幅窗口存在", win is not None)
    if not win:
        return shot, win
    client = win["client"]
    s["facts"].update({
        "等待秒数": round(time.time() - t0, 1), "显示器": f'{mon["monitor"]["width"]}x{mon["monitor"]["height"]} @ {mon["scale_percent"]}%',
        "客户区": f'({client["left"]},{client["top"]}) {client["width"]}x{client["height"]}',
        "启动时的占位大小": f"{placeholder[0]}x{placeholder[1]}", "客户区大小变化过程（秒, 大小）": history,
    })
    C(s, "窗口可见", win["visible"] and not win["minimized"] and not win["cloaked"])
    C(s, "窗口离开了启动时的占位大小（前端做过贴合）", (client["width"], client["height"]) != placeholder, s["facts"]["客户区"])
    st = diff_stats(shot, base, client, max(2, round(scale * 2)))
    s["facts"]["截图差异"] = st
    pad = 14
    crop = shot.crop((max(client["left"] - pad, 0), max(client["top"] - pad, 0),
                      min(client["right"] + pad, shot.width), min(client["bottom"] + pad, shot.height)))
    crop.resize((crop.width * 3, crop.height * 3), Image.NEAREST).save(dest / "banner_x3.png")
    C(s, "截图里横幅区域确实有内容", st.get("strong_bbox") is not None and st.get("coverage_in_client", 0) >= 0.5,
      f'客户区内变化像素占比 {st.get("coverage_in_client")}')
    return shot, win


def run_external(report, app, out, profile_id):
    """对照实验用：三种对齐各启动一次，只做外部检查。"""
    base = grab()
    base.save(out / "baseline.png")
    for position in ("top-center", "top-left", "top-right"):
        print(f"\n== 外部检查 · {position}", flush=True)
        s = report.scenario(f"只做外部检查 · {position}")
        d = out / f"external-{position}"
        d.mkdir(exist_ok=True)
        app.launch(profile_id, position)
        verify_external(report, s, app, d, base)
        app.kill()

    # 运行中改系统缩放后，程序主线程还在不在处理消息（顺序与完整测试一致：先 150% 再 125%）
    if current_mode() != (1920, 1080) and (1920, 1080) in list_modes():
        set_resolution(1920, 1080)  # 1024x768 下系统不允许 150%
    start_scale = primary_monitor()["scale_percent"]
    for percent in (150, 125):
        if percent == start_scale:
            continue
        print(f"\n== 外部检查 · 运行中把系统缩放改成 {percent}%", flush=True)
        s = report.scenario(f"只做外部检查 · 运行中改系统缩放 {start_scale}% → {percent}% 后程序是否还响应")
        app.launch(profile_id, "top-right")
        watch_scale_change(report, s, app, percent)
        app.kill()
        set_scale(start_scale)

    print("\n== 外部检查 · 运行中重启资源管理器", flush=True)
    app.launch(profile_id, "top-right")
    verify_explorer_restart(report, report.scenario("只做外部检查 · 运行中重启资源管理器"), app, out / "external-explorer-restart", True)
    app.kill()


@guarded
def watch_scale_change(report, s, app, percent):
    win = None
    for _ in range(40):
        win = window_info(OVERLAY_TITLE)
        if win:
            break
        time.sleep(0.5)
    report.check(s, "横幅窗口存在", win is not None)
    if not win:
        return None, None
    time.sleep(15)  # 等它启动完、做完第一轮请求
    report.check(s, "改缩放前主线程有响应", responsive(win["hwnd"]))
    ok, why = set_scale(percent)
    if not ok:
        s["skipped"] = f"改缩放未生效：{why}"
        return None, None
    s["facts"]["缩放变化"] = why
    t0, samples = time.time(), []
    while time.time() - t0 < 60:
        samples.append((round(time.time() - t0, 1), responsive(win["hwnd"])))
        time.sleep(2)
    s["facts"]["改缩放后 60 秒的主线程响应情况（秒, 是否响应；只列变化点）"] = change_points(samples)
    report.check(s, "改缩放后程序主线程一直在处理消息（没有卡死）", all(v for _, v in samples),
                 f"探测 {len(samples)} 次，无响应 {sum(1 for _, v in samples if not v)} 次")
    report.check(s, "进程仍在运行", app.alive(), app.exit_note())
    return None, win


class Pinger:
    """后台线程：每 0.5 秒探一次程序主线程有没有在处理消息，用来看某个操作期间它是不是卡住了。"""
    def __init__(self, hwnd):
        self.hwnd, self.samples, self._stop = hwnd, [], threading.Event()
        self._t0 = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            self.samples.append((round(time.time() - self._t0, 1), responsive(self.hwnd, 1000)))
            self._stop.wait(0.5)

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)
        return self.samples


CDB_CANDIDATES = [
    r"C:\Program Files (x86)\Windows Kits\10\Debuggers\x64\cdb.exe",
    r"C:\Program Files\Windows Kits\10\Debuggers\x64\cdb.exe",
]


def webview_browser_pid(app_pid):
    """程序名下的 WebView2 主进程（msedgewebview2.exe 里命令行不带 --type= 的那个）。"""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"Get-CimInstance Win32_Process -Filter \"ParentProcessId={app_pid}\" | "
             "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=60).stdout.strip()
        rows = json.loads(out) if out else []
        rows = rows if isinstance(rows, list) else [rows]
        for r in rows:
            if "webview2" in (r.get("Name") or "").lower() and "--type=" not in (r.get("CommandLine") or ""):
                return r["ProcessId"]
    except Exception:  # noqa: BLE001
        pass
    return None


def thread_stacks(pid, dest, name, timeout=240):
    """用系统自带的调试器旁路附加（不打断进程），把各线程的调用栈写进文件。没有调试器就返回 None。"""
    cdb = next((c for c in CDB_CANDIDATES if os.path.exists(c)), None)
    if not cdb or not pid:
        return None
    target = Path(dest) / name
    try:
        done = subprocess.run(
            [cdb, "-pv", "-p", str(pid), "-y", r"srv*C:\symcache*https://msdl.microsoft.com/download/symbols",
             "-c", ".lines -d; ~0 kn 80; ~* k 14; qd"],
            capture_output=True, text=True, timeout=timeout, errors="replace")
        target.write_text(done.stdout + "\n--- stderr ---\n" + done.stderr, encoding="utf-8")
    except subprocess.TimeoutExpired as e:
        target.write_text(f"调试器 {timeout} 秒没有结束\n" + str(e.stdout or ""), encoding="utf-8")
    return target.name


@guarded
def stress_once(report, s, app, dest, percent, external):
    """运行中把系统缩放改掉，然后马上向程序发请求，看它还响不响应。

    三种互相独立的外部证据：主线程对窗口消息有没有响应；再启动一次 exe（单实例机制把请求转给
    正在运行的实例）后设置窗口有没有出现；有诊断导出功能的版本再加一条导出是否成功。
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    win = None
    if external:
        for _ in range(40):
            win = window_info(OVERLAY_TITLE)
            if win:
                break
            time.sleep(0.5)
        time.sleep(10)
    else:
        _, win, _ = wait_for(app, dest / "before", "top-right", 60)
    C = report.check
    C(s, "横幅窗口存在", win is not None)
    if not win:
        return None, None
    C(s, "改缩放前主线程有响应", responsive(win["hwnd"]))
    ok, why = set_scale(percent)
    s["facts"]["缩放变化"] = why
    if not ok:
        s["skipped"] = f"改缩放未生效：{why}"
        return None, None
    changed_at = time.time()
    pinger = Pinger(win["hwnd"])
    time.sleep(3)
    hung = not responsive(win["hwnd"])
    s["facts"]["改缩放后 3 秒主线程是否无响应"] = hung
    if hung:
        # 卡住了：先取证（调用栈），再看它多久能自己恢复；这时不去发会被卡住的请求
        s["facts"]["主线程调用栈"] = thread_stacks(app.proc.pid, dest, "stacks-app.txt") or "这台机器上没有调试器"
        s["facts"]["WebView2 主进程调用栈"] = thread_stacks(webview_browser_pid(app.proc.pid), dest, "stacks-webview2.txt") or "未取到"
        # 卡住期间用户会遇到什么：再双击一次 exe，设置窗口出不出来
        again = subprocess.Popen([app.exe])
        seen = False
        for _ in range(30):
            sw = window_info(SETTINGS_TITLE)
            if sw and sw["visible"]:
                seen = True
                break
            time.sleep(0.5)
        s["facts"]["卡住期间再次启动 exe：设置窗口是否出现（15 秒内）"] = seen
        s["facts"]["卡住期间再次启动的那个进程是否自己退出了"] = again.poll() is not None
        if again.poll() is None:
            again.kill()
        grab().save(dest / "screen-hung.png")
        recovered = None
        while time.time() - changed_at < 300:
            if responsive(win["hwnd"]):
                recovered = round(time.time() - changed_at, 1)
                break
            time.sleep(2)
        s["facts"]["卡住后多久恢复（秒；null = 300 秒内没有恢复）"] = recovered
    if not external and not hung:
        t0 = time.time()
        diag = app.dump(dest)
        s["facts"]["导出用时（秒）"] = round(time.time() - t0, 1)
        report.check(s, "改缩放后立刻导出诊断信息成功", diag is not None, "" if diag else app.dump_error)
    C = report.check
    shown, exited = None, None
    if not hung or s["facts"].get("卡住后多久恢复（秒；null = 300 秒内没有恢复）") is not None:
        # 再启动一次 exe：正常情况下它把请求转给正在运行的实例后立刻退出，设置窗口随即出现
        second = subprocess.Popen([app.exe])
        t0 = time.time()
        while time.time() - t0 < 25:
            sw = window_info(SETTINGS_TITLE)
            if sw and sw["visible"]:
                shown = round(time.time() - t0, 1)
                break
            time.sleep(0.5)
        time.sleep(1.0)
        exited = second.poll() is not None
        if not exited:
            second.kill()
        C(s, "再次启动 exe 后设置窗口出现（程序在响应外部请求）" + ("（恢复之后）" if hung else ""), shown is not None)
    s["facts"]["再次启动 exe 后设置窗口出现用时（秒）"] = shown
    s["facts"]["转交请求的第二个进程是否已退出"] = exited
    samples = pinger.stop()
    s["facts"]["这期间主线程响应情况（秒, 是否响应；只列变化点）"] = change_points(samples)
    C(s, "改缩放后程序主线程一直在处理消息（没有卡死）", bool(samples) and all(v for _, v in samples),
      f"探测 {len(samples)} 次，无响应 {sum(1 for _, v in samples if not v)} 次")
    C(s, "进程仍在运行", app.alive(), app.exit_note())
    grab().save(dest / "screen.png")
    sw = window_info(SETTINGS_TITLE)
    if sw:
        user32.PostMessageW(sw["hwnd"], WM_CLOSE, 0, 0)
    return None, win


def run_scale_stress(report, app, out, profile_id, rounds, external):
    """专门重复「运行中改系统缩放」这一步，用来抓偶发的无响应。

    每轮开始前先把分辨率切走再切回来：目前抓到的几次无响应，都发生在改过分辨率之后的第一次缩放变化上。
    """
    start_scale = primary_monitor()["scale_percent"]
    modes = list_modes()
    for i in range(1, rounds + 1):
        percent = 150
        print(f"\n== 压力 · 第 {i} 轮 · 切一次分辨率后，运行中把系统缩放改成 {percent}%", flush=True)
        s = report.scenario(f"压力 · 第 {i} 轮 · 切过分辨率后运行中改系统缩放 {start_scale}% → {percent}%")
        if (1024, 768) in modes and (1920, 1080) in modes:
            set_resolution(1024, 768)
            set_resolution(1920, 1080)
            s["facts"]["本轮开始前"] = "分辨率 1920x1080 → 1024x768 → 1920x1080"
        app.launch(profile_id, "top-right")
        stress_once(report, s, app, out / f"stress-{i}-{percent}", percent, external)
        if s["skipped"]:
            print("  跳过:", s["skipped"], flush=True)
        app.kill()
        set_scale(start_scale)


# ── 资源管理器重启 ────────────────────────────────────────────────────────────
class GUID(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]


class NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("guidItem", GUID)]


def tray_toolbar_owners():
    """Win10 一代的任务栏：把通知区和它的溢出面板里每个图标所属的窗口句柄读出来。

    这两处都是标准的工具栏控件，每个按钮的附加数据指向资源管理器进程里的一小块记录，开头就是图标所属窗口的句柄；
    所以要到资源管理器的进程里去读。Win11 的任务栏不是这种结构，读不到时返回 None。
    """
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.VirtualAllocEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    k32.VirtualAllocEx.restype = ctypes.c_void_p
    k32.VirtualFreeEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                      ctypes.POINTER(ctypes.c_size_t)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    send = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW  # 另取一份，不动别处用的参数声明
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
                     ctypes.POINTER(ctypes.c_size_t)]

    def ask(hwnd, msg, wparam, lparam):
        out = ctypes.c_size_t(0)
        ok = send(hwnd, msg, wparam, lparam, 0x0002, 3000, ctypes.byref(out))  # SMTO_ABORTIFHUNG
        return out.value if ok else None

    toolbars = []
    tray = user32.FindWindowW("Shell_TrayWnd", None)
    notify = user32.FindWindowExW(tray, None, "TrayNotifyWnd", None) if tray else None
    pager = user32.FindWindowExW(notify, None, "SysPager", None) if notify else None
    if pager:
        toolbars.append(user32.FindWindowExW(pager, None, "ToolbarWindow32", None))
    overflow = user32.FindWindowW("NotifyIconOverflowWindow", None)
    if overflow:
        toolbars.append(user32.FindWindowExW(overflow, None, "ToolbarWindow32", None))
    toolbars = [t for t in toolbars if t]
    if not toolbars:
        return None
    owners = []
    for tb in toolbars:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(tb, ctypes.byref(pid))
        proc = k32.OpenProcess(0x0008 | 0x0010 | 0x0020 | 0x0400, False, pid.value)  # VM_OPERATION|VM_READ|VM_WRITE|QUERY
        if not proc:
            return None
        remote = k32.VirtualAllocEx(proc, None, 64, 0x3000, 0x04)  # MEM_COMMIT|MEM_RESERVE, PAGE_READWRITE
        try:
            if not remote:
                return None
            count = ask(tb, 0x0418, 0, None) or 0  # TB_BUTTONCOUNT
            for i in range(min(count, 64)):
                if not ask(tb, 0x0417, i, remote):  # TB_GETBUTTON
                    continue
                button = (ctypes.c_ubyte * 32)()  # 64 位的 TBBUTTON：附加数据在偏移 16
                got = ctypes.c_size_t(0)
                if not k32.ReadProcessMemory(proc, remote, button, 32, ctypes.byref(got)):
                    continue
                data = int.from_bytes(bytes(button[16:24]), "little")
                if not data:
                    continue
                record = (ctypes.c_ubyte * 8)()
                if k32.ReadProcessMemory(proc, data, record, 8, ctypes.byref(got)):
                    owners.append(int.from_bytes(bytes(record), "little"))
        finally:
            if remote:
                k32.VirtualFreeEx(proc, remote, 0, 0x8000)  # MEM_RELEASE
            k32.CloseHandle(proc)
    return owners


def tray_icon_present(pid):
    """程序的托盘图标是否登记在系统里（不管它显示在任务栏上还是收在溢出区里）。

    托盘图标由程序里一个类名为 tray_icon_app 的隐藏窗口持有。先直接向系统查这个窗口名下图标的位置（Win11 可行）；
    查不到再去读通知区的图标清单（Win10 一代，图标收在溢出面板里时前一种办法查不到）。
    返回 True / False；两种办法都用不上时返回 None。
    """
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.Shell_NotifyIconGetRect.argtypes = [ctypes.POINTER(NOTIFYICONIDENTIFIER), ctypes.POINTER(RECT)]
    shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long
    hwnd, mine = None, []
    while True:
        hwnd = user32.FindWindowExW(None, hwnd, "tray_icon_app", None)
        if not hwnd:
            break
        owner = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            mine.append(int(hwnd))
    if not mine:
        return None
    for h in mine:
        for uid in range(0, 8):
            ident = NOTIFYICONIDENTIFIER(ctypes.sizeof(NOTIFYICONIDENTIFIER), h, uid, GUID())
            if shell32.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(RECT())) == 0:
                return True
    try:
        owners = tray_toolbar_owners()
    except Exception:  # noqa: BLE001
        owners = None
    if owners is None:
        return None
    return any(h in owners for h in mine)


TASKBAR_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$Any = [System.Windows.Automation.Condition]::TrueCondition
function ByClass($n) { New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, $n) }
$all = @(); $list = @()
foreach ($bar in $AE::RootElement.FindAll($Scope::Children, (ByClass 'Shell_TrayWnd'))) {
  foreach ($e in $bar.FindAll($Scope::Descendants, $Any)) {
    $c = $e.Current
    $all += [pscustomobject]@{ name = $c.Name; cls = $c.ClassName; type = $c.ControlType.ProgrammaticName }
  }
  foreach ($tl in $bar.FindAll($Scope::Descendants, (ByClass 'MSTaskListWClass'))) {
    foreach ($e in $tl.FindAll($Scope::Descendants, $Any)) { $list += $e.Current.Name }
  }
  foreach ($e in $bar.FindAll($Scope::Descendants, (ByClass 'Taskbar.TaskListButtonAutomationPeer'))) { $list += $e.Current.Name }
}
[pscustomobject]@{ list = @($list); all = @($all) } | ConvertTo-Json -Compress -Depth 4
"""


def taskbar_buttons(save_to=None):
    """任务栏上「正在运行的应用」那一排按钮的名称（通过系统的界面自动化接口读，不含托盘图标）。读不到返回 None。"""
    script = Path(os.environ.get("TEMP", ".")) / "taskbar-buttons.ps1"
    script.write_text(TASKBAR_PS, encoding="ascii")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                           capture_output=True, timeout=60)
        data = json.loads(r.stdout.decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        if save_to:
            Path(save_to).write_text(json.dumps({"error": str(e)}, ensure_ascii=False), encoding="utf-8")
        return None
    if save_to:
        Path(save_to).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    names = data.get("list")
    if names is None:
        return None
    return [n for n in (names if isinstance(names, list) else [names]) if n]


def restart_explorer():
    """结束并重新拉起资源管理器（任务栏会重建，系统随后向所有窗口广播 TaskbarCreated）。返回 (是否重建了, 说明)。"""
    before = user32.FindWindowW("Shell_TrayWnd", None)
    subprocess.run(["taskkill", "/f", "/im", "explorer.exe"], capture_output=True)
    t0, after = time.time(), None
    while time.time() - t0 < 15:  # 系统通常会自己把它拉起来
        after = user32.FindWindowW("Shell_TrayWnd", None)
        if after and int(after) != int(before or 0):
            break
        time.sleep(0.25)
    manual = False
    if not after or int(after) == int(before or 0):
        subprocess.Popen(["explorer.exe"])
        manual = True
        t0 = time.time()
        while time.time() - t0 < 30:
            after = user32.FindWindowW("Shell_TrayWnd", None)
            if after and int(after) != int(before or 0):
                break
            time.sleep(0.25)
    ok = bool(after) and int(after) != int(before or 0)
    time.sleep(8)  # 等任务栏把图标和按钮摆好
    return ok, ("手动拉起" if manual else "系统自动拉起") + f"，任务栏窗口句柄 {int(before or 0)} → {int(after or 0)}"


@guarded
def verify_explorer_restart(report, s, app, dest, external):
    """程序运行中重启资源管理器：程序不能卡死，横幅还在且不占任务栏按钮，托盘图标还在，设置窗口能打开。"""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    win = None
    if external:
        for _ in range(40):
            win = window_info(OVERLAY_TITLE)
            if win:
                break
            time.sleep(0.5)
        time.sleep(10)
    else:
        _, win, _ = wait_for(app, dest / "before", "top-right", 60)
    C = report.check
    C(s, "横幅窗口存在", win is not None)
    if not win:
        return None, None
    tray_before = tray_icon_present(app.proc.pid)
    s["facts"]["重启前托盘图标是否登记在系统里"] = tray_before
    pinger = Pinger(win["hwnd"])
    ok, how = restart_explorer()
    s["facts"]["资源管理器重启"] = how
    C(s, "任务栏确实重建了", ok, how)
    samples = pinger.stop()
    s["facts"]["重启期间主线程响应情况（秒, 是否响应；只列变化点）"] = change_points(samples)
    hung = not responsive(win["hwnd"])
    # 判的是「有没有卡死」：任务栏重建完 8 秒后的最后几次探测必须都有响应；中途个别一次慢不算。
    C(s, "重启资源管理器之后程序主线程仍在处理消息（没有卡死）",
      bool(samples) and all(v for _, v in samples[-6:]) and not hung,
      f"探测 {len(samples)} 次，无响应 {sum(1 for _, v in samples if not v)} 次")
    C(s, "进程仍在运行", app.alive(), app.exit_note())
    win2 = window_info(OVERLAY_TITLE)
    C(s, "横幅窗口仍在、可见、置顶", bool(win2 and win2["visible"] and win2["topmost"] and not win2["cloaked"]))
    if hung:
        s["facts"]["主线程调用栈"] = thread_stacks(app.proc.pid, dest, "stacks-app.txt") or "这台机器上没有调试器"
        grab().save(dest / "screen.png")
        return None, win
    if not external:
        diag = app.dump(dest)
        C(s, "诊断信息导出成功", diag is not None, "" if diag else app.dump_error)
    if tray_before:
        C(s, "托盘图标仍登记在系统里", tray_icon_present(app.proc.pid) is True)
    else:
        s["facts"]["托盘图标"] = "重启前就没能从外部查到（查询结果：%s），这一项没法判断" % tray_before
    # 设置窗口能打开，而且它在任务栏上有按钮；横幅没有。
    # 三个时刻各看一次任务栏：设置窗口开着 / 只剩横幅 / 程序已结束。
    # 「开着」与「已结束」不同，说明这个办法看得见本程序的按钮；「只剩横幅」与「已结束」相同，说明横幅没有按钮。
    second = subprocess.Popen([app.exe])
    shown = None
    t0 = time.time()
    while time.time() - t0 < 25:
        sw = window_info(SETTINGS_TITLE)
        if sw and sw["visible"]:
            shown = round(time.time() - t0, 1)
            break
        time.sleep(0.5)
    C(s, "再次启动 exe 后设置窗口出现", shown is not None, f"{shown} 秒")
    time.sleep(3)
    if second.poll() is None:
        second.kill()
    snap = {}

    def look(tag):
        shot = grab()
        shot.save(dest / f"screen-{tag}.png")
        snap[tag] = (taskbar_buttons(dest / f"taskbar-{tag}.json"), shot)

    look("settings-open")
    sw = window_info(SETTINGS_TITLE)
    if sw:
        user32.PostMessageW(sw["hwnd"], WM_CLOSE, 0, 0)
    time.sleep(4)
    look("overlay-only")
    C(s, "横幅窗口此时仍在、可见", bool((window_info(OVERLAY_TITLE) or {}).get("visible")))
    app.kill()
    time.sleep(3)
    look("after-exit")

    names = {k: v[0] for k, v in snap.items()}
    s["facts"]["任务栏上的应用按钮（设置窗口开着 / 只剩横幅 / 程序已结束）"] = names
    mon = primary_monitor()
    m, w = mon["monitor"], mon["work"]
    pixel = None
    if w["bottom"] < m["bottom"]:
        box = (m["left"], w["bottom"], m["left"] + int(m["width"] * 0.7), m["bottom"])  # 不含右侧的托盘和时钟

        def differ(x, y):
            d = ImageChops.difference(snap[x][1].crop(box), snap[y][1].crop(box)).convert("L")
            return d.point(lambda v: 255 if v > 24 else 0).histogram()[255]

        pixel = {"设置窗口开着 对比 程序已结束": differ("settings-open", "after-exit"),
                 "只剩横幅 对比 程序已结束": differ("overlay-only", "after-exit")}
        s["facts"]["任务栏按钮区域的差异像素"] = pixel
    if all(v is not None for v in names.values()) and sorted(names["settings-open"]) != sorted(names["after-exit"]):
        extra = [n for n in names["settings-open"] if n not in names["after-exit"]]
        C(s, "设置窗口在任务栏上有按钮", bool(extra), "；".join(extra))
        C(s, "横幅没有占任务栏按钮（只剩横幅时的任务栏按钮与程序结束后完全相同）",
          sorted(names["overlay-only"]) == sorted(names["after-exit"]),
          "只剩横幅时：" + "；".join(names["overlay-only"]))
    elif pixel is not None and pixel["设置窗口开着 对比 程序已结束"] >= 200:
        s["facts"]["任务栏按钮的判断方式"] = "按钮名称读不到或看不出差别，改用截图比较"
        C(s, "设置窗口在任务栏上有按钮", True, f"差异 {pixel['设置窗口开着 对比 程序已结束']} 像素")
        C(s, "横幅没有占任务栏按钮（只剩横幅时的任务栏与程序结束后没有差别）",
          pixel["只剩横幅 对比 程序已结束"] < 200, f"差异 {pixel['只剩横幅 对比 程序已结束']} 像素")
    else:
        C(s, "设置窗口在任务栏上有按钮", False, "两种办法都没看出设置窗口的按钮，横幅是否占按钮也就无从判断")
    return None, win


def run_close_race(report, app, out, profile_id, external, rounds):
    """反复做「关掉设置窗口 → 紧接着再向程序发一个请求」，看程序会不会退出。

    起因：有一台机器上，设置窗口刚被关掉、紧接着请求导出诊断时，程序进程不见了。
    请求有两种：再启动一次 exe（要求打开设置窗口，所有版本都有）；导出诊断（只有新版本有）。
    两次动作之间的间隔从 0 到 0.3 秒轮换，用来撞上「窗口正在销毁」的那一小段时间。
    """
    delays = [0.0, 0.01, 0.03, 0.06, 0.1, 0.2, 0.3]
    s = report.scenario(f"关掉设置窗口后紧接着再发请求 × {rounds} 轮")
    C = report.check
    deaths, done = [], 0

    def start():
        app.launch(profile_id, "top-right")
        if external:
            for _ in range(40):
                if window_info(OVERLAY_TITLE):
                    break
                time.sleep(0.5)
            time.sleep(10)
        else:
            wait_for(app, out / "race-before", "top-right", 60)

    def settings_open(timeout=20):
        t0 = time.time()
        while time.time() - t0 < timeout:
            sw = window_info(SETTINGS_TITLE)
            if sw and sw["visible"]:
                return sw
            time.sleep(0.2)
        return None

    start()
    for i in range(rounds):
        if not app.alive():
            start()
        kind = "打开设置" if (external or i % 2) else "导出诊断"
        delay = delays[i % len(delays)]
        subprocess.Popen([app.exe])
        sw = settings_open()
        if not sw:
            s["facts"].setdefault("设置窗口没有出现的轮次", []).append(i + 1)
            continue
        time.sleep(1.0)
        user32.PostMessageW(sw["hwnd"], WM_CLOSE, 0, 0)
        time.sleep(delay)
        if kind == "导出诊断":
            app.dump(out / "race-dump")
        else:
            subprocess.Popen([app.exe])
        time.sleep(2.5)
        done += 1
        if not app.alive():
            note = app.exit_note()
            print(f"  第 {i + 1} 轮（{kind}，间隔 {delay} 秒）程序退出：{note}", flush=True)
            deaths.append({"轮次": i + 1, "请求": kind, "间隔秒": delay, "情况": note})
            continue
        sw = window_info(SETTINGS_TITLE)
        if sw:
            user32.PostMessageW(sw["hwnd"], WM_CLOSE, 0, 0)
        time.sleep(2.0)  # 等它彻底关完，再开始下一轮
    s["facts"]["实际做了几轮"] = done
    s["facts"]["程序退出的轮次"] = deaths
    C(s, f"{done} 轮里程序一次都没有退出", not deaths, f"退出 {len(deaths)} 次")
    app.kill()


def close_then_request(report, s, app, dest, external, cycles):
    """刚改完系统缩放的这段时间里，反复「打开设置窗口 → 关掉 → 紧接着再向程序发一个请求」。

    云端有几台机器正是在这个时间点上程序退出的（tauri 运行时在窗口销毁途中被同步重入）；
    平时单独做这个动作复现不出来，改完缩放之后才容易撞上。
    """
    done, died = 0, None
    for i in range(cycles):
        if not app.alive():
            break
        subprocess.Popen([app.exe])
        sw = None
        t0 = time.time()
        while time.time() - t0 < 20:
            sw = window_info(SETTINGS_TITLE)
            if sw and sw["visible"]:
                break
            sw = None
            time.sleep(0.2)
        if not sw:
            break
        time.sleep(1.0)
        user32.PostMessageW(sw["hwnd"], WM_CLOSE, 0, 0)
        if external or i % 2:
            subprocess.Popen([app.exe])  # 再启动一次：要求打开设置窗口
        else:
            app.dump(Path(dest) / "after-close")
        time.sleep(2.5)
        done += 1
        if not app.alive():
            died = i + 1
            break
        sw = window_info(SETTINGS_TITLE)
        if sw:
            user32.PostMessageW(sw["hwnd"], WM_CLOSE, 0, 0)
            time.sleep(2.0)
    s["facts"]["「关掉设置窗口 → 紧接着再发请求」做了几轮"] = done
    report.check(s, "关掉设置窗口后紧接着再发请求，程序没有退出", died is None,
                 "" if died is None else f"第 {died} 轮退出：{app.exit_note()}")


def run_first_scale(report, app, out, profile_id, external, pre):
    """一台全新机器上只做一件事：启动 → 等横幅出来 → 第一次把系统缩放切到 150%。

    卡死只出现在登录后的第一次，每台机器只有一次机会，所以要靠多台机器并行来统计。
    pre 不为空时先切到 pre（如 125），再切 150，用来验证「第一次」这个条件。
    """
    if current_mode() != (1920, 1080) and (1920, 1080) in list_modes():
        set_resolution(1920, 1080)  # 1024x768 下系统不允许 150%
    start_scale = primary_monitor()["scale_percent"]
    app.launch(profile_id, "top-right")
    for n, percent in enumerate(([pre] if pre else []) + [150], start=1):
        print(f"\n== 全新机器 · 第 {n} 次改系统缩放 → {percent}%", flush=True)
        s = report.scenario(f"全新机器 · 这台机器上第 {n} 次改系统缩放 → {percent}%")
        stress_once(report, s, app, out / f"first-{n}-{percent}", percent, external)
        if s["facts"].get("改缩放后 3 秒主线程是否无响应") and s["facts"].get("卡住后多久恢复（秒；null = 300 秒内没有恢复）") is None:
            break  # 已经卡死且没恢复，后面的步骤没有意义
        if s["skipped"] is None and app.alive():
            close_then_request(report, s, app, out / f"first-{n}-{percent}", external, 6)
        if not app.alive():
            break
    app.kill()
    set_scale(start_scale)


# ── 主流程 ────────────────────────────────────────────────────────────────────
def probe_api(profile_id, ua="aoe4-overlay-smoke-test", origin=None):
    """脚本自己请求一次「最近一局」接口，只返回结果概要（状态码 / 错误）。"""
    url = f"https://aoe4world.com/api/v0/players/{profile_id}/games/last"
    headers = {"User-Agent": ua}
    if origin:
        headers["Origin"] = origin
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            body = json.loads(r.read().decode("utf-8"))
            return {"status": r.status, "hasGame": bool(body and body.get("teams"))}
    except urllib.error.HTTPError as e:
        return {"status": e.code}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def pick_profile():
    """从 aoe4world 单挑排行榜上取一个有最近对局的公开玩家。"""
    def get(url):
        req = urllib.request.Request(url, headers={"User-Agent": "aoe4-overlay-smoke-test"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    board = get("https://aoe4world.com/api/v0/leaderboards/rm_solo")
    for p in board.get("players", [])[:10]:
        try:
            game = get(f"https://aoe4world.com/api/v0/players/{p['profile_id']}/games/last")
        except Exception:
            continue
        if game and game.get("teams"):
            return p["profile_id"], p.get("name", ""), game.get("kind", "")
    raise RuntimeError("排行榜前 10 名里没有找到带最近对局的玩家")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--external-only", action="store_true",
                    help="只靠窗口矩形和截图判断横幅有没有画出来，不用程序的诊断导出（用来测没有这个功能的旧版本）")
    ap.add_argument("--scale-stress", type=int, default=0, metavar="N",
                    help="只做一件事：把「切一次分辨率 → 启动 → 运行中把系统缩放改成 150%」重复 N 轮，看程序是否还响应")
    ap.add_argument("--first-scale", action="store_true",
                    help="只做一件事：启动后第一次把系统缩放切到 150%，看程序是否还响应（每台全新机器只有一次机会）")
    ap.add_argument("--pre-scale", type=int, default=0, metavar="PERCENT",
                    help="配合 --first-scale：先切到这个缩放，再切 150%")
    ap.add_argument("--close-race", type=int, default=0, metavar="N",
                    help="只做一件事：重复 N 轮「关掉设置窗口 → 紧接着再向程序发请求」，看程序会不会退出")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = Report()
    wv = sys.getwindowsversion()
    env = {"系统": {"major": wv.major, "minor": wv.minor, "build": wv.build},
           "初始显示": primary_monitor(), "可用分辨率": sorted(list_modes().keys())}
    print("环境:", json.dumps(env, ensure_ascii=False), flush=True)

    try:
        profile_id, profile_name, kind = pick_profile()
    except Exception as e:  # 接口不通属于环境问题，要和程序本身的问题分开
        (out / "results.json").write_text(json.dumps({"env": env, "infra_error": str(e)}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"::error::aoe4world 接口不可用，无法测试：{e}")
        return 2
    env["测试用玩家"] = {"profile_id": profile_id, "name": profile_name, "最近对局类型": kind}
    print(f"测试用玩家: {profile_id} {profile_name} ({kind})", flush=True)

    app = App(args.exe, out)
    try:
        if args.close_race > 0:
            env["模式"] = f"关掉设置窗口后紧接着再发请求 × {args.close_race} 轮" + ("（只做外部检查）" if args.external_only else "")
            run_close_race(report, app, out, profile_id, args.external_only, args.close_race)
        elif args.first_scale:
            env["模式"] = "全新机器上第一次改系统缩放" + (f"（先切 {args.pre_scale}%）" if args.pre_scale else "") + ("（只做外部检查）" if args.external_only else "")
            run_first_scale(report, app, out, profile_id, args.external_only, args.pre_scale)
        elif args.scale_stress > 0:
            env["模式"] = f"运行中改缩放压力测试 {args.scale_stress} 轮" + ("（只做外部检查）" if args.external_only else "")
            run_scale_stress(report, app, out, profile_id, args.scale_stress, args.external_only)
        elif args.external_only:
            env["模式"] = "只做外部检查"
            run_external(report, app, out, profile_id)
        else:
            run_all(report, app, out, profile_id, env)
    except Exception:
        s = report.scenario("脚本异常")
        report.check(s, "测试脚本运行完整", False, traceback.format_exc())
    finally:
        app.kill()

    failed = report.failed()
    (out / "results.json").write_text(json.dumps({"env": env, "scenarios": report.scenarios}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    write_summary(out, env, report, failed)
    return 1 if failed else 0


def run_all(report, app, out, profile_id, env):
    # ── A：初始分辨率与缩放 ──
    rendered_any = False
    base = grab()
    base.save(out / "A-baseline.png")
    for position in ("top-center", "top-left", "top-right"):
        print(f"\n== A · {position}", flush=True)
        s = report.scenario(f"A · 初始显示模式 · {position}")
        d = out / f"A-{position}"
        d.mkdir(exist_ok=True)
        app.launch(profile_id, position)
        verify_overlay(report, s, app, d, position, base)
        rendered_any = rendered_any or any(c["ok"] for c in s["checks"] if c["label"].startswith("横幅已渲染"))

    print("\n== A · 在线数据", flush=True)
    verify_remote_data(report, report.scenario("A · 在线数据（Tauri + WebView2 页面内实测）"), app, out / "A-remote-data")

    print("\n== A · 设置窗口", flush=True)
    verify_settings(report, report.scenario("A · 设置窗口"), app, out / "A-settings")

    if not rendered_any:
        # 三种对齐都没渲染出来：后面每个场景都只会再等到超时，没有意义
        s = report.scenario("B / C · 改分辨率、改缩放")
        s["skipped"] = "初始显示模式下横幅就没有渲染出来，其余场景不再执行（原因见上面各场景的「页面自检」）"
        print("  跳过:", s["skipped"], flush=True)
        return

    # ── B：运行中改分辨率（此时是右上对齐，原来的实现会留在旧位置甚至跑出屏幕）──
    print("\n== B · 运行中改分辨率", flush=True)
    s = report.scenario("B · 运行中改分辨率 · top-right（不重启）")
    before = current_mode()
    target = next((m for m in [(1920, 1080), (1600, 900), (1280, 720), (1366, 768), (1280, 1024)]
                   if m != before and m in list_modes()), None)
    if target is None:
        s["skipped"] = f"显示器没有可切换的其它分辨率（当前 {before}）"
    else:
        ok, why = set_resolution(*target)
        if not ok:
            s["skipped"] = f"改分辨率到 {target} 未生效：{why}"
        else:
            s["facts"]["分辨率变化"] = f"{before} → {target}"
            d = out / "B-resolution-top-right"
            d.mkdir(exist_ok=True)
            shot, win = verify_overlay(report, s, app, d, "top-right", None, timeout=60)
            app.kill()
            base = grab()
            base.save(out / "B-baseline.png")
            if win and shot:
                verify_pixels(report, s, d, shot, base, win)
            print("\n== B · 新分辨率下重新启动（整体缩放 100%）", flush=True)
            s2 = report.scenario("B · 新分辨率 · top-center · 整体缩放 100%")
            d2 = out / "B-top-center-zoom100"
            d2.mkdir(exist_ok=True)
            app.launch(profile_id, "top-center", zoom=100)
            verify_overlay(report, s2, app, d2, "top-center", base)
    if s["skipped"]:
        print("  跳过:", s["skipped"], flush=True)
        base = grab() if not app.alive() else base

    # ── C：运行中改系统缩放 ──
    start_scale = primary_monitor()["scale_percent"]
    for percent in (150, 125):
        if percent == start_scale:
            continue
        print(f"\n== C · 运行中把系统缩放改成 {percent}%", flush=True)
        s = report.scenario(f"C · 运行中改系统缩放 {start_scale}% → {percent}% · top-right（不重启）")
        app.launch(profile_id, "top-right")
        d0 = out / f"C-{percent}-before"
        d0.mkdir(exist_ok=True)
        wait_for(app, d0, "top-right", 90)
        ok, why = set_scale(percent)
        if not ok:
            s["skipped"] = f"改缩放未生效：{why}"
            print("  跳过:", s["skipped"], flush=True)
            set_scale(start_scale)
            continue
        s["facts"]["缩放变化"] = why
        d = out / f"C-{percent}-live-top-right"
        d.mkdir(exist_ok=True)
        shot, win = verify_overlay(report, s, app, d, "top-right", None, timeout=60, need_scale=percent / 100)
        app.kill()
        base_c = grab()
        base_c.save(out / f"C-{percent}-baseline.png")
        if win and shot:
            verify_pixels(report, s, d, shot, base_c, win)
        live_client = win["client"] if win else None
        for position in ("top-center", "top-left", "top-right"):
            print(f"\n== C · {percent}% 下重新启动 · {position}", flush=True)
            s2 = report.scenario(f"C · 系统缩放 {percent}% · {position}")
            d2 = out / f"C-{percent}-{position}"
            d2.mkdir(exist_ok=True)
            app.launch(profile_id, position)
            _, win2 = verify_overlay(report, s2, app, d2, position, base_c, need_scale=percent / 100)
            if position == "top-right" and live_client and win2:
                # 运行中改缩放后收敛到的窗口，应当和在新缩放下全新启动的一模一样
                c2 = win2["client"]
                report.check(s, "运行中改缩放后的窗口大小与重新启动后一致",
                             abs(live_client["width"] - c2["width"]) <= 1 and abs(live_client["height"] - c2["height"]) <= 1,
                             f'运行中改 {live_client["width"]}x{live_client["height"]}，重新启动 {c2["width"]}x{c2["height"]}')
        print(f"\n== C · {percent}% 下的设置窗口", flush=True)
        verify_settings(report, report.scenario(f"C · 系统缩放 {percent}% · 设置窗口"), app, out / f"C-{percent}-settings")
        app.kill()
        set_scale(start_scale)

    # ── D：运行中重启资源管理器（任务栏重建）──
    print("\n== D · 运行中重启资源管理器", flush=True)
    app.launch(profile_id, "top-right")
    verify_explorer_restart(report, report.scenario("D · 运行中重启资源管理器 · top-right（不重启程序）"), app, out / "D-explorer-restart", False)
    app.kill()


def write_summary(out, env, report, failed):
    lines = ["# 冒烟测试结果", ""]
    v = env.get("系统", {})
    disp = env["初始显示"]
    lines.append(f"- 系统内部版本：{v.get('major')}.{v.get('minor')}.{v.get('build')}")
    lines.append(f"- 初始显示：{disp['monitor']['width']}x{disp['monitor']['height']} @ {disp['scale_percent']}%")
    lines.append(f"- 测试用玩家（aoe4world 排行榜公开数据）：{env['测试用玩家']['profile_id']} {env['测试用玩家']['name']}")
    total = sum(len(s["checks"]) for s in report.scenarios)
    if env.get("模式"):
        lines.append(f"- 模式：{env['模式']}")
    lines.append(f"- 断言：共 {total} 条，失败 {len(failed)} 条")
    lines.append("")
    for s in report.scenarios:
        if s["skipped"]:
            lines += [f"## ⏭ {s['name']}", "", f"跳过：{s['skipped']}", ""]
            continue
        bad = [c for c in s["checks"] if not c["ok"]]
        lines += [f"## {'❌' if bad else '✅'} {s['name']}", ""]
        for k, val in s["facts"].items():
            lines.append(f"- {k}：`{json.dumps(val, ensure_ascii=False) if not isinstance(val, str) else val}`")
        lines.append("")
        for c in s["checks"]:
            lines.append(f"- {'✅' if c['ok'] else '❌'} {c['label']} {('— ' + c['detail']) if c['detail'] else ''}")
        lines.append("")
    text = "\n".join(lines)
    (out / "summary.md").write_text(text, encoding="utf-8")
    gh = os.environ.get("GITHUB_STEP_SUMMARY")
    if gh:
        with open(gh, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    for name, c in failed:
        print(f"::error::{name}: {c['label']} {c['detail'][:300]}")


if __name__ == "__main__":
    sys.exit(main())
