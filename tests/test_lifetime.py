"""Lifecycle regression tests for studio windows and Windows backend workers."""
import os
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from server import AgentHTTPServer, Handler, LastWindowClosed


class StudioLifetimeTests(unittest.TestCase):
    def test_shutdown_only_after_last_window_and_refresh_grace(self):
        with AgentHTTPServer(("127.0.0.1", 0), Handler) as studio:
            with patch("server.time.monotonic", return_value=100):
                studio.service_actions()  # Before opening the browser.
                studio.last_window_closed = 97
                studio.service_actions()  # During reload.
                studio.last_window_closed = 93
                with self.assertRaises(LastWindowClosed):
                    studio.service_actions()

    @unittest.skipUnless(os.name == "nt", "Windows job lifetime")
    def test_forced_exit_releases_child_listener(self):
        child = """import socket, time
with socket.socket() as s:
    s.bind(('127.0.0.1', 0))
    s.listen()
    print(s.getsockname()[1], flush=True)
    time.sleep(30)
"""
        owner = ("import subprocess, sys, time\nfrom tvagent.windows_job import own_process_tree\n"
                 "own_process_tree()\nsubprocess.Popen([sys.executable, '-c', sys.argv[1]])\ntime.sleep(30)")
        with subprocess.Popen([sys.executable, "-c", owner, child], stdout=subprocess.PIPE, text=True) as parent:
            try:
                port = int(parent.stdout.readline())
                with socket.create_connection(("127.0.0.1", port), timeout=2):
                    pass
            finally:
                parent.kill()
                parent.wait(timeout=5)
            deadline = time.monotonic() + 5
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                while True:
                    try:
                        probe.bind(("127.0.0.1", port))
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.05)
