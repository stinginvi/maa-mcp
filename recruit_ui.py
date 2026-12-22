"""为 PC 端 90% 游戏 UI 生成仅本次公招使用的 MaaCore 增量资源。"""
import json
from pathlib import Path
from PIL import Image


def build_recruit_ui(maa: Path, base: Path):
    # MaaCore 在 1280x720 下进行识别。时间数字、确认按钮会向窗口中心收缩。
    template_dir = base / "resource/template"
    tasks_dir = base / "resource/tasks"
    template_dir.mkdir(parents=True, exist_ok=True)
    tasks_dir.mkdir(parents=True, exist_ok=True)
    tasks = {
        "RecruitTimerDecrement": {"roi": [380, 265, 330, 80]},
        "RecruitTimerH": {"roi": [430, 211, 77, 55]},
        "RecruitTimerM": {"roi": [581, 211, 77, 55]},
        "RecruitRefresh": {"roi": [850, 340, 220, 170]},
        "RecruitNoRefresh": {"roi": [850, 340, 220, 170]},
        "RecruitNoPermit": {"roi": [320, 597, 190, 105]},
        "RecruitPermitCount": {"roi": [320, 597, 190, 105]},
        "RecruitConfirm": {"roi": [843, 517, 207, 81]},
    }
    for key in ("RecruitTimerDecrement", "RecruitConfirm", "RecruitRefresh",
                "RecruitNoRefresh", "RecruitNoPermit"):
        filename = key + "PC90.png"
        with Image.open(maa / "resource/template/Recruit" / (key + ".png")) as original:
            size = tuple(round(length * 0.9) for length in original.size)
            original.resize(size, Image.Resampling.BICUBIC).save(template_dir / filename)
        tasks[key]["template"] = filename
    (tasks_dir / "tasks.json").write_text(json.dumps(tasks, indent=2), encoding="utf-8")
