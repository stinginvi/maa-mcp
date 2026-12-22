"""清理仅允许已登记证据和已知临时文件。目录本身及其父路径不允许为链接。"""

from hashlib import sha256
import logging
import re
import secrets
import threading
import time

import psutil
from database import DB, MB, DAY, encode, exclusive, safe_path
from screenshot_manager import image_path, managed_files, reconcile
from task_manager import BUSY, recover

LOG = logging.getLogger(__name__)
CORE = re.compile(r"core-([1-9][0-9]*)")
RAW = re.compile(r"debug/(?:[A-Za-z0-9_-]+/)*\d{4}\.\d\d\.\d\d-\d\d\.\d\d\.\d\d\.\d+_raw\.png")
TEMPLATE = re.compile(
    r"(?:saria|recruit90)/resource/(?:tasks/tasks\.json|template/(?:Saria90|Recruit)[a-zA-Z0-9_]+\.png)"
)
STOP = re.compile("stop-([a-f0-9]{24})")


def ended(db, directory, active):
    match = CORE.fullmatch(directory.name)
    if not match or int(match[1]) in active:
        return False
    try:
        safe_path(db.root, directory)
        pid = int(match[1])
        if psutil.pid_exists(pid):
            # 旧 PID 复用时同样跳过，绝不删除仍有同号进程的目录。
            return False
        return True
    except (ValueError, OSError, psutil.Error):
        return False


def due(row, now, cfg):
    key = {
        "completed": "completed_task_days",
        "cancelled": "cancelled_task_days",
        "failed": "failed_task_days",
    }.get(row["task_state"])
    return (
        key
        and row["ended"]
        and not row["pinned"]
        and row["state"] == "ready"
        and max(row["ended"], row["created"]) <= now - cfg[key] * DAY
    )


EVIDENCE = """SELECT s.*, t.state AS task_state,t.ended FROM screenshots s
              JOIN tasks t ON t.id=s.task_id WHERE s.state='ready' AND s.pinned=0"""


def candidates(db, now, automatic):
    cfg = db.config["cleanup"]
    with db.tx() as c:
        rows = c.execute(EVIDENCE).fetchall()
        active = {
            r["pid"] for r in c.execute("SELECT pid,state FROM task_runs") if r["state"] in BUSY
        }
        inactive = {
            r[0]
            for r in c.execute(
                "SELECT id FROM task_runs WHERE state NOT IN ('starting','running','stopping','authorizing')"
            )
        }
        installed = float(
            c.execute("SELECT value FROM metadata WHERE key='installed'").fetchone()[0]
        )
    eligible, ordinary, logs = {}, [], []
    total = 0
    for p in managed_files(db.root, db.runtime):
        try:
            st = p.stat()
        except OSError:
            continue
        total += st.st_size
        if automatic and st.st_mtime < installed:
            continue  # 升级前留下的文件只在人工预览并确认后处理
        rel = p.relative_to(db.runtime)
        token = STOP.fullmatch(rel.as_posix())
        if token and token[1] in inactive and now - st.st_mtime > DAY:
            eligible[p] = ("stop", st, None)
            continue
        if len(rel.parts) < 2 or not ended(db, db.runtime / rel.parts[0], active):
            continue
        sub = "/".join(rel.parts[1:])
        if TEMPLATE.fullmatch(sub):
            eligible[p] = ("template", st, None)
        elif RAW.fullmatch(sub):
            ordinary.append((st.st_mtime, p, st))
        elif re.fullmatch(r"debug/asst(?:\.\d+)?\.log", sub):
            logs.append((st.st_mtime, p, st))
    for i, (mtime, p, st) in enumerate(sorted(ordinary, reverse=True)):
        if i >= cfg["debug_screenshot_limit"] or now - mtime >= cfg["debug_screenshot_days"] * DAY:
            eligible[p] = ("debug", st, None)
    for mtime, p, st in logs:
        if now - mtime >= cfg["log_retention_days"] * DAY:
            eligible[p] = ("log", st, None)
    total -= sum(st.st_size for _, st, _ in eligible.values())
    for _, p, st in sorted(ordinary + logs):
        if total <= cfg["runtime_limit_mb"] * MB:
            break
        if p not in eligible:
            eligible[p] = ("capacity", st, None)
            total -= st.st_size
    for r in rows:
        if not due(r, now, cfg):
            continue
        try:
            p = image_path(db, r)
            st = p.stat()
            if (
                st.st_size == r["size"]
                and st.st_size <= 16 * MB
                and sha256(p.read_bytes()).hexdigest() == r["digest"]
            ):
                eligible[p] = ("evidence", st, r["id"])
        except (OSError, ValueError):
            continue
    return eligible


