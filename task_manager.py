"""一个长期目标可关联多次独立 Worker，每次只允许领取一次。"""

import json
import re
import time
import psutil

from database import DB, encode, uid

BUSY = {"authorizing", "starting", "running", "stopping"}
TERMINAL = {"completed", "cancelled", "failed"}
REVIEW = {"interrupted", "partial", "unconfirmed"}
MANUAL = {"pending", "planning", "paused", "waiting_confirm", "waiting_resource"} | TERMINAL
READY = {"pending", "planning", "waiting_confirm"}


def task_row(c, task):
    row = c.execute("SELECT * FROM tasks WHERE id=?", (task,)).fetchone()
    if not row:
        raise ValueError("找不到父任务。")
    return dict(row)


def create(name, target, account="unknown", db=DB):
    if not name.strip() or len(name) > 160 or not target.strip() or len(target) > 3000:
        raise ValueError("请填写任务名称及目标，长度上限分别为 160 和 3000。")
    if not re.fullmatch(r"[\w.-]{1,48}", account) or account == "legacy":
        raise ValueError("请使用本地账号别名，不能使用 legacy。")
    with db.tx(True) as c:
        return task_row(c, _new(c, name, target, account, False))


def _new(c, name, target, account, standalone):
    key, now = uid(), time.time()
    c.execute("INSERT OR IGNORE INTO accounts VALUES(?,?)", (account, now))
    c.execute(
        "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,NULL)",
        (key, account, name, target, "pending", standalone, now, now),
    )
    return key


def listing(account="", state="", page=1, db=DB):
    recover(db)
    if page < 1:
        raise ValueError("页码从 1 开始。")
    with db.tx() as c:
        rows = c.execute(
            """SELECT * FROM tasks WHERE (?='' OR account_id=?)
            AND (?='' OR state=?) ORDER BY updated DESC,id LIMIT 41 OFFSET ?""",
            (account, account, state, state, (page - 1) * 40),
        ).fetchall()
    return dict(tasks=[dict(r) for r in rows[:40]], has_more=len(rows) > 40)


def detail(task, page=1, db=DB):
    recover(db)
    if page < 1:
        raise ValueError("页码从 1 开始。")
    with db.tx() as c:
        result = task_row(c, task)
        rows = c.execute(
            """SELECT s.position,s.action,s.id AS step_id,s.state AS step_state,
                r.id AS run_id,r.state,r.updated,r.params FROM task_steps s
                LEFT JOIN task_runs r ON s.id=r.step_id WHERE s.task_id=?
                ORDER BY s.position DESC,r.created DESC LIMIT 41 OFFSET ?""",
            (task, (page - 1) * 40),
        ).fetchall()
        result.update(steps=[dict(r) for r in rows[:40]], has_more=len(rows) > 40)
        return result


def change(task, state, reason="", verified=False, db=DB):
    if state not in MANUAL or len(reason) > 2000:
        raise ValueError("不支持该手动状态或备注过长。")
    with db.tx(True) as c:
        old = task_row(c, task)
        if old["state"] == "running":
            raise ValueError("请先停止正在执行的任务并查询结果。")
        if old["state"] in TERMINAL and state != "pending":
            raise ValueError("结束的任务只能核实后重新设为 pending。")
        if old["state"] in REVIEW | TERMINAL or state in TERMINAL:
            if not verified or not reason.strip():
                raise ValueError("请先核实真实结果并提供原因和 verified=true。")
        if old["account_id"] == "legacy" and state in READY:
            raise ValueError("未知账号的旧记录只供回顾，请另建任务。")
        now = time.time()
        c.execute(
            "UPDATE tasks SET state=?,updated=?,ended=? WHERE id=?",
            (state, now, now if state in TERMINAL else None, task),
        )
        c.execute(
            "INSERT INTO task_memory VALUES(?,?,?,?,?)",
            (uid(), task, "status", f"{old['state']} → {state} {reason}", now),
        )
        return task_row(c, task)


