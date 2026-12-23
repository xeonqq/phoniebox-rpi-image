import json
import os
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import socketio


ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "rootfs-overlay/usr/local/sbin/phoniebox-metube-autoupdate"
QUEUE_CHECK = ROOT / "rootfs-overlay/usr/local/lib/phoniebox-metube-queue-check.py"


class ThreadedServer(socketserver.ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class QueueCheckTests(unittest.TestCase):
    def check_snapshot(self, snapshot):
        server = socketio.Server(async_mode="threading")

        @server.event
        def connect(sid, environ):
            server.emit("all", json.dumps(snapshot), to=sid)

        http = make_server("127.0.0.1", 0, socketio.WSGIApp(server),
                           server_class=ThreadedServer, handler_class=QuietHandler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                script = Path(temp) / "check.py"
                script.write_text(QUEUE_CHECK.read_text().replace(
                    "127.0.0.1:8081", f"127.0.0.1:{http.server_port}"))
                return subprocess.run([sys.executable, str(script)], capture_output=True,
                                      text=True, timeout=15)
        finally:
            http.shutdown()
            http.server_close()
            thread.join()

    def test_idle_and_pending(self):
        for queue in ([], [["id", {"status": "pending"}]]):
            with self.subTest(queue=queue):
                result = self.check_snapshot([queue, []])
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_active_scheduled_and_malformed_fail_closed(self):
        for queue in ([["id", {"status": "downloading"}]],
                      [["id", {"status": "scheduled"}]],
                      [["id", {}]], "invalid"):
            with self.subTest(queue=queue):
                result = self.check_snapshot([queue, []])
                self.assertNotEqual(result.returncode, 0)


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.bin = self.path / "bin"
        self.bin.mkdir()
        self.calls = self.path / "calls"
        self.queue = self.path / "queue"
        self.queue.write_text("idle")
        self.compose = self.path / "docker-compose.yml"
        self.compose.touch()
        self.check = self.path / "last-check"
        self.script = self.path / "updater"
        self.script.write_text(
            UPDATER.read_text()
            .replace("/opt/phoniebox-metube/docker-compose.yml", str(self.compose))
            .replace("/var/lib/phoniebox-metube/last-successful-check", str(self.check))
            .replace("/run/phoniebox-metube-autoupdate.lock", str(self.path / "lock"))
            .replace("/usr/local/lib/phoniebox-metube-queue-check.py", str(self.path / "queue-check.py"))
        )
        (self.path / "queue-check.py").write_text(
            "import os, pathlib, sys\n"
            "sys.exit(pathlib.Path(os.environ['QUEUE']).read_text() != 'idle')\n"
        )
        self.command("mpc", 'if [ -f "$MPC_FILE" ]; then cat "$MPC_FILE"; else printf "%s\\n" "$MPC_STATUS"; fi')
        self.command("logger", "exit 0")
        self.command("docker", """
echo "$*" >> "$CALLS"
case "$*" in
    *" compose "*) exit 99 ;;
    compose*" pull")
        if [ "${BUSY_ON_PULL:-0}" = 1 ]; then printf busy > "$QUEUE"; fi
        if [ "${PLAY_ON_PULL:-0}" = 1 ]; then printf 'Song\\n[playing] #1/1\\n' > "$MPC_FILE"; fi
        exit "${PULL_STATUS:-0}" ;;
    compose*" up -d") exit "${UP_STATUS:-0}" ;;
    image\\ inspect*) echo "${PULLED_IMAGE:-new}" ;;
    inspect*) echo "${RUNNING_IMAGE:-old}" ;;
    *) exit 99 ;;
esac
""")
        self.env = os.environ | {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "CALLS": str(self.calls),
            "QUEUE": str(self.queue),
            "MPC_FILE": str(self.path / "mpc-status"),
            "MPC_STATUS": "volume: 100%",
        }

    def command(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def run_update(self, **env):
        return subprocess.run(["bash", str(self.script)], env=self.env | env,
                              capture_output=True, text=True, timeout=10)

    def test_playing_on_second_line_does_not_pull(self):
        result = self.run_update(MPC_STATUS="Song title\n[playing] #1/1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls.exists())

    def test_busy_queue_does_not_pull(self):
        self.queue.write_text("busy")
        self.assertEqual(self.run_update().returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_new_image_updates_once_per_day(self):
        self.assertEqual(self.run_update().returncode, 0)
        calls = self.calls.read_text()
        self.assertIn(" up -d", calls)
        self.assertTrue(self.check.exists())
        self.assertEqual(self.run_update().returncode, 0)
        self.assertEqual(self.calls.read_text(), calls)

    def test_same_image_does_not_recreate(self):
        self.assertEqual(self.run_update(RUNNING_IMAGE="new").returncode, 0)
        self.assertNotIn(" up -d", self.calls.read_text())
        self.assertTrue(self.check.exists())

    def test_becoming_busy_during_pull_defers_restart_and_retries(self):
        self.assertEqual(self.run_update(BUSY_ON_PULL="1").returncode, 0)
        self.assertNotIn(" up -d", self.calls.read_text())
        self.assertFalse(self.check.exists())
        self.queue.write_text("idle")
        self.assertEqual(self.run_update().returncode, 0)
        self.assertIn(" up -d", self.calls.read_text())

    def test_playback_starting_during_pull_defers_restart(self):
        self.assertEqual(self.run_update(PLAY_ON_PULL="1").returncode, 0)
        self.assertNotIn(" up -d", self.calls.read_text())
        self.assertFalse(self.check.exists())

    def test_pull_and_restart_failures_are_retried(self):
        for variable in ("PULL_STATUS", "UP_STATUS"):
            with self.subTest(variable=variable):
                self.assertNotEqual(self.run_update(**{variable: "1"}).returncode, 0)
                self.assertFalse(self.check.exists())


if __name__ == "__main__":
    unittest.main()
