"""串行处理读图请求。子进程仅接收单字节指令，用独立管道返回元数据和 PNG。"""

import json
import os
from pathlib import Path
from queue import Queue, Empty
import struct
import subprocess
import sys
import threading
import time
import psutil

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from game_window import CONFIG, ROOT

HEADER = struct.Struct(">II")


def child():
    # 在加载原生库之前隔离原生 stdout，以免破坏帧边界。
    import ctypes
    import msvcrt

    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    ctypes.windll.kernel32.SetStdHandle(-11, ctypes.c_void_p(msvcrt.get_osfhandle(2)))
    from maa_client import MaaClient

    client = None
    while sys.stdin.buffer.read(1) == b"S":
        try:
            if client is None:
                client = MaaClient()
            try:
                info, png = client.screenshot()
                info["capture_pid"] = os.getpid()
            finally:
                client.close()
        except Exception as error:
            info, png = {"error": str(error)}, b""
        payload = json.dumps(info).encode()
        out.write(HEADER.pack(len(payload), len(png)))
        out.write(payload)
        out.write(png)
        out.flush()


def receive(pipe, result):
    try:
        count, size = HEADER.unpack(pipe.read(HEADER.size))
        if not 0 < count <= 65536 or size > 16 * 1024 * 1024:
            raise ValueError("截图响应大小异常。")
        header = json.loads(pipe.read(count))
        png = pipe.read(size)
        if len(png) != size:
            raise EOFError("图片不完整")
        result.put((header, png))
    except Exception as error:
        result.put(error)


class Capture:
    def __init__(self, options=None, command=None):
        self.config = CONFIG["capture"] if options is None else options
        self.cmd = command or [sys.executable, "-I", "-B", str(Path(__file__).resolve())]
        self.process = None
        self.lock = threading.RLock()
        self.timer = None
        self.last = 0
        self.child_pid = None

    @property
    def pid(self):
        with self.lock:
            if self.process and self.process.poll() is None:
                return self.child_pid or self.process.pid
            return None

    def _idle(self, stamp):
        with self.lock:
            if self.process and self.last == stamp:
                delay = self.config["idle_timeout_seconds"] - (time.monotonic() - self.last)
                if delay <= 0:
                    self.close()
                else:
                    self._schedule(delay)

    def _schedule(self, delay):
        self.timer = threading.Timer(delay, self._idle, args=(self.last,))
        self.timer.daemon = True
        self.timer.start()

    def read(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
            if not self.process or self.process.poll() is not None:
                self.close()
                self.process = subprocess.Popen(
                    self.cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd=ROOT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            try:
                self.process.stdin.write(b"S")
                self.process.stdin.flush()
                result = Queue()
                threading.Thread(
                    target=receive, args=(self.process.stdout, result), daemon=True
                ).start()
                try:
                    pair = result.get(timeout=self.config["request_timeout_seconds"])
                except Empty:
                    raise TimeoutError("截图超时，子进程已回收。") from None
                if isinstance(pair, Exception):
                    raise RuntimeError("截图进程意外退出或响应无效。") from pair
                info, png = pair
                if "error" in info:
                    raise RuntimeError(info["error"])
                if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise RuntimeError("截图子进程未返回有效图片。")
                self.child_pid = info["capture_pid"]
                self.last = time.monotonic()
                if self.config["idle_release_enabled"]:
                    self._schedule(self.config["idle_timeout_seconds"])
                return info, png
            except Exception:
                self.close()
                raise

    def close(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            p, self.process = self.process, None
            self.child_pid = None
            if p is None:
                return
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                # Windows 虚拟环境可能额外启动一个 Python 转发进程。
                if p.poll() is None:
                    try:
                        for sub in psutil.Process(p.pid).children(recursive=True):
                            try:
                                sub.kill()
                            except psutil.NoSuchProcess:
                                pass
                    except psutil.NoSuchProcess:
                        pass
                    p.kill()
                p.wait(timeout=3)
            p.stdout.close()


if __name__ == "__main__":
    child()
