"""经 Windows 授权后仅执行已预览的一项任务，结束即退出。"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import msvcrt
import time
from game_window import RUNTIME, gui_running, identity, is_admin, require_game
from jobs import stop_path
from database import DB
import screenshot_manager as evidence
import task_manager as tm
from maa_client import MaaClient
from tasks import Plan


def execute(plan, target, stop, save, client_factory=MaaClient, record=None):
    def cancel_reason():
        if stop.exists():
            return "收到停止请求"
        if gui_running():
            return "检测到 MAA 桌面端，停止以避免并发操作"
        if identity(require_game()) != target:
            return "游戏窗口发生变化"
        return None

    if reason := cancel_reason():
        save("cancelled", reason=reason)
        return
    params = plan.params()
    client = client_factory()

    def finish(state, **fields):
        if record and not client.running(client.handle):
            try:
                if identity(require_game()) != target:
                    raise RuntimeError("窗口已变化")
                _, image = client.screenshot()
                fields["after_id"] = record(image, "result" if state == "completed" else "error")
            except Exception as error:
                fields["evidence_error"] = str(error)
                if state == "completed":
                    state = "unconfirmed"
                    fields["verification"] = "未保存操作后画面，请核实实际结果。"
        save(state, **fields)

    try:
        if plan.kind == "Saria":
            client.prepare_saria(plan.stage)
        if plan.kind == "Recruit":
            # 在首次绑定之前选择触控，避免全屏窗口无法随点击位置移动。
            client.prepare_recruit()
        info, before = client.screenshot()
        if record:
            save("starting", before_id=record(before, "before"))
        del before
        if reason := cancel_reason():
            save("cancelled", reason=reason)
            return
        task_id = client.submit("Custom" if plan.kind == "Saria" else plan.kind, params)
        inputs = (
            {"mouse_method": "AnchoredTouch", "recruit_ui": "90%"} if plan.kind == "Recruit" else {}
        )
        if plan.kind == "Saria":
            inputs = {"mouse_method": "AnchoredTouch", "phase": plan.stage}
        deadline_seconds = 150 if plan.kind == "Saria" else 1800
        save("running", task_id=task_id, method=info["method"], **inputs)
        deadline = time.monotonic() + deadline_seconds
        last = None
        while client.running(client.handle):
            reason = cancel_reason() or (
                f"达到 {deadline_seconds} 秒上限" if time.monotonic() >= deadline else None
            )
            if reason:
                save("stopping", reason=reason)
                if not client.stop(client.handle):
                    raise RuntimeError("MaaCore 未确认停止，请检查游戏。")
                finish("stopped", reason=reason, result=client.snapshot())
                return
            current = client.snapshot().get("progress")
            if current != last:
                save("running", task_id=task_id, progress=current, **inputs)
                last = current
            time.sleep(0.3)
        with client.lock:
            client.lock.wait_for(
                lambda: any(k in client.events for k in ("completed", "failure", "stopped")),
                timeout=2,
            )
        events = client.snapshot()
        state = (
            "failed"
            if "failure" in events
            else "stopped"
            if events.get("stopped")
            else "completed"
            if events.get("completed")
            else "unknown"
        )
        if plan.kind == "Saria":
            from saria import outcome

            state, inputs["verification"] = outcome(plan.stage, state, events.get("steps", []))
        if plan.kind == "Recruit":
            events.setdefault("confirm_actions", 0)
            if state == "completed" and not events["confirm_actions"]:
                finish(
                    "unconfirmed",
                    task_id=task_id,
                    result=events,
                    reason="未收到公招确认步骤回执，请检查招募位倒计时。",
                    **inputs,
                )
                return
        finish(state, task_id=task_id, result=events, **inputs)
    finally:
        client.close()


def main(argv):
    job, kind, stage, times, hwnd, pid, birth = argv
    plan = Plan(kind, "" if stage == "-" else stage, int(times))
    target = (int(hwnd), int(pid), float(birth))
    stop = stop_path(job)
    if not is_admin():
        raise RuntimeError("任务需要本人通过 Windows 授权。")
    DB.init()
    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / "worker.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        receipt = tm.claim(job, plan, target)

        def save(state, **fields):
            tm.save_run(job, state, **fields)

        def record(data, kind):
            return evidence.save(receipt["parent_task_id"], data, kind, job)

        try:
            execute(
                plan,
                target,
                stop,
                save,
                record=record if DB.config["memory"]["save_key_screenshots"] else None,
            )
        except Exception as error:
            save("failed", reason=str(error))


if __name__ == "__main__":
    main(sys.argv[1:])
