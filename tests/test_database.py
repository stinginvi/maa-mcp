from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import sqlite3
import time

from database import Store, uid
import migrations
import task_manager as tm
import task_memory as memory


class DatabaseTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Store(self.root)

    def test_legacy_once(self):
        self.db.runtime.mkdir()
        path = self.db.runtime / "job.json"
        record = dict(id=uid(), state="running", task="Saria", summary="test", updated=time.time())
        path.write_text(json.dumps(record))
        for _ in range(2):
            db = Store(self.root)
            self.assertEqual(tm.latest(db=db)["state"], "interrupted")
            self.assertEqual(len(tm.listing(db=db)["tasks"]), 1)
        self.assertEqual(json.loads(path.read_text()), record)

    def test_fresh_and_full_rollback(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.db.tx(True) as c:
                self.assertEqual(c.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                c.execute("INSERT INTO accounts VALUES('a',0)")
                c.execute("INSERT INTO task_memory VALUES('x','missing','fact','',0)")
        with self.db.tx() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM accounts").fetchone()[0], 0)

    def test_schema_upgrade_backup(self):
        self.db.data.mkdir()
        folder = self.db.data / "backups"
        folder.mkdir()
        foreign = folder / "schema-1000000000000000000.db"
        foreign.write_bytes(b"private")
        self.db.config["database"]["backup_count"] = 1
        c = sqlite3.connect(self.db.path)
        c.executescript(migrations.SCHEMA + "PRAGMA user_version=1;")
        c.close()
        self.db.init()
        self.assertEqual(foreign.read_bytes(), b"private")
        backup = next(p for p in folder.glob("schema-*.db") if p != foreign)
        c = sqlite3.connect(backup)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 1)
        c.close()
        with self.db.tx() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_wal_disappears_during_path_check(self):
        self.db.init()
        original = Path.resolve
        transient = [True]

        def resolve(path, *args, **kwargs):
            if path.name.endswith("-wal") and transient:
                transient.pop()
                return self.root.parent / "pending-deletion"
            return original(path, *args, **kwargs)

        with patch.object(Path, "resolve", resolve):
            with self.db.tx() as c:
                self.assertEqual(c.execute("SELECT 1").fetchone()[0], 1)
        self.assertEqual(transient, [])

        with patch.object(Path, "resolve", return_value=self.root.parent):
            with self.assertRaises(ValueError):
                with self.db.tx():
                    self.fail("持续越界的路径不能打开")

    def test_memory_concurrent_sessions(self):
        task = tm.create("长期任务", "培养", "一号", self.db)["id"]

        def write(i):
            memory.remember(task, "fact", str(i), Store(self.root))

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(write, range(15)))
        other = Store(self.root)
        self.assertEqual(len(memory.recall(task, db=other)["entries"]), 15)
        self.assertFalse(tm.listing(account="二号", db=other)["tasks"])
        self.assertEqual(memory.recall(task, search="12", db=other)["entries"][0]["content"], "12")
