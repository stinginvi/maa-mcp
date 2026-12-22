"""固定任务清单与参数校验。预览和执行都从相同的白名单构造参数。"""
import re
from dataclasses import dataclass
from saria import PHASES

STAGE = re.compile(r"(?:(?:[SHTR]?\d{1,2}-\d{1,2})(?:-NORMAL|-HARD)?|CE-6|LS-6|CA-5|AP-5|SK-5|PR-[ABCD]-[12]|OF-(?:1|F3)|Annihilation)")
LABELS = {"Fight": "理智作战", "Infrast": "基建换班", "Recruit": "公开招募",
          "Award": "领取日常奖励", "Depot": "仓库识别", "OperBox": "干员识别",
          "Saria": "塞雷娅培养"}


@dataclass(frozen=True)
class Plan:
    kind: str
    stage: str = ""
    times: int = 1

    def params(self):
        if self.kind not in LABELS or type(self.times) is not int:
            raise ValueError("不支持的任务或次数。")
        if self.kind == "Saria":
            if self.times != 1 or self.stage not in PHASES:
                raise ValueError("不支持的塞雷娅培养阶段或次数。")
            return {"task_names": [PHASES[self.stage][0]]}
        if self.kind != "Fight" and self.stage:
            raise ValueError("该任务不能指定关卡。")
        if self.kind not in ("Fight", "Recruit") and self.times != 1:
            raise ValueError("本任务只执行一次。")
        reporting = dict(report_to_penguin=False, report_to_yituliu=False)
        if self.kind == "Fight":
            if not STAGE.fullmatch(self.stage) or not 1 <= self.times <= 30:
                raise ValueError("请指定主线或受支持的资源关卡，次数为 1 到 30。")
            return dict(stage=self.stage, times=self.times, series=1, medicine=0,
                        medicine_expire_days=0, stone=0, **reporting)
        if self.kind == "Recruit":
            if not 1 <= self.times <= 4:
                raise ValueError("公招次数必须为 1 到 4。")
            return dict(times=self.times, refresh=False, expedite=False, select=[4],
                        confirm=[3, 4], preserve_tags=["高级资深干员", "资深干员", "支援机械"],
                        **reporting)
        if self.kind == "Infrast":
            return dict(mode=0, facility=["Mfg", "Trade", "Power", "Control",
                        "Reception", "Office", "Dorm"], drones="_NotUse",
                        threshold=0.3, replenish=False, fiammetta_recovery_enabled=False)
        if self.kind == "Award":
            return dict(award=True, mail=False, recruit=False, mining=False,
                        orundum=False, specialaccess=False, signinevent=False)
        return {"enable": True}

    def describe(self):
        self.params()
        if self.kind == "Saria":
            return PHASES[self.stage][1]
        return {
            "Fight": f"在 {self.stage} 最多作战 {self.times} 次，消耗现有理智，不吃药、不碎石。",
            "Infrast": "自动调整基建排班和宿舍，可能改变已有排班，不用无人机。",
            "Recruit": f"最多公招 {self.times} 次，消耗招聘许可和龙门币；仅确认三星或四星，不加急、不刷新。",
            "Award": "领取每日和每周任务奖励，不领邮件、不抽卡。",
            "Depot": "进入仓库并翻页识别，当前游戏界面会改变。",
            "OperBox": "进入干员列表并翻页识别，当前游戏界面会改变。",
        }[self.kind]
