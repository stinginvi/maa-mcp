"""每次操作使用独立短连接，不在游戏操作、UAC 或截图期间持有事务。"""

from contextlib import contextmanager, closing
import copy
import json
import msvcrt
from pathlib import Path
import secrets
import sqlite3
import stat
import threading
import time

from game_window import CONFIG, ROOT

MB = 1024 * 1024
DAY = 86400


def uid():
    return secrets.token_hex(12)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def safe_path(base, path):
    """限制为项目内的真实子路径。拒绝 NTFS 重解析点及有多个硬链接的文件。"""
    path = Path(path)
    rel = path.relative_to(base)
    if not rel.parts or ".." in rel.parts:
        raise ValueError("越界路径")
    cur = base
    for part in rel.parts:
        if ":" in part or part.endswith((" ", ".")):
            raise ValueError("异常文件名")
        cur = cur / part
        try:
            s = cur.lstat()
        except FileNotFoundError:
            break
        if (
            getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or stat.S_ISLNK(s.st_mode)
            or (stat.S_ISREG(s.st_mode) and s.st_nlink != 1)
        ):
            raise ValueError("跳过链接")
    if not path.resolve().is_relative_to(base):
        raise ValueError("越界路径")
    return path


@contextmanager
def exclusive(root, name, wait=0):
    lock = safe_path(root, root / "runtime" / name)
    lock.parent.mkdir(exist_ok=True)
    with lock.open("a+b") as f:
        deadline = time.monotonic() + wait
        while True:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise BlockingIOError(f"{name} 正在使用") from exc
                time.sleep(0.05)
        yield


class Store:
    def __init__(self, root=ROOT, config=CONFIG):
        self.root = Path(root).resolve()
        self.config = copy.deepcopy(config)
        self.data = self.root / "data"
        self.runtime = self.root / "runtime"
        self.images = self.data / "screenshots"
        self.path = self.root / config["database"]["path"]
        for section in ("database", "capture", "cleanup", "storage"):
            for key, value in self.config[section].items():
                if type(value) in (int, float) and value <= 0:
                    raise ValueError(f"{section}.{key} 应为正数。")
        if self.path.parent != self.data or self.path.suffix != ".db":
            raise ValueError("数据库必须是 data 目录下的 .db 文件")
        self._lock = threading.Lock()
        self._ready = False

    def connect(self):
        for suffix in ("", "-shm", "-wal", "-journal"):
            path = self.path.with_name(self.path.name + suffix)
            # 最后一个连接退出时 SQLite 会删除 WAL 和共享内存文件。
            # Windows 此时可能短暂解析到 NTFS 的待删除目录。重新完整检查，绝不使用该路径。
            for attempt in range(5):
                try:
                    safe_path(self.root, path)
                    break
                except (ValueError, FileNotFoundError, PermissionError):
                    if not suffix or attempt == 4:
                        raise
                    time.sleep(0.01)
        ms = int(self.config["database"]["busy_timeout_ms"])
        conn = sqlite3.connect(self.path, timeout=ms / 1000, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init(self):
        from migrations import migrate

        with self._lock:
            if self._ready:
                return
            with exclusive(self.root, "migration.lock", 15):
                for path in (self.data, self.images, self.data / "backups"):
                    safe_path(self.root, path).mkdir(exist_ok=True)
                safe_path(self.root, self.path)
                with closing(self.connect()) as conn:
                    migrate(self, conn)
            self._ready = True

    @contextmanager
    def tx(self, write=False):
        self.init()
        if not self.path.is_file():
            raise RuntimeError("数据库不可用，已停止读写。")
        with closing(self.connect()) as conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise


DB = Store()
