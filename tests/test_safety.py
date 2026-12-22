import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from tasks import Plan
import jobs
import worker
from maa_client import MaaClient


class Plans(TestCase):
    def test_limits(self):
        for plan in (Plan("Mall"), Plan("Fight", ""), Plan("Fight", "1-7", 0),
                     Plan("Fight", "1-7", 31), Plan("Fight", "1-7 & other"),
                     Plan("Recruit", times=5), Plan("Award", "1-7")):
            with self.assertRaises(ValueError):
                plan.params()

    def test_spending(self):
        params = Plan("Fight", "1-7", 5).params()
        for key in ["stone", "medicine", "medicine_expire_days",
                    "report_to_penguin", "report_to_yituliu"]:
            self.assertFalse(params[key])
        self.assertEqual(params["times"], 5)
        self.assertEqual(params["series"], 1)
        self.assertEqual(Plan("Infrast").params()["drones"], "_NotUse")
        self.assertEqual(Plan("Recruit").params()["confirm"], [3,4])
        self.assertFalse(Plan("Recruit").params()["expedite"])
        self.assertFalse(Plan("Recruit").params()["refresh"])
        self.assertEqual([k for k, v in Plan("Award").params().items() if v], ["award"])

    def setUp(self):
        self.planner = jobs.Planner()
        self.plan = Plan("Fight", "1-7", 2)
        patch = mock.patch("jobs.launch")
        self.launch = patch.start()
        self.addCleanup(patch.stop)

    def test_replay_and_mismatch(self):
        token = self.planner.run(self.plan)["confirmation"]
        with self.assertRaises(ValueError):
            self.planner.run(Plan("Fight", "1-7", 3), token)
        with self.assertRaises(ValueError):
            self.planner.run(self.plan, token)
        self.launch.assert_not_called()

    def test_expired(self):
        with mock.patch("jobs.time.monotonic", side_effect=[100, 221]):
            token = self.planner.run(self.plan)["confirmation"]
            with self.assertRaises(ValueError):
                self.planner.run(self.plan, token)
        self.launch.assert_not_called()

    def test_gui_conflict(self):
        with mock.patch("jobs.gui_running", return_value=True):
            token = self.planner.run(self.plan)["confirmation"]
            with self.assertRaises(RuntimeError):
                self.planner.run(self.plan, token)
        self.launch.assert_not_called()

    def test_exclusive(self):
        with mock.patch("jobs.gui_running", return_value=False), mock.patch(
                "jobs.status", return_value={"state": "running"}):
            token = self.planner.run(self.plan)["confirmation"]
            with self.assertRaises(RuntimeError):
                self.planner.run(self.plan, token)
        self.launch.assert_not_called()

    def test_confirm_once(self):
        win = {"pid": 1, "hwnd": 2, "created": 3.0}
        with mock.patch("jobs.gui_running", return_value=False), mock.patch(
                "jobs.game_window", return_value=win), mock.patch(
                "jobs.status", return_value={"state": "idle"}), mock.patch(
                "jobs.require_game", return_value=win):
            token = self.planner.run(self.plan)["confirmation"]
            self.planner.run(self.plan, token)
            with self.assertRaises(ValueError):
                self.planner.run(self.plan, token)
        self.launch.assert_called_once_with(self.plan, (2,1,3.0))

    def test_window_change(self):
        win = {"pid": 1, "hwnd": 2, "created": 3.0}
        with mock.patch("jobs.gui_running", return_value=False), mock.patch(
                "jobs.game_window", return_value=None), mock.patch(
                "jobs.status", return_value={"state": "idle"}), mock.patch(
                "jobs.require_game", return_value=win):
            token = self.planner.run(self.plan)["confirmation"]
            with self.assertRaises(RuntimeError):
                self.planner.run(self.plan, token)
        self.launch.assert_not_called()

    def test_search_and_page(self):
        scan = {"done":True, "own_opers":[dict(id=str(i),name="测试") for i in range(45)]}
        job = {"task":"OperBox","result":{"OperBox":scan}}
        with mock.patch("jobs.status",return_value=job):
            result = jobs.report(2, "测试")
            self.assertTrue(result["scan_complete"])
            self.assertEqual(len(result["rows"]), 5)
            self.assertFalse(result["has_more"])

    def test_item_lookup(self):
        job = {"task":"Depot","result":{"Depot":dict(done=True,data='{"30012":5}')}}
        with mock.patch("jobs.status",return_value=job):
            row = jobs.report(search="30012")["rows"][0]
            self.assertEqual(row["count"],5)
            self.assertEqual(row["name"],"固源岩")

    def test_stop_signal(self):
        with TemporaryDirectory() as d, mock.patch("jobs.RUNTIME", Path(d)), mock.patch(
                "jobs.status", return_value=dict(state="running", id="a"*24)):
            self.assertEqual(jobs.request_stop()["state"], "stop_requested")
            self.assertTrue(jobs.stop_path("a"*24).is_file())
            with self.assertRaises(ValueError):
                jobs.stop_path("../file")

    def test_worker_stop_if_desktop_opens(self):
        fake = mock.Mock()
        fake.screenshot.return_value = ({"method": "test"}, b"")
        save = mock.Mock()
        with mock.patch("worker.gui_running", side_effect=[False, False, True]), mock.patch(
                "worker.require_game", return_value={"pid": 1, "hwnd": 2, "created": 3.0}):
            worker.execute(self.plan, (2,1,3.0), mock.Mock(exists=lambda:False),
                           save, client_factory=lambda:fake)
        fake.stop.assert_called_once()
        fake.close.assert_called_once()
        self.assertEqual(save.call_args.args[0], "stopped")

    def test_old_frame_is_rejected(self):
        client = MaaClient.__new__(MaaClient)
        client.handle = 1
        client.connect = mock.Mock(return_value={})
        client.capture = mock.Mock(return_value=3)
        client.succeeded = mock.Mock(return_value=False)
        client.image = mock.Mock()
        with self.assertRaises(RuntimeError):
            client.screenshot()
        client.image.assert_not_called()

    def test_result(self):
        import threading
        client = MaaClient.__new__(MaaClient)
        client.events = {}
        client.lock = threading.Condition()
        client.on_event(20003, json.dumps(dict(what="Depot", details={"count":5})), None)
        client.on_event(10002, "{}", None)
        self.assertTrue(client.snapshot()["completed"])
        self.assertEqual(client.snapshot()["Depot"]["count"], 5)
