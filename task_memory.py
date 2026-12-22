"""人工和模型写入的摘要与实际执行回执区分保存。"""

import time
from database import DB, uid
from task_manager import task_row


def remember(task, category, content, db=DB):
    if category not in {"fact", "plan", "todo", "note", "verification"}:
        raise ValueError("类型须为 fact、plan、todo、note 或 verification。")
    if not content.strip() or len(content) > 5000:
        raise ValueError("任务记忆应为 1 至 5000 字。")
    now = time.time()
    key = uid()
    with db.tx(True) as c:
        task_row(c, task)
        c.execute("INSERT INTO task_memory VALUES(?,?,?,?,?)", (key, task, category, content, now))
        c.execute("UPDATE tasks SET updated=? WHERE id=?", (now, task))
    return dict(id=key, task_id=task, category=category)


def recall(task, page=1, search="", db=DB):
    if page < 1:
        raise ValueError("页码从 1 开始。")
    with db.tx() as c:
        info = task_row(c, task)
        rows = c.execute(
            """SELECT * FROM task_memory WHERE task_id=? AND instr(content,?)>0
                         ORDER BY created DESC,rowid DESC LIMIT 21 OFFSET ?""",
            (task, search, (page - 1) * 20),
        ).fetchall()
        return dict(task=info, entries=[dict(r) for r in rows[:20]], has_more=len(rows) > 20)
