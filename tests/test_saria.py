import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from game_window import MAA
from saria import build_resources, outcome, PHASES
from tasks import Plan


class SariaPlan(TestCase):
    def test_partial_is_not_promotion(self):
        self.assertEqual(outcome("first", "completed", ["SariaPartial"])[0], "partial")
        self.assertEqual(outcome("first", "completed", ["SariaPromote"])[0], "unconfirmed")
        self.assertEqual(outcome("skills", "failed", ["SariaLearn1"])[0], "failed")
        self.assertEqual(outcome("finish", "completed", ["SariaLearn2", "SariaLearn3"])[0],
                         "unconfirmed")

    def test_rejects_unknown_task_and_repeat(self):
        for p in [Plan("Saria", "Recruit"), Plan("Saria", "../"), Plan("Saria", "first", 2),
                  Plan("Custom", "SariaFirst"), Plan("Saria", "")]:
            with self.assertRaises(ValueError):
                p.params()

    def test_fixed_paths(self):
        for phase, (entry, description) in PHASES.items():
            with self.subTest(phase=phase), TemporaryDirectory() as directory:
                plan = Plan("Saria", phase)
                self.assertEqual(plan.describe(), description)
                self.assertEqual(plan.params(), {"task_names": [entry]})
                root = Path(directory)
                build_resources(MAA, root, phase)
                tasks = json.loads((root / "resource/tasks/tasks.json").read_text("utf8"))
                self.assertIn(entry, tasks)
                seen = set()

                def visit(name, ancestors):
                    self.assertNotIn(name, ancestors)
                    if name in seen:
                        return
                    seen.add(name)
                    task = tasks[name]
                    self.assertEqual(task["maxTimes"], 1)
                    for following in task["next"]:
                        visit(following, ancestors | {name})

                visit(entry, set())
                self.assertEqual(seen, set(tasks))
                if phase == "inspect":
                    self.assertFalse({"SariaUseRecords", "SariaPromote"} & seen)
                    self.assertEqual(tasks["SariaPreviewMax"]["next"], [])
                if phase == "first":
                    self.assertEqual(tasks["SariaDetails"]["text"], ["塞雷娅"])
                    self.assertEqual(tasks[entry]["action"], "DoNothing")
                    self.assertEqual(tasks["SariaPromote"]["next"], [])
                if phase in {"skills", "finish"}:
                    self.assertEqual(sum(k.startswith("SariaLearn") for k in tasks),
                                     2 if phase == "finish" else 3)
                    self.assertNotIn("SariaUseRecords", tasks)
