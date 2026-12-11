import json
import os
import requests
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
from test_helper import running_process_on_port

KEY = "Ay9KXgU3g4ygK+qWT0Ut4gH8PPz02gbtPeXWPdjD0HE="
NUM_KEYS = 20000
SOURCE_PORT, NEW_PORT, SILENT_PORT, FAILING_PORT = 8100, 8101, 8102, 8103

COMMON = """
addListener("0.0.0.0:%d", false, "", "", {})
setWebserverPassword("super")
setKey("%s")
siblingListener("0.0.0.0:%d")
addSibling("127.0.0.1:%d:none")
%s

field_map = {}
field_map["count"] = "int"
newStringStatsDB("SyncDB", 60, 10, field_map)
sdb = getStringStatsDB("SyncDB")

function fill(args)
  for i = 1, tonumber(args.attrs.n) do
    sdb:twAdd("key" .. i, "count", 1)
  end
  return true, {}
end
setCustomEndpoint("fill", false, fill)

function size(args)
  return true, { size = tostring(sdb:twGetSize()) }
end
setCustomEndpoint("size", false, size)
"""

SOURCE = COMMON % (SOURCE_PORT, KEY, 4031, 4032, "")
# Two sync hosts that don't deliver before the real one. The small receive queue
# dropped most of a sync before TCP replication waited for room.
NEW = COMMON % (NEW_PORT, KEY, 4032, 4031, """
setMaxSiblingQueueSize(100)
setMinSyncHostUptime(0)
setSyncTimeout(3)
addSyncHost("http://127.0.0.1:%d", "super", "127.0.0.1:4032", "http://127.0.0.1:%d")
addSyncHost("http://127.0.0.1:%d", "super", "127.0.0.1:4032", "http://127.0.0.1:%d")
addSyncHost("http://127.0.0.1:%d", "super", "127.0.0.1:4032", "http://127.0.0.1:%d")
""" % (SILENT_PORT, NEW_PORT, FAILING_PORT, NEW_PORT, SOURCE_PORT, NEW_PORT))
# Only a sync host that never finishes: the new node starts anyway after the timeout.
NEW_TIMEOUT = COMMON % (NEW_PORT, KEY, 4032, 4031, """
setMinSyncHostUptime(0)
setSyncTimeout(2)
addSyncHost("http://127.0.0.1:%d", "super", "127.0.0.1:4032", "http://127.0.0.1:%d")
""" % (SILENT_PORT, NEW_PORT))


def fake_sync_host(port, fail):
    """Accepts syncDBs, then never calls back, or reports a failed sync"""
    class Handler(BaseHTTPRequestHandler):
        def reply(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            self.reply({"uptime": 100000})

        def do_POST(self):
            # encryption_key is sent as raw bytes
            body = self.rfile.read(int(self.headers["Content-Length"]))
            req = json.loads(body.decode("utf-8", "replace"))
            self.reply({"status": "ok"})
            if fail:
                requests.get(req["callback_url"] + "&sync_status=failed",
                             auth=("wforce", req["callback_auth_pw"]))

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class TestSyncFallback(unittest.TestCase):

    def post(self, port, command, attrs):
        r = requests.post("http://127.0.0.1:%d/?command=%s" % (port, command),
                          data=json.dumps({"attrs": attrs}), auth=("wforce", "super"),
                          headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 200)
        return r.json()

    def size(self, port):
        return int(self.post(port, "size", {})["r_attrs"]["size"])

    def start(self, stack, tmpdir, name, config, port):
        # in the current directory: wforce resolves -R relative to the config file
        conf = "./wforce-sync-%s.conf" % name
        with open(conf, "w") as f:
            f.write(config)
        stack.callback(os.remove, conf)
        log = os.path.join(tmpdir, name + ".log")
        logf = stack.enter_context(open(log, "w"))
        cmd = ["../wforce/wforce", "-D", "-C", conf, "-R", "../wforce/regexes.yaml"]
        stack.enter_context(running_process_on_port(cmd, port, stdout=logf, stderr=logf, close_fds=True))
        return log

    def test_SyncFallback(self):
        with tempfile.TemporaryDirectory(dir=".") as tmpdir, ExitStack() as stack:
            for port, fail in ((SILENT_PORT, False), (FAILING_PORT, True)):
                stack.callback(fake_sync_host(port, fail).shutdown)
            self.start(stack, tmpdir, "source", SOURCE, SOURCE_PORT)
            self.post(SOURCE_PORT, "fill", {"n": str(NUM_KEYS)})
            self.assertEqual(self.size(SOURCE_PORT), NUM_KEYS)
            time.sleep(1.5)  # uptime > setMinSyncHostUptime(0)

            log = self.start(stack, tmpdir, "new", NEW, NEW_PORT)
            ready = False
            for _ in range(60):
                if requests.get("http://127.0.0.1:%d/command/readyz" % NEW_PORT).status_code == 200:
                    ready = True
                    break
                time.sleep(0.5)
            self.assertTrue(ready)
            # ready only once the whole sync from the real sync host has been applied
            for _ in range(20):
                if self.size(NEW_PORT) == NUM_KEYS:
                    break
                time.sleep(0.5)
            self.assertEqual(self.size(NEW_PORT), NUM_KEYS)

            with open(log) as f:
                output = f.read()
            self.assertIn("sync host http://127.0.0.1:%d did not finish within 3 seconds" % SILENT_PORT, output)
            self.assertIn("sync host http://127.0.0.1:%d could not send its DBs" % FAILING_PORT, output)

    def test_SyncTimeout(self):
        with tempfile.TemporaryDirectory(dir=".") as tmpdir, ExitStack() as stack:
            stack.callback(fake_sync_host(SILENT_PORT, False).shutdown)
            log = self.start(stack, tmpdir, "new", NEW_TIMEOUT, NEW_PORT)
            ready = False
            for _ in range(20):
                if requests.get("http://127.0.0.1:%d/command/readyz" % NEW_PORT).status_code == 200:
                    ready = True
                    break
                time.sleep(0.5)
            self.assertTrue(ready)

            with open(log) as f:
                output = f.read()
            self.assertIn("no sync host finished sending its DBs, starting with the entries received so far", output)
