from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import os
import time
from database import Store, DAY, exclusive, safe_path
from cleanup import clean, Maintenance


class Cleanup(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(tmp.name)
        self.db.init()
        self.base = self.db.runtime / "core-40001000"
        self.debug = self.base / "debug"
        self.debug.mkdir(parents=True)
        self.maint = Maintenance(self.db)

    def old(self, path):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"123")
        t = time.time() - 10 * DAY
        os.utime(path, (t, t))
        return path

    def test_preview_and_protection(self):
        log = self.old(self.debug / "asst.log")
        active = self.old(self.db.runtime / f"core-{os.getpid()}/debug/asst.log")
        unknown = self.old(self.db.runtime / "saria-proof.b64")
        other = self.old(self.debug / "custom.png")
        random = self.old(self.base / "user.txt")
        preview = self.maint.manual()
        self.assertEqual(preview["count"], 1)
        self.assertTrue(log.exists())
        self.assertEqual(clean(self.db, automatic=True, apply=True)["removed"], 0)
        self.assertEqual(self.maint.manual(preview["confirmation"])["removed"], 1)
        self.assertFalse(log.exists())
        for p in (unknown, active, other, random):
            self.assertTrue(p.is_file())
        with self.assertRaises(ValueError):
            self.maint.manual(preview["confirmation"])

    def test_changed_list_requires_preview(self):
        self.old(self.debug / "asst.log")
        preview = self.maint.manual()
        self.old(self.debug / "asst.1.log")
        with self.assertRaises(ValueError):
            self.maint.manual(preview["confirmation"])

    def test_20_debug_only(self):
        for i in range(29):
            (self.debug / f"2026.12.22-12.11.00.{i:03}_raw.png").write_bytes(b"fake")
        self.assertEqual(clean(self.db, apply=True, automatic=True)["removed"], 9)
        self.assertEqual(len(list(self.debug.glob("*.png"))), 20)

    def test_lock_and_path(self):
        with exclusive(self.db.root, "cleanup.lock"):
            with self.assertRaises(BlockingIOError):
                clean(self.db)
        with self.assertRaises(ValueError):
            safe_path(self.db.root, self.db.root / "data" / ".." / "x")
        p = self.old(self.debug / "asst.log")
        try:
            os.link(p, self.db.root / "keep")
        except PermissionError:
            # 某些 Windows 沙箱禁止创建测试硬链接。用同样的元数据验证拒绝路径。
            real = p.lstat()
            link = SimpleNamespace(st_mode=real.st_mode, st_nlink=2, st_file_attributes=0)
            with patch.object(type(p), "lstat", return_value=link):
                with self.assertRaises(ValueError):
                    safe_path(self.db.root, p)
            return
        self.assertEqual(clean(self.db)["count"], 0)

    def test_temporary_resources(self):
        tmp = self.base / "recruit90/resource/template/RecruitConfirmPC90.png"
        tmp.parent.mkdir(parents=True)
        tmp.write_bytes(b"x")
        self.assertEqual(clean(self.db, apply=True, automatic=True)["removed"], 1)
        self.assertFalse(tmp.exists())

    def test_scheduler_and_log_retention(self):
        log = self.old(self.debug / "asst.log")
        with self.db.tx(True) as c:
            c.execute("UPDATE metadata SET value='1' WHERE key='installed'")
            c.execute("INSERT INTO execution_logs(event,detail,created) VALUES('old','',1)")
            c.execute(
                "INSERT INTO execution_logs(event,detail,created) VALUES('new','',?)",
                (time.time(),),
            )
        self.db.config["cleanup"]["enabled"] = False
        self.maint.tick()
        self.assertTrue(log.exists())
        self.db.config["cleanup"]["enabled"] = True
        self.maint.tick()
        self.assertFalse(log.exists())
        self.maint.tick()
        with self.db.tx() as c:
            events = c.execute("SELECT event FROM execution_logs ORDER BY seq").fetchall()
        self.assertEqual([row[0] for row in events], ["new", "cleanup"])
