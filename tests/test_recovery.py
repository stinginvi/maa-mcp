from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from threading import Condition
from database import Store, uid
from tasks import Plan
import task_manager as tm
import worker


class Runs(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Store(temp.name)
        self.task = tm.create("测试", "目标", "账号一", self.db)["id"]
        self.plan = Plan("Depot")
        self.target = (2, 1, 3.0)

    def reserve(self, step=""):
        self.job = uid()
        return tm.reserve(
            self.job,
            self.plan,
            self.target,
            self.task,
            step,
            tm.preview_target(self.task, self.db),
            self.db,
        )

    def test_one_claim_no_duplicate(self):
        step = self.reserve()["step_id"]
        with self.assertRaises(RuntimeError):
            tm.reserve(uid(), self.plan, self.target, db=self.db)
        with self.assertRaises(RuntimeError):
            tm.claim(self.job, Plan("Award"), self.target, self.db)
        tm.claim(self.job, self.plan, self.target, self.db)
        with self.assertRaises(RuntimeError):
            tm.claim(self.job, self.plan, self.target, self.db)
        tm.save_run(
            self.job, "completed", self.db, result={"Depot": {"done": True, "data": '{"30012":4}'}}
        )
        self.assertEqual(tm.detail(self.task, db=self.db)["state"], "waiting_confirm")
        with self.assertRaises(ValueError):
            self.reserve(step)
        with self.db.tx() as c:
            self.assertEqual(
                tuple(c.execute("SELECT account_id,item_id,data FROM inventory").fetchone()),
                ("账号一", "30012", "4"),
            )

    def test_stale_preview_and_retry(self):
        target = tm.preview_target(self.task, self.db)
        tm.change(self.task, "paused", db=self.db)
        with self.assertRaises(ValueError):
            tm.reserve(uid(), self.plan, self.target, self.task, expected=target, db=self.db)
        tm.change(self.task, "pending", db=self.db)
        step = self.reserve()["step_id"]
        tm.claim(self.job, self.plan, self.target, self.db)
        tm.save_run(self.job, "partial", self.db)
        with self.assertRaises(ValueError):
            self.reserve(step)
        tm.change(self.task, "pending", "核实未完成", True, self.db)
        self.reserve(step)
        self.assertEqual(len(tm.detail(self.task, db=self.db)["steps"]), 2)

    def test_interruption(self):
        self.reserve()
        tm.claim(self.job, self.plan, self.target, self.db)
        with self.db.tx(True) as c:
            c.execute("UPDATE task_runs SET birth=0")
        self.assertEqual(tm.latest(db=self.db)["state"], "interrupted")
        with self.assertRaises(ValueError):
            tm.change(self.task, "pending", db=self.db)
        self.assertFalse(tm.cancel_pending(self.job, "stale", self.db))

    def test_cancellation(self):
        self.reserve()
        self.assertTrue(tm.cancel_pending(self.job, "test", self.db))
        with self.assertRaises(RuntimeError):
            tm.claim(self.job, self.plan, self.target, self.db)

    def test_worker_evidence(self):
        fake = mock.Mock()
        fake.lock = Condition()
        fake.events = {"completed": True}
        fake.snapshot.return_value = fake.events
        fake.running.return_value = False
        fake.screenshot.return_value = ({"method": "mock"}, b"test")
        record = mock.Mock(return_value="pic")
        save = mock.Mock()
        with (
            mock.patch("worker.gui_running", return_value=False),
            mock.patch("worker.require_game", return_value={"pid": 1, "hwnd": 2, "created": 3.0}),
        ):
            worker.execute(
                self.plan, self.target, mock.Mock(exists=lambda: False), save, lambda: fake, record
            )
        self.assertEqual([x.args[1] for x in record.call_args_list], ["before", "result"])
        self.assertEqual(save.call_args.args[0], "completed")
        fake.close.assert_called_once()
