"""按任务保存 PNG。数据库只存索引和摘要，不接受外部文件路径。"""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import time
from PIL import Image
from database import DB, MB, uid, safe_path
from task_manager import task_row


def check_space(db=DB):
    if shutil.disk_usage(db.root).free < db.config["storage"]["minimum_free_space_mb"] * MB:
        raise RuntimeError("磁盘空间不足，未开始需要新增截图的操作。")


def image_path(db, row):
    if not all(re.fullmatch("[0-9a-f]{24}", row[k]) for k in ("id", "task_id")):
        raise ValueError("异常截图标识")
    path = Path(row["task_id"]) / (row["id"] + ".png")
    if path.as_posix() != row["path"]:
        raise ValueError("拒绝未登记的截图路径")
    return safe_path(db.root, db.images / path)


def validate(data):
    if len(data) > 16 * MB:
        raise ValueError("截图过大。")
    with Image.open(BytesIO(data)) as image:
        if image.format != "PNG" or image.width * image.height > 16_000_000:
            raise ValueError("截图必须为有效 PNG。")
        image.verify()


def save(task, data, kind="key", run="", pinned=False, db=DB):
    if kind not in {"initial", "key", "before", "after", "error", "result"}:
        raise ValueError("未知证据类型。")
    check_space(db)
    validate(data)
    key = uid()
    row = dict(id=key, task_id=task, path=f"{task}/{key}.png")
    dest = image_path(db, row)
    with db.tx(True) as c:
        task_row(c, task)
        step = None
        if run:
            ref = c.execute(
                "SELECT step_id FROM task_runs WHERE task_id=? AND id=?", (task, run)
            ).fetchone()
            if not ref:
                raise ValueError("运行与任务不匹配。")
            step = ref[0]
        c.execute(
            "INSERT INTO screenshots VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                key,
                task,
                step,
                run or None,
                kind,
                row["path"],
                len(data),
                sha256(data).hexdigest(),
                int(pinned),
                "writing",
                time.time(),
            ),
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = safe_path(db.root, dest.with_suffix(".part"))
    with temp.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, dest)
    with db.tx(True) as c:
        c.execute("UPDATE screenshots SET state='ready' WHERE id=?", (key,))
    return key


def images(task, page=1, db=DB):
    if page < 1:
        raise ValueError("页码从 1 开始。")
    with db.tx() as c:
        task_row(c, task)
        rows = c.execute(
            """SELECT id,kind,run_id,step_id,size,pinned,state,created FROM screenshots
            WHERE task_id=? ORDER BY created DESC,rowid DESC LIMIT 41 OFFSET ?""",
            (task, (page - 1) * 40),
        ).fetchall()
    return dict(images=[dict(r) for r in rows[:40]], has_more=len(rows) > 40)


def read(task, key, db=DB):
    with db.tx() as c:
        row = c.execute(
            "SELECT * FROM screenshots WHERE task_id=? AND id=?", (task, key)
        ).fetchone()
    if not row or row["state"] != "ready":
        raise ValueError("截图不存在、已清理或尚未写完。")
    path = image_path(db, row)
    if not path.is_file() or path.stat().st_size != row["size"]:
        raise RuntimeError("历史截图缺失或尺寸异常，不能作为已验证依据。")
    data = path.read_bytes()
    if sha256(data).hexdigest() != row["digest"]:
        raise RuntimeError("历史截图已变化，拒绝作为依据。")
    return data


def reconcile(db=DB):
    """只恢复已登记写入。未知文件仅报告，不自动删除。"""
    now = time.time()
    with db.tx() as c:
        rows = c.execute("SELECT * FROM screenshots WHERE state!='deleted'").fetchall()
    known = set()
    bad = 0
    for r in rows:
        try:
            path = image_path(db, r)
            known.add(path)
            if r["state"] == "writing" and now - r["created"] < 300:
                continue
            part = safe_path(db.root, path.with_suffix(".part"))
            if not path.exists() and r["state"] == "writing" and part.is_file():
                if (
                    part.stat().st_size == r["size"]
                    and sha256(part.read_bytes()).hexdigest() == r["digest"]
                ):
                    os.replace(part, path)
            state = "ready" if path.is_file() and path.stat().st_size == r["size"] else "missing"
            if (
                state == "ready"
                and r["state"] != "ready"
                and sha256(path.read_bytes()).hexdigest() != r["digest"]
            ):
                state = "missing"
            if state != "ready":
                bad += 1
            if state != r["state"]:
                with db.tx(True) as c:
                    c.execute(
                        "UPDATE screenshots SET state=? WHERE id=? AND state=?",
                        (state, r["id"], r["state"]),
                    )
        except (OSError, ValueError):
            bad += 1
    orphan = 0
    for path in managed_files(db.root, db.images):
        if path.suffix == ".png" and path not in known:
            orphan += 1
    return dict(missing=bad, unindexed=orphan)


def managed_files(root, folder):
    try:
        for p in safe_path(root, folder).iterdir():
            try:
                safe_path(root, p)
                if p.is_dir():
                    yield from managed_files(root, p)
                elif p.is_file():
                    yield p
            except (OSError, ValueError):
                continue
    except (OSError, ValueError):
        return