def remove_file(db, path, entry, now):
    reason, old, key = entry
    safe_path(db.root, path)
    st = path.stat()
    if (st.st_ino, st.st_mtime_ns, st.st_size) != (old.st_ino, old.st_mtime_ns, old.st_size):
        return False
    if key:
        with db.tx(True) as c:
            row = c.execute(EVIDENCE + " AND s.id=?", (key,)).fetchone()
            if not row or not due(row, now, db.config["cleanup"]) or image_path(db, row) != path:
                return False
            path.unlink()
            c.execute("UPDATE screenshots SET state='deleted' WHERE id=?", (key,))
    else:
        rel = path.relative_to(db.runtime)
        if reason != "stop" and not ended(db, db.runtime / rel.parts[0], set()):
            return False
        path.unlink()
        if reason != "stop":
            for folder in path.parents:
                if folder == db.runtime:
                    break
                try:
                    safe_path(db.root, folder).rmdir()  # 只删除刚清空的目录
                except OSError:
                    break
    return True


def clean(db=DB, *, apply=False, automatic=False, expected=None):
    db.init()
    with exclusive(db.root, "cleanup.lock"):
        now = time.time()
        entries = candidates(db, now, automatic)
        plan = sorted(
            (p.relative_to(db.root).as_posix(), why, st.st_size, st.st_mtime_ns, st.st_ino)
            for p, (why, st, _) in entries.items()
        )
        cutoff = now - db.config["cleanup"]["execution_log_days"] * DAY
        with db.tx() as c:
            n, last = c.execute(
                "SELECT COUNT(*),MAX(seq) FROM execution_logs WHERE created<?", (cutoff,)
            ).fetchone()
        fingerprint = sha256(encode([plan, n, last]).encode()).hexdigest()
        result = dict(
            preview=not apply,
            count=len(plan),
            bytes=sum(x[2] for x in plan),
            old_events=n,
            files=[x[0] for x in plan[:100]],
            omitted_files=max(0, len(plan) - 100),
            fingerprint=fingerprint,
        )
        if not apply:
            return result
        if not automatic and fingerprint != expected:
            raise ValueError("清单已变化，请重新预览。")
        removed = freed = 0
        for p, entry in entries.items():
            try:
                if remove_file(db, p, entry, now):
                    removed += 1
                    freed += entry[1].st_size
            except (OSError, ValueError):
                continue
        with db.tx(True) as c:
            c.execute("DELETE FROM execution_logs WHERE created<? AND seq<=?", (cutoff, last or 0))
            c.execute("INSERT OR REPLACE INTO metadata VALUES('last_cleanup',?)", (str(now),))
            c.execute(
                "INSERT INTO execution_logs(run_id,event,detail,created) VALUES(NULL,'cleanup',?,?)",
                (encode(dict(files=removed, bytes=freed)), now),
            )
        result.update(removed=removed, freed=freed, skipped=len(plan) - removed, **reconcile(db))
        return result


class Maintenance:
    def __init__(self, db=DB):
        self.db = db
        self.pending = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None

    def manual(self, confirmation=""):
        with self.lock:
            if not confirmation:
                report = clean(self.db)
                token = secrets.token_hex(12)
                self.pending = (token, time.monotonic() + 120, report["fingerprint"])
                return dict(**report, confirmation=token, valid_seconds=120)
            saved, self.pending = self.pending, None
            if not saved or saved[1] < time.monotonic() or confirmation != saved[0]:
                raise ValueError("清理预览无效。")
            return clean(self.db, apply=True, expected=saved[2])

    def tick(self):
        db = self.db
        recover(db)
        cfg = db.config["cleanup"]
        if not cfg["enabled"]:
            return
        with db.tx() as c:
            meta = dict(c.execute("SELECT key,value FROM metadata"))
            recent = (
                c.execute(
                    "SELECT MAX(updated) FROM task_runs WHERE state NOT IN ('authorizing','starting','running','stopping')"
                ).fetchone()[0]
                or 0
            )
        last = float(meta.get("last_cleanup", meta["installed"]))
        if time.time() - last >= cfg["interval_hours"] * 3600 or recent > last:
            clean(db, apply=True, automatic=True)

    def _loop(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except BlockingIOError:
                pass
            except Exception:
                LOG.exception("维护暂时跳过")
            self.stop.wait(15)

    def start(self):
        self.stop.clear()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=5)
