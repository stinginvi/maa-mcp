from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from PIL import Image, UnidentifiedImageError
from io import BytesIO
from database import Store
import task_manager as tm
import screenshot_manager as shots
from cleanup import clean


class Evidence(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Store(temp.name)
        self.db.config["storage"]["minimum_free_space_mb"] = 0
        self.task = tm.create("长任务", "目标", db=self.db)["id"]
        buf = BytesIO()
        Image.new("RGB", (4, 4), color="blue").save(buf, "PNG")
        self.png = buf.getvalue()

    def save(self, pinned=False):
        return shots.save(self.task, self.png, pinned=pinned, db=self.db)

    def test_hundred_images_remain(self):
        ids = [self.save() for i in range(100)]
        tm.change(self.task, "waiting_resource", db=self.db)
        with self.db.tx(True) as c:
            c.execute("UPDATE screenshots SET created=0")
        self.assertEqual(clean(self.db, apply=True, automatic=True)["removed"], 0)
        self.assertEqual(len(shots.images(self.task, 3, self.db)["images"]), 20)
        self.assertEqual(len(list(self.db.images.rglob("*.png"))), 100)
        self.assertEqual(shots.read(self.task, ids[0], self.db), self.png)
        self.assertEqual(shots.read(self.task, ids[-1], self.db), self.png)

    def test_retention_and_pin(self):
        key = self.save()
        pinned = self.save(True)
        tm.change(self.task, "completed", "已核实", True, self.db)
        self.assertEqual(clean(self.db)["count"], 0)
        with self.db.tx(True) as c:
            c.execute("UPDATE screenshots SET created=1")
            c.execute("UPDATE tasks SET ended=1")
        self.assertEqual(clean(self.db, apply=True, automatic=True)["removed"], 1)
        with self.assertRaises(ValueError):
            shots.read(self.task, key, self.db)
        self.assertEqual(shots.read(self.task, pinned, self.db), self.png)

    def test_orphan_missing_and_corrupt(self):
        key = self.save()
        path = self.db.images / self.task / (key + ".png")
        path.rename(path.with_name("untracked.png"))
        self.assertEqual(shots.reconcile(self.db), dict(missing=1, unindexed=1))
        with self.assertRaises(ValueError):
            shots.read(self.task, key, self.db)
        path.write_bytes(b"?" * len(self.png))
        self.assertEqual(shots.reconcile(self.db)["missing"], 1)

    def test_space_and_invalid_png(self):
        with self.assertRaises(UnidentifiedImageError):
            shots.save(self.task, b"not-valid", db=self.db)
        with mock.patch("screenshot_manager.shutil.disk_usage", return_value=mock.Mock(free=1)):
            self.db.config["storage"]["minimum_free_space_mb"] = 1
            with self.assertRaises(RuntimeError):
                self.save()
        self.assertFalse(shots.images(self.task, db=self.db)["images"])

    def test_crash_after_part_written(self):
        key = self.save()
        p = self.db.images / self.task / (key + ".png")
        p.rename(p.with_suffix(".part"))
        with self.db.tx(True) as c:
            c.execute("UPDATE screenshots SET created=0,state='writing'")
        shots.reconcile(self.db)
        self.assertEqual(shots.read(self.task, key, self.db), self.png)
