"""MaaCore 塞雷娅专用任务。只接受固定阶段，不接收外部任务名、坐标或脚本。"""
import json
from PIL import Image


PHASES = {
    "inspect": ("SariaInspect", "识别并打开塞雷娅，查看等级、技能及升级所需材料，可预选作战记录，不确认消耗。"),
    "first": ("SariaFirst", "只培养塞雷娅。未精英化阶段用普通作战记录和龙门币升至最多50级，再尝试精一（3万龙门币、重装芯片5、糖8、酮凝集5）。不合成、不采购、不使用直升券。"),
    "skills": ("SariaSkillStart", "核对塞雷娅未精英化后，最多提升3次技能至4级。消耗技巧概要卷1最多10本、卷2最多8本、异铁碎片5、代糖4、聚酸酯5。仅用已有材料，缺料停止。"),
    "finish": ("SariaFinish", "先返回核对塞雷娅未精英化，再将急救从2级升至最多4级。最多消耗技巧概要卷一5本、卷二8本、异铁碎片5、代糖4、聚酸酯5。缺料停止。"),
}


def outcome(phase, state, steps):
    """回执中的点击仅代表发出了操作。游戏结果以实际显示为准。"""
    if state != "completed":
        return state, "流程中断，可能已消耗材料。先核对画面，不自动重试。"
    if phase == "first":
        if "SariaPartial" in steps:
            return "partial", "升级后未达到等级上限，未提交精英化。"
        if "SariaPromote" in steps:
            return "unconfirmed", "已点击精英化确认，须核对精英标志及等级上限。"
        return "unconfirmed", "未收到晋升步骤回执。"
    if phase in {"skills", "finish"}:
        count = sum(step.startswith("SariaLearn") for step in steps)
        return "unconfirmed", f"已执行 {count} 次技能确认，须核对详情页 RANK 数值。"
    return state, "检查阶段没有执行升级确认。"


def build_resources(maa, base, phase):
    entry, _ = PHASES[phase]
    res = base / "resource"
    templates = res / "template"
    templates.mkdir(parents=True, exist_ok=True)
    (res / "tasks").mkdir(exist_ok=True)
    source = maa / "resource/template/OperBox/OperFiles"
    tasks = {}

    def match(key, file, roi, *, click=False, delay=500, follow=()):
        original = file + ".png"
        scaled = "Saria90" + original
        with Image.open(source / original) as img:
            img.resize(tuple(round(d * .9) for d in img.size),
                       Image.Resampling.BICUBIC).save(templates / scaled)
        tasks[key] = dict(template=[scaled, original], roi=roi, templThreshold=0.8,
                          action="ClickSelf" if click else "DoNothing",
                          maxTimes=1, postDelay=delay, next=list(follow))

    def name(key, roi, follow, click=False):
        tasks[key] = dict(algorithm="OcrDetect", text=["塞雷娅"], fullMatch=True,
                          action="ClickSelf" if click else "DoNothing", roi=roi,
                          postDelay=1300 if click else 200, maxTimes=1, next=list(follow))

    def return_to_details(key, target, skill=False):
        tasks[key] = dict(algorithm="OcrDetect", text=["当前技能等级" if skill else "目标等级"],
                          roi=[20,145,420,108] if skill else [300,390,260,150],
                          action="DoNothing", maxTimes=1, next=[key+"Back"])
        tasks[key+"Back"] = dict(template="Return.png", roi=[0,0,188,88],
                                 action="ClickSelf", maxTimes=1, postDelay=1300, next=[target])

    if phase in {"inspect", "first"}:
        inspect = phase == "inspect"
        if inspect:
            name(entry, [0, 295, 1280, 400], ["SariaDetails"], True)
        if not inspect:
            tasks[entry] = dict(algorithm="JustReturn", action="DoNothing", maxTimes=1,
                                next=["SariaDetails", "SariaExitPreview"])
            return_to_details("SariaExitPreview", "SariaDetails")
        name("SariaDetails", [0, 385, 400, 270], ["SariaBeforeLevel"])
        match("SariaBeforeLevel", "OperFilesElite0", [890, 240, 145, 130],
              follow=["SariaViewLevel"] if inspect else ["SariaFull", "SariaViewLevel"])
        match("SariaViewLevel", "OperFilesEnterLevelUpButton", [1160, 100, 108, 145],
              click=True, delay=1200, follow=["SariaPreviewMax"])
        match("SariaPreviewMax", "LevelUpPageSelectMax", [913, 65, 354, 245],
              click=True, delay=1200 if inspect else 6300,
              follow=[] if inspect else ["SariaUseRecords"])
    if phase == "first":
        match("SariaUseRecords", "LevelUpPageConfirm", [965, 360, 315, 239],
              click=True, delay=1800, follow=["SariaAfterLevel", "SariaLevelAnimation"])
        match("SariaLevelAnimation", "LevelUpPageConfirm2", [925, 478, 355, 242],
              click=True, delay=1900, follow=["SariaAfterLevel", "SariaLevelCheck"])
        return_to_details("SariaLevelCheck", "SariaAfterLevel")
        name("SariaAfterLevel", [0, 385, 400, 270], ["SariaFull", "SariaPartial"])
        match("SariaPartial", "OperFilesEnterLevelUpButton", [1160, 100, 108, 145])
        match("SariaFull", "OperFilesLevelMax", [955, 80, 200, 180], follow=["SariaEliteCheck"])
        match("SariaEliteCheck", "OperFilesElite0", [890, 240, 145, 130],
              follow=["SariaOpenPromotion"])
        match("SariaOpenPromotion", "OperFilesEnterEliteUpButton", [950, 202, 141, 169],
              click=True, delay=5800, follow=["SariaPromotionScreen"])
        match("SariaPromotionScreen", "EliteUpPageFlag", [972, 270, 308, 282],
              follow=["SariaPromote"])
        match("SariaPromote", "EliteUpPageConfirm", [845, 511, 425, 209],
              click=True, delay=2300)
    if phase in {"skills", "finish"}:
        start = 2 if phase == "finish" else 1
        first_name = f"SariaName{start}"
        tasks[entry] = dict(algorithm="JustReturn", action="DoNothing", maxTimes=1,
                            next=[first_name, "SariaRecordPage", "SariaSkillPage"])
        return_to_details("SariaRecordPage", first_name)
        return_to_details("SariaSkillPage", first_name, skill=True)
        for number in range(start, 4):
            name(f"SariaName{number}", [0, 385, 400, 270], [f"SariaStage{number}"])
            match(f"SariaStage{number}", "OperFilesElite0", [890, 240, 145, 130],
                  follow=[f"SariaSkill{number}"])
            match(f"SariaSkill{number}", "OperFilesEnterSkillUpButton", [1138, 344, 130, 140],
                  click=True, delay=1400, follow=[f"SariaLearn{number}"])
            following = f"SariaName{number + 1}"
            back = f"SariaSkillReturn{number}"
            match(f"SariaLearn{number}", "EliteUpPageConfirm", [960, 535, 248, 115],
                  click=True, delay=2100, follow=[following, back])
            return_to_details(back, following, skill=True)
        name("SariaName4", [0, 385, 400, 270], [])
    if entry not in tasks:
        raise ValueError("未定义该培养任务。")
    (res / "tasks/tasks.json").write_text(json.dumps(tasks, ensure_ascii=False, indent=2), "utf8")
