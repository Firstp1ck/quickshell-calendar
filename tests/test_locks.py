import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "quickshell/calendar"))
import locks
from locks import Busy, ReadLock, SendLock, WindowLock

HOLD = """
import sys
sys.path.insert(0, sys.argv[1])
from locks import SendLock
with SendLock(sys.argv[2]):
    print("held", flush=True)
    sys.stdin.readline()
"""


class LockTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def hold_elsewhere(self):
        process = subprocess.Popen([sys.executable, "-c", HOLD, str(ROOT / "quickshell/calendar"), str(self.folder)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.communicate, timeout=10)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline(), "held\n")
        return process

    def test_another_process_keeps_the_lock_until_it_ends(self):
        process = self.hold_elsewhere()
        with self.assertRaises(Busy):
            SendLock(self.folder).__enter__()
        with ReadLock(self.folder) as other:
            self.assertTrue(other.held)
        # A crash must not leave the lock behind.
        process.kill()
        with SendLock(self.folder, wait=5) as lock:
            self.assertTrue(lock.held)
        self.assertFalse(lock.held)

    def test_waiting_ends_at_the_deadline(self):
        with SendLock(self.folder):
            began = time.monotonic()
            with self.assertRaises(Busy):
                SendLock(self.folder, wait=0.2).__enter__()
            self.assertTrue(0.2 <= time.monotonic() - began < 5)

    def test_windows_share_a_lock_that_deleting_needs_alone(self):
        with WindowLock(self.folder, shared=True), WindowLock(self.folder, shared=True):
            with self.assertRaises(Busy):
                WindowLock(self.folder).__enter__()
        with WindowLock(self.folder), self.assertRaises(Busy):
            WindowLock(self.folder, shared=True).__enter__()

    def test_a_deleted_lock_file_is_not_taken_for_the_lock(self):
        opened = os.open

        def open_then_lose(path, *arguments):
            descriptor = opened(path, *arguments)
            if not lost:
                # Purge deletes the file after this process opened it and before it locked it.
                lost.append(path)
                os.unlink(path)
            return descriptor
        lost = []
        with patch.object(locks.os, "open", open_then_lose), SendLock(self.folder, wait=5):
            with self.assertRaises(Busy):
                SendLock(self.folder).__enter__()
        self.assertEqual(len(lost), 1)

    def test_a_forked_process_does_not_hold_the_lock(self):
        with SendLock(self.folder) as lock:
            self.assertTrue(lock.held)
            with patch.object(locks.os, "getpid", return_value=os.getpid() + 1):
                self.assertFalse(lock.held)

    def test_a_failing_lock_call_leaks_no_descriptor(self):
        before = len(os.listdir("/proc/self/fd"))
        with patch.object(locks.fcntl, "flock", side_effect=OSError), self.assertRaises(OSError):
            SendLock(self.folder).__enter__()
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_lock_is_released_after_an_error(self):
        with self.assertRaises(KeyError), SendLock(self.folder):
            raise KeyError
        with SendLock(self.folder) as lock:
            self.assertTrue(lock.held)
        self.assertEqual((self.folder / "send.lock").stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
