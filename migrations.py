"""结构版本、升级前在线备份及一次性导入旧回执。"""

from contextlib import closing
from hashlib import file_digest
import json
import re
import sqlite3
import time
from database import encode, uid, safe_path, exclusive

SCHEMA = """
CREATE TABLE accounts(id TEXT PRIMARY KEY, created REAL NOT NULL);
CREATE TABLE tasks(
 id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
 name TEXT NOT NULL, target TEXT NOT NULL, state TEXT NOT NULL,
 standalone INTEGER NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, ended REAL);
CREATE TABLE task_steps(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 position INTEGER NOT NULL, action TEXT NOT NULL, state TEXT NOT NULL,
 updated REAL NOT NULL, UNIQUE(task_id,position), UNIQUE(task_id,id));
CREATE TABLE task_runs(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL, step_id TEXT NOT NULL, kind TEXT NOT NULL,
 params TEXT NOT NULL, state TEXT NOT NULL, pid INTEGER, birth REAL, created REAL NOT NULL,
 updated REAL NOT NULL, payload TEXT NOT NULL,
 FOREIGN KEY(task_id,step_id) REFERENCES task_steps(task_id,id));
CREATE TABLE task_memory(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 category TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE screenshots(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), step_id TEXT, run_id TEXT REFERENCES task_runs(id),
 kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, digest TEXT NOT NULL,
 pinned INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, created REAL NOT NULL,
 FOREIGN KEY(task_id,step_id) REFERENCES task_steps(task_id,id));
CREATE TABLE operators(account_id TEXT NOT NULL REFERENCES accounts(id), item_id TEXT NOT NULL,
 data TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(account_id,item_id));
CREATE TABLE inventory(account_id TEXT NOT NULL REFERENCES accounts(id), item_id TEXT NOT NULL,
 data TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(account_id,item_id));
CREATE TABLE execution_logs(seq INTEGER PRIMARY KEY, run_id TEXT REFERENCES task_runs(id),
 event TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
INDEXES = """
CREATE UNIQUE INDEX only_active ON task_runs((1))
 WHERE state IN ('authorizing','starting','running','stopping');
CREATE INDEX runs_by_task ON task_runs(task_id,created);
CREATE INDEX tasks_by_account ON tasks(account_id,updated);
CREATE INDEX memory_by_task ON task_memory(task_id,created);
CREATE INDEX images_by_task ON screenshots(task_id,created);
CREATE INDEX logs_by_time ON execution_logs(created);
"""


def backup(db, conn):
    out = db.data / "backups" / f"schema-{time.time_ns()}.db"
    safe_path(db.root, out).touch(exist_ok=False)
    with closing(sqlite3.connect(out)) as dest:
        conn.backup(dest)
        if dest.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("升级备份校验失败")
    return out


def remember_backup(db, conn, path):
    """仅轮换本程序登记且内容未被替换的数据库备份。"""
    with path.open("rb") as f:
        digest = file_digest(f, "sha256").hexdigest()
    conn.execute("INSERT INTO metadata VALUES(?,?)", ("backup:" + path.name, digest))
    keep = db.config["database"]["backup_count"]
    rows = conn.execute(
        "SELECT key,value FROM metadata WHERE key LIKE 'backup:%' ORDER BY key DESC"
    ).fetchall()
    for key, expected in rows[keep:]:
        name = key.removeprefix("backup:")
        if not re.fullmatch(r"schema-\d{19}\.db", name):
            continue
        try:
            old = safe_path(db.root, db.data / "backups" / name)
            with old.open("rb") as f:
                if file_digest(f, "sha256").hexdigest() != expected:
                    continue
            old.unlink()
        except (OSError, ValueError):
            continue
        conn.execute("DELETE FROM metadata WHERE key=?", (key,))


def import_receipt(db, conn):
    path = db.runtime / "job.json"
    if not path.exists():
        return
    receipt = json.loads(safe_path(db.root, path).read_text("utf-8-sig"))
    if not re.fullmatch("[0-9a-f]{24}", receipt.get("id", "")):
        raise ValueError("原回执编号异常，保留原文件，请先核实。")
    state = receipt["state"]
    if state in ("authorizing", "starting", "running", "stopping"):
        state = "interrupted"
    now = float(receipt.get("updated", time.time()))
    task, step = uid(), uid()
    conn.execute("INSERT INTO accounts VALUES('legacy',?)", (now,))
    conn.execute(
        "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)",
        (
            task,
            "legacy",
            "迁移记录 · " + receipt["task"],
            receipt.get("summary", ""),
            "unconfirmed",
            1,
            now,
            now,
            None,
        ),
    )
    conn.execute(
        "INSERT INTO task_steps VALUES(?,?,?,?,?,?)", (step, task, 1, receipt["task"], state, now)
    )
    receipt.update(parent_task_id=task, step_id=step, state=state, legacy=True)
    conn.execute(
        "INSERT INTO task_runs VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            receipt["id"],
            task,
            step,
            receipt["task"],
            "{}",
            state,
            receipt.get("pid"),
            receipt.get("created"),
            now,
            now,
            encode(receipt),
        ),
    )
    conn.execute(
        "INSERT INTO task_memory VALUES(?,?,?,?,?)",
        (uid(), task, "migration", "旧版最近回执，账号未知，保留原执行状态，游戏结果待核实。", now),
    )


def migrate(db, conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > 2:
        raise RuntimeError("数据库版本过高，拒绝降级。")
    if version == 0 and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
        raise RuntimeError("拒绝覆盖未识别的数据库。")
    copy = backup(db, conn) if version == 1 else None
    if db.config["database"]["wal_enabled"]:
        conn.execute("PRAGMA journal_mode=WAL")
    if version == 2:
        return
    with exclusive(db.root, "worker.lock"):
        conn.execute("BEGIN IMMEDIATE")
        try:
            for sql in ((SCHEMA if version == 0 else "") + INDEXES).split(";"):
                if sql.strip():
                    conn.execute(sql)
            if version == 0:
                import_receipt(db, conn)
            conn.execute(
                "INSERT OR IGNORE INTO metadata VALUES('installed',?)", (str(time.time()),)
            )
            conn.execute("PRAGMA user_version=2")
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("迁移后关联校验失败")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    if copy:
        remember_backup(db, conn, copy)