def preview_target(task, db=DB):
    if not task:
        return None
    with db.tx() as c:
        row = task_row(c, task)
        if row["state"] not in READY or row["account_id"] == "legacy":
            raise ValueError("此任务不可执行。请先核实、恢复或创建新任务。")
        return row["account_id"], row["updated"]


def reserve(job, plan, target, parent="", step="", expected=None, db=DB):
    now = time.time()
    with db.tx(True) as c:
        if c.execute(
            "SELECT 1 FROM task_runs WHERE state IN ('authorizing','running','starting','stopping')"
        ).fetchone():
            raise RuntimeError("已有任务在执行或等待授权。")
        if parent:
            row = task_row(c, parent)
            if (
                row["state"] not in READY
                or row["account_id"] == "legacy"
                or expected != (row["account_id"], row["updated"])
            ):
                raise ValueError("任务已变更，请重新预览。")
        else:
            parent = _new(c, plan.kind, plan.describe(), "unknown", True)
        params = encode(dict(kind=plan.kind, stage=plan.stage, times=plan.times))
        if step:
            prev = c.execute(
                """SELECT s.state,r.params FROM task_steps s JOIN task_runs r ON r.step_id=s.id
                WHERE s.task_id=? AND s.id=? ORDER BY r.created DESC LIMIT 1""",
                (parent, step),
            ).fetchone()
            if not prev or prev["state"] == "completed" or params != prev["params"]:
                raise ValueError("重试步骤不存在、已经完成或参数变化。")
            c.execute("UPDATE task_steps SET state='authorizing',updated=? WHERE id=?", (now, step))
        else:
            step = uid()
            c.execute(
                """INSERT INTO task_steps SELECT ?,?,COALESCE(MAX(position),0)+1,?,?,?
                         FROM task_steps WHERE task_id=?""",
                (step, parent, plan.describe(), "authorizing", now, parent),
            )
        proc = psutil.Process()
        payload = dict(
            id=job,
            task=plan.kind,
            state="authorizing",
            parent_task_id=parent,
            step_id=step,
            summary=plan.describe(),
            target_window=target,
            updated=now,
        )
        c.execute(
            "INSERT INTO task_runs VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                job,
                parent,
                step,
                plan.kind,
                params,
                "authorizing",
                proc.pid,
                proc.create_time(),
                now,
                now,
                encode(payload),
            ),
        )
        c.execute("UPDATE tasks SET state='running',updated=? WHERE id=?", (now, parent))
        return payload


def claim(job, plan, target, db=DB):
    proc = psutil.Process()
    with db.tx(True) as c:
        row = c.execute("SELECT * FROM task_runs WHERE id=?", (job,)).fetchone()
        if not row or row["state"] != "authorizing" or time.time() - row["created"] > 120:
            raise RuntimeError("任务未登记、已过期或已领取。")
        record = json.loads(row["payload"])
        if tuple(record["target_window"]) != target or json.loads(row["params"]) != vars(plan):
            raise RuntimeError("执行参数或游戏窗口不匹配。")
        record.update(pid=proc.pid, created=proc.create_time())
        return _save(c, db, row, record, "starting", {})


def _sync_scan(c, account, kind, info, now):
    if account in ("unknown", "legacy") or kind not in ("Depot", "OperBox"):
        return
    scan = info.get(kind) or {}
    if not scan.get("done"):
        return
    if kind == "Depot":
        values = scan.get("data", {})
        if isinstance(values, str):
            try:
                values = json.loads(values)
            except ValueError:
                return
        if not isinstance(values, dict):
            return
        table = "inventory"
    else:
        values = {
            r["id"]: r for r in scan.get("own_opers", []) if isinstance(r, dict) and r.get("id")
        }
        table = "operators"
    if values:
        c.execute(f"DELETE FROM {table} WHERE account_id=?", (account,))
        c.executemany(
            f"INSERT INTO {table} VALUES(?,?,?,?)",
            [(account, k, encode(v), now) for k, v in values.items()],
        )


