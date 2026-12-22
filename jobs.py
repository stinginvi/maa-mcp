"""每次实际操作只启动一个短期工作进程。状态可由新会话读取。"""

import ctypes as c
from ctypes import wintypes as w
import json
import re
import secrets
import subprocess
import sys
import time
from threading import Lock

import task_manager as tm
from screenshot_manager import check_space
from database import DB
from game_window import ROOT, RUNTIME, MAA, gui_running, game_window, require_game, identity
from tasks import Plan

BUSY = tm.BUSY


def status():
    return tm.latest()


def report(page=1, search="", run_id=""):
    """仓库与干员结果按名称或 ID 筛选，避免整份 BOX 淹没对话。"""
    if page < 1:
        raise ValueError("页码从 1 开始。")
    job = tm.latest(run_id) if run_id else status()
    result = job.get("result", {})
    if job.get("task") not in ("Depot", "OperBox"):
        return job
    scan = result.pop(job["task"], None)
    if not scan:
        job["scan_complete"] = False
        return job
    if job["task"] == "Depot":
        amounts = scan.get("data", {})
        if isinstance(amounts, str):
            amounts = json.loads(amounts)
        index = json.loads((MAA / "resource/item_index.json").read_text("utf-8"))
        rows = [
            dict(id=k, name=index.get(k, {}).get("name", k), count=v) for k, v in amounts.items()
        ]
    else:
        rows = scan.get("own_opers", [])
    needle = search.strip().casefold()
    rows = [r for r in rows if needle in f"{r.get('id')} {r.get('name')}".casefold()]
    job.update(
        scan_complete=bool(scan.get("done")),
        page=page,
        total=len(rows),
        rows=rows[(page - 1) * 40 : page * 40],
        has_more=len(rows) > page * 40,
    )
    return job


def stop_path(job):
    if not re.fullmatch("[0-9a-f]{24}", job):
        raise ValueError("任务标识无效。")
    return RUNTIME / f"stop-{job}"


def request_stop():
    data = status()
    if data["state"] not in BUSY:
        return {"state": data["state"], "message": "没有本服务正在运行的任务。"}
    if data["state"] == "authorizing" and tm.cancel_pending(data["id"], "用户取消待授权任务"):
        return {"state": "cancelled", "id": data["id"]}
    stop_path(data["id"]).touch()
    return {
        "state": "stop_requested",
        "id": data["id"],
        "message": "已请求停止，请用 get_status 核对。已经消耗的资源不会退回。",
    }


def launch(plan, target, parent="", step="", expected=None):
    # 严格重建参数，不接受命令、文件路径、原始 JSON 或任意 MaaCore 任务。
    plan.params()
    if DB.config["memory"]["save_key_screenshots"]:
        check_space()
    job = secrets.token_hex(12)
    args = [
        "-I",
        "-B",
        str(ROOT / "worker.py"),
        job,
        plan.kind,
        plan.stage or "-",
        str(plan.times),
        *(str(value) for value in target),
    ]
    execute = c.WinDLL("shell32", use_last_error=True).ShellExecuteW
    execute.argtypes = [w.HWND, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, c.c_int]
    execute.restype = c.c_ssize_t
    tm.reserve(job, plan, target, parent, step, expected)
    try:
        result = execute(None, "runas", sys.executable, subprocess.list2cmdline(args), str(ROOT), 0)
        if result <= 32:
            raise RuntimeError("Windows 未批准启动任务，未提交到游戏。")
    except Exception as error:
        tm.cancel_pending(job, str(error))
        raise
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        data = tm.latest(job)
        if data.get("id") == job and data["state"] != "authorizing":
            return data
        time.sleep(0.15)
    # 延迟启动的工作进程也不得在超时后补跑。
    tm.cancel_pending(job, "启动超时")
    RUNTIME.mkdir(exist_ok=True)
    stop_path(job).touch()
    raise RuntimeError("未收到工作进程回执，已请求取消，请核对 get_status 后再试。")


class Planner:
    def __init__(self):
        self.lock = Lock()
        self.pending = None

    def run(self, plan: Plan, confirmation: str = "", task_id="", step_id=""):
        summary = plan.describe()
        if step_id and not task_id:
            raise ValueError("指定重试步骤时需要父任务 ID。")
        expected = tm.preview_target(task_id)
        scope = (task_id, step_id, expected)
        with self.lock:
            now = time.monotonic()
            if not confirmation:
                token = secrets.token_hex(12)
                self.pending = (token, plan, now + 120, identity(game_window()), scope)
                return dict(
                    state="preview",
                    summary=summary,
                    confirmation=token,
                    valid_seconds=120,
                    desktop_open=gui_running(),
                    parent_task_id=task_id,
                    retry_step_id=step_id,
                    account=expected[0] if expected else "unknown",
                    save_key_screenshots=DB.config["memory"]["save_key_screenshots"],
                    notice=(
                        "未操作游戏。请用户核对当前账号、计划和截图留存。"
                        + (
                            "执行时将尝试在本机保存操作前后画面，可能含 UID。"
                            if DB.config["memory"]["save_key_screenshots"]
                            else ""
                        )
                        + "须退出 MAA 桌面端并在本机授权。"
                    ),
                )
            pending, self.pending = self.pending, None
            if (
                not pending
                or pending[1] != plan
                or pending[4] != scope
                or pending[2] < now
                or not secrets.compare_digest(confirmation.encode(), pending[0].encode())
            ):
                raise ValueError("预览已失效或参数不匹配，请重新预览。")
            if gui_running():
                raise RuntimeError("MAA 桌面端仍在运行，请完全退出后重新预览，以免重复控制。")
            if status()["state"] in BUSY:
                raise RuntimeError("已有任务正在执行。")
            target = identity(require_game())
            if pending[3] != target:
                raise RuntimeError("游戏窗口与预览时不同，请重新预览。")
            if task_id:
                return launch(plan, target, task_id, step_id, expected)
            return launch(plan, target)
