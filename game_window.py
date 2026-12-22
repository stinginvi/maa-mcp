"""只匹配已配置的鹰角游戏本体，不连接同名启动器。"""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import tomllib
import psutil

ROOT = Path(__file__).resolve().parent
CONFIG = tomllib.loads((ROOT / "config.toml").read_text("utf-8"))
MAA = Path(CONFIG["maa_dir"])
GAME = Path(CONFIG["game_exe"])
RUNTIME = ROOT / "runtime"
USER = c.WinDLL("user32", use_last_error=True)
USER.SetProcessDpiAwarenessContext(c.c_void_p(-4))
USER.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
USER.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
USER.IsWindowVisible.argtypes = [w.HWND]
USER.IsIconic.argtypes = [w.HWND]
USER.GetClientRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
ENUM = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
USER.EnumWindows.argtypes = [ENUM, w.LPARAM]


def is_admin():
    return bool(c.windll.shell32.IsUserAnAdmin())


def gui_running():
    return any((p.info["name"] or "").lower() == "maa.exe"
               for p in psutil.process_iter(["name"], ad_value=""))


def game_window():
    candidates = []
    @ENUM
    def visit(hwnd, _):
        if USER.IsWindowVisible(hwnd):
            name = c.create_unicode_buffer(512)
            USER.GetWindowTextW(hwnd, name, len(name))
            if name.value == CONFIG["window_title"]:
                pid = w.DWORD()
                USER.GetWindowThreadProcessId(hwnd, c.byref(pid))
                candidates.append((hwnd, pid.value))
        return True

    if not USER.EnumWindows(visit, 0):
        raise c.WinError(c.get_last_error())
    matches = []
    for hwnd, pid in candidates:
        try:
            proc = psutil.Process(pid)
            if Path(proc.exe()) == GAME:
                rect = w.RECT()
                if USER.GetClientRect(hwnd, c.byref(rect)):
                    matches.append(dict(hwnd=hwnd, pid=pid, created=proc.create_time(),
                                        width=rect.right, height=rect.bottom,
                                        minimized=bool(USER.IsIconic(hwnd))))
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise RuntimeError("无法核实窗口进程，已停止连接。") from exc
    if len(matches) > 1:
        raise RuntimeError("找到多个游戏窗口，请只保留一个。")
    return matches[0] if matches else None


def identity(win):
    return (win["hwnd"], win["pid"], win["created"]) if win else None


def require_game():
    win = game_window()
    if not win:
        raise RuntimeError("未找到已配置的 Arknights.exe 游戏窗口，请先打开游戏。")
    if win["minimized"] or not win["width"]:
        raise RuntimeError("请先恢复游戏窗口。")
    if win["width"] < 1280 or abs(win["width"] * 9 - win["height"] * 16) > 16:
        raise RuntimeError("请将游戏画面设为 16:9，至少 1280×720。")
    return win