def _save(c, db, row, record, state, fields):
    now = time.time()
    parent, step = row["task_id"], row["step_id"]
    record.update(fields, state=state, updated=now)
    c.execute(
        "UPDATE task_runs SET state=?,pid=?,birth=?,payload=?,updated=? WHERE id=?",
        (state, record.get("pid"), record.get("created"), encode(record), now, row["id"]),
    )
    c.execute("UPDATE task_steps SET state=?,updated=? WHERE id=?", (state, now, step))
    c.execute(
        "INSERT INTO execution_logs(run_id,event,detail,created) VALUES(?,?,?,?)",
        (row["id"], state, str(fields.get("progress") or fields.get("reason") or "")[:1500], now),
    )
    task = task_row(c, parent)
    new = "running"
    if state not in BUSY:
        if state == "completed":
            new = "completed" if task["standalone"] else "waiting_confirm"
            _sync_scan(c, task["account_id"], row["kind"], fields.get("result", {}), now)
        elif state in REVIEW:
            new = state
        elif state == "cancelled":
            new = "cancelled" if task["standalone"] else "paused"
        else:
            new = "unconfirmed"
        if db.config["memory"]["save_task_summary"]:
            summary = dict(
                run_id=row["id"],
                step_id=step,
                action=record["summary"],
                outcome=state,
                note=fields.get("verification") or fields.get("reason") or "请以游戏实际状态为准。",
            )
            c.execute(
                "INSERT INTO task_memory VALUES(?,?,?,?,?)",
                (uid(), parent, "run", encode(summary), now),
            )
    c.execute(
        "UPDATE tasks SET state=?,updated=?,ended=? WHERE id=?",
        (new, now, now if new in TERMINAL else None, parent),
    )
    return record


def save_run(job, state, db=DB, **fields):
    with db.tx(True) as c:
        row = c.execute("SELECT * FROM task_runs WHERE id=?", (job,)).fetchone()
        if not row or row["state"] not in {"starting", "running", "stopping"}:
            raise RuntimeError("当前任务不可更新。")
        return _save(c, db, row, json.loads(row["payload"]), state, fields)


def cancel_pending(job, reason, db=DB):
    with db.tx(True) as c:
        row = c.execute(
            "SELECT * FROM task_runs WHERE id=? AND state='authorizing'", (job,)
        ).fetchone()
        if row:
            _save(c, db, row, json.loads(row["payload"]), "cancelled", dict(reason=reason))
            return True
    return False


def recover(db=DB):
    with db.tx() as c:
        active = c.execute(
            "SELECT * FROM task_runs WHERE state IN ('authorizing','running','starting','stopping')"
        ).fetchall()
    for row in active:
        try:
            alive = psutil.Process(row["pid"]).create_time() == row["birth"]
        except psutil.NoSuchProcess:
            alive = False
        except psutil.AccessDenied:
            continue
        if alive and not (row["state"] == "authorizing" and time.time() - row["created"] > 120):
            continue
        with db.tx(True) as c:
            same = c.execute(
                "SELECT * FROM task_runs WHERE id=? AND state=? AND updated=?",
                (row["id"], row["state"], row["updated"]),
            ).fetchone()
            if same:
                _save(
                    c,
                    db,
                    row,
                    json.loads(row["payload"]),
                    "interrupted",
                    dict(reason="进程中断或授权过期，须核实后再操作。"),
                )


def latest(job="", db=DB):
    recover(db)
    with db.tx() as c:
        row = (
            c.execute("SELECT payload FROM task_runs WHERE id=?", (job,)).fetchone()
            if job
            else c.execute(
                """SELECT payload FROM task_runs
                   ORDER BY (state IN ('authorizing','starting','running','stopping')) DESC,
                            created DESC,rowid DESC LIMIT 1"""
            ).fetchone()
        )
        return json.loads(row[0]) if row else {"state": "idle"}
