"""MaaCore 的最小本机绑定，不注入游戏，不提供任意点击接口。"""
import ctypes as c
from io import BytesIO
import json
import os
from threading import Condition
from PIL import Image, ImageStat
from game_window import MAA, RUNTIME, identity, require_game, is_admin

PTR, BOOL, U64, STR, INT = c.c_void_p, c.c_uint8, c.c_uint64, c.c_char_p, c.c_int32
CALLBACK = c.CFUNCTYPE(None, INT, STR, PTR)
# MaaCore v6.23.5 AsstWin32InputMethodEnum。触控只用于公招，键盘仍走 SendMessage。
WGC, PRINT_WINDOW, SEND_MESSAGE = 2, 16, 2
POST_MESSAGE_WINDOW_POS = 1 << 8
ANCHORED_TOUCH = 1 << 10


def bind(dll, name, result, *params):
    method = getattr(dll, "Asst" + name)
    method.argtypes, method.restype = params, result
    return method


class MaaClient:
    def __init__(self):
        self.handle = None
        self.method = PRINT_WINDOW if is_admin() else WGC
        self.mouse_method = POST_MESSAGE_WINDOW_POS
        self.target = None
        self.events = {}
        self.lock = Condition()
        self.callback = CALLBACK(self.on_event)
        self.dll_path = os.add_dll_directory(str(MAA))
        self.control = c.WinDLL(str(MAA / "MaaWin32ControlUnit.dll"))
        dll = self.dll = c.WinDLL(str(MAA / "MaaCore.dll"))
        self.version = bind(dll, "GetVersion", STR)().decode()
        self.create = bind(dll, "CreateEx", PTR, CALLBACK, PTR)
        self.destroy = bind(dll, "Destroy", None, PTR)
        self.attach = bind(dll, "AsyncAttachWindow", INT, PTR, PTR, U64, U64, U64, BOOL)
        self.connected = bind(dll, "Connected", BOOL, PTR)
        self.capture = bind(dll, "AsyncScreencap", INT, PTR, BOOL)
        self.image = bind(dll, "GetImage", U64, PTR, PTR, U64)
        self.append = bind(dll, "AppendTask", INT, PTR, STR, STR)
        self.start = bind(dll, "Start", BOOL, PTR)
        self.stop = bind(dll, "Stop", BOOL, PTR)
        self.running = bind(dll, "Running", BOOL, PTR)
        log_dir = RUNTIME / ("core-" + str(os.getpid()))
        log_dir.mkdir(parents=True, exist_ok=True)
        if not bind(dll, "SetUserDir", BOOL, STR)(str(log_dir).encode()):
            raise RuntimeError("无法设置独立 MaaCore 日志目录。")
        self.load_resource = bind(dll, "LoadResource", BOOL, STR)
        for base in (MAA, MAA / "cache", MAA / "resource/platform_diff/PC"):
            if base.name == "cache" and not (base / "resource").is_dir():
                continue
            if not self.load_resource(str(base).encode()):
                raise RuntimeError(f"MAA 资源加载失败 {base}")

    def prepare_saria(self, phase):
        from saria import build_resources
        if self.handle:
            raise RuntimeError("须在绑定前加载塞雷娅任务。")
        base = RUNTIME / ("core-" + str(os.getpid())) / "saria"
        build_resources(MAA, base, phase)
        if not self.load_resource(str(base).encode()):
            raise RuntimeError("塞雷娅任务加载失败，未操作。")
        self.mouse_method = ANCHORED_TOUCH

    def prepare_recruit(self):
        from recruit_ui import build_recruit_ui
        if self.handle:
            raise RuntimeError("公招触控和识别资源须在绑定前设置。")
        base = RUNTIME / ("core-" + str(os.getpid())) / "recruit90"
        build_recruit_ui(MAA, base)
        if not self.load_resource(str(base).encode()):
            raise RuntimeError("加载公招 90% 界面资源失败，已取消操作。")
        self.mouse_method = ANCHORED_TOUCH

    def on_event(self, code, data, _):
        try:
            payload = json.loads(data or b"{}")
            what = payload.get("what", "")
            details = payload.get("details", {})
            with self.lock:
                if code == 4:
                    self.events["async"] = (payload.get("async_call_id"), details.get("ret"))
                    self.lock.notify_all()
                elif code == 2 and what in ("ResolutionInfo", "ScreencapCost"):
                    self.events[what] = details
                elif code in (0, 1, 10000):
                    self.events["failure"] = what or payload.get("taskchain") or f"MAA {code}"
                elif code == 10004:
                    self.events["stopped"] = True
                elif code == 10002:
                    self.events["completed"] = True
                elif code in (20001, 20002) and str(details.get("task", "")).startswith("Saria"):
                    self.events["progress"] = details["task"]
                    if code == 20002:
                        self.events.setdefault("steps", []).append(details["task"])
                elif code == 20000 and what == "RecruitError":
                    self.events["last_recruit_error"] = payload.get("why") or what
                elif code == 20002 and details.get("task") == "RecruitConfirm":
                    # 仅记录确认步骤执行次数，游戏实际倒计时仍须看画面。
                    self.events["confirm_actions"] = self.events.get("confirm_actions", 0) + 1
                elif code in (10003, 20003) and what:
                    self.events["progress"] = what
                    if what in ("Depot", "OperBox", "StageDrops", "RecruitResult",
                                "RecruitTagsDetected", "OperBoxInfo", "DepotInfo"):
                        self.events[what] = details
        except (ValueError, TypeError, AttributeError):
            pass

    def snapshot(self):
        with self.lock:
            return dict(self.events)

    def succeeded(self, call):
        with self.lock:
            if call <= 0:
                return False
            self.lock.wait_for(lambda: self.events.get("async", (None,))[0] == call, 3)
            return self.events.get("async") == (call, True)

    def close(self):
        if self.handle:
            if self.running(self.handle):
                self.stop(self.handle)
            self.destroy(self.handle)
            self.handle = self.target = None

    def connect(self):
        win = require_game()
        if self.handle and (identity(win) != self.target or not self.connected(self.handle)):
            self.close()
        if not self.handle:
            with self.lock:
                self.events.clear()
            self.handle = self.create(self.callback, None)
            if not self.handle:
                raise RuntimeError("MaaCore 未能创建实例。")
            call = self.attach(self.handle, win["hwnd"], self.method,
                               self.mouse_method, SEND_MESSAGE, 1)
            if not self.succeeded(call) or not self.connected(self.handle):
                self.close()
                raise RuntimeError("MaaCore 无法绑定 PC 游戏窗口，请检查游戏状态和权限。")
            self.target = identity(win)
        return win

    def screenshot(self):
        win = self.connect()
        call = self.capture(self.handle, 1)
        if not self.succeeded(call):
            raise RuntimeError("本次截图未获成功回执，未返回旧画面。")
        buf = c.create_string_buffer(16 * 1024 * 1024)
        count = self.image(self.handle, buf, len(buf))
        if not 0 < count <= len(buf) or self.target != identity(require_game()):
            raise RuntimeError("未获得有效图像，或游戏窗口已更换。")
        data = buf[:count]
        with Image.open(BytesIO(data)) as img:
            if img.format != "PNG" or img.width < 640 or img.height < 360:
                raise RuntimeError("截图格式或尺寸异常。")
            contrast = ImageStat.Stat(img.convert("L").resize((128,72))).stddev[0]
            if contrast < 2:
                raise RuntimeError("截图接近纯色，可能是黑屏或加载中，请恢复窗口重试。")
            info = dict(core=self.version, method="WGC" if self.method == WGC else "PrintWindow", window=win,
                        image_size=img.size, contrast=round(contrast, 1),
                        cost_ms=self.snapshot().get("ScreencapCost"))
        return info, data

    def submit(self, task, params):
        if not self.handle or self.target != identity(require_game()):
            raise RuntimeError("游戏窗口已更换。")
        task_id = self.append(self.handle, task.encode(), json.dumps(params).encode())
        if task_id <= 0 or not self.start(self.handle):
            raise RuntimeError("MaaCore 拒绝创建或启动任务。")
        return task_id
