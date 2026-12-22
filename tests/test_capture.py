from unittest import TestCase
import sys
import time
import psutil
from capture_service import Capture

SCRIPT = """
import sys, json, struct, os, time
while sys.stdin.buffer.read(1):
    data=json.dumps({'capture_pid': os.getpid()}).encode()
    png=bytes.fromhex("89504e470d0a1a0a")
    time.sleep(0.12)
    sys.stdout.buffer.write(struct.pack('>II',len(data),len(png))+data+png)
    sys.stdout.buffer.flush()
"""


class CaptureTests(TestCase):
    def setUp(self):
        self.reader = Capture(
            dict(idle_release_enabled=True, idle_timeout_seconds=0.35, request_timeout_seconds=4),
            [sys.executable, "-I", "-c", SCRIPT],
        )
        self.addCleanup(self.reader.close)

    def test_reuse_and_reopen(self):
        self.reader.read()
        pid = self.reader.pid
        self.reader.read()
        self.assertEqual(self.reader.pid, pid)
        time.sleep(0.85)
        self.assertIsNone(self.reader.pid)
        self.assertFalse(psutil.pid_exists(pid))
        self.reader.read()
        self.assertNotEqual(pid, self.reader.pid)

    def test_unexpected_eof_recovers(self):
        self.reader.cmd = [sys.executable, "-I", "-c", "pass"]
        with self.assertRaises(RuntimeError):
            self.reader.read()
        self.assertIsNone(self.reader.pid)
        self.reader.cmd = [sys.executable, "-I", "-c", SCRIPT]
        self.reader.read()
        self.assertIsNotNone(self.reader.pid)

    def test_timeout(self):
        self.reader.config["request_timeout_seconds"] = 0.03
        with self.assertRaises(TimeoutError):
            self.reader.read()
        self.assertIsNone(self.reader.pid)
