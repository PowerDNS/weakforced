import json
import subprocess
import os
import requests
import tempfile
import time
import unittest
from test_helper import running_process_on_port

PORT = 8095
NUM_LUA_STATES = 4

CONFIG = """
addListener("0.0.0.0:%d", false, "", "", {})
setWebserverPassword("super")
controlSocket("127.0.0.1:4111")
setKey("Ay9KXgU3g4ygK+qWT0Ut4gH8PPz02gbtPeXWPdjD0HE=")
setNumLuaStates(%d)
setNumWorkerThreads(2)
setNumSiblingThreads(1)

blacklistIP(newCA("192.0.2.1"), 300, "static")
whitelistLogin("static-wl", 300, "static")

function allow(lt)
    -- blacklisting at request time runs in the other Lua states and must keep working
    if lt.login == "runtime-bl" then
        blacklistLogin(lt.login, 300, "runtime")
    end
    return 0, "", "", {}
end
setAllow(allow)
""" % (PORT, NUM_LUA_STATES)


class TestLuaStates(unittest.TestCase):

    def runWforce(self, func):
        # in the current directory: wforce resolves -R relative to the config file
        with tempfile.TemporaryDirectory(dir=".") as tmpdir:
            conf = "./wforce-luastates.conf"
            log = os.path.join(tmpdir, "wforce.log")
            with open(conf, "w") as f:
                f.write(CONFIG)
            cmd = ["../wforce/wforce", "-D", "-C", conf, "-R", "../wforce/regexes.yaml"]
            with open(log, "w") as logf:
                with running_process_on_port(cmd, PORT, stdout=logf, stderr=logf, close_fds=True):
                    func()
            os.remove(conf)
            with open(log) as f:
                return f.read()

    def console(self, cmd):
        return subprocess.check_output(["../wforce/wforce", "-c", "./wforce-luastates.conf",
                                        "-R", "../wforce/regexes.yaml", "-e", cmd])

    def getBL(self):
        return requests.get("http://127.0.0.1:%d/?command=getBL" % PORT, auth=("wforce", "super")).text

    def api(self, command, payload=None):
        return requests.post("http://127.0.0.1:%d/?command=%s" % (PORT, command),
                             data=json.dumps(payload or {}), auth=("wforce", "super"),
                             headers={"Content-Type": "application/json"})

    def test_StaticEntriesAddedOnce(self):
        def requests_while_running():
            self.assertIn("192.0.2.1", self.getBL())
            r = self.api("allow", {"login": "runtime-bl", "remote": "198.51.100.1", "pwhash": "x", "attrs": {}})
            self.assertEqual(r.status_code, 200)
            self.assertIn("runtime-bl", self.getBL())
            # console commands also run in every Lua state
            self.console('blacklistIP(newCA("192.0.2.3"), 300, "console")')
            self.assertIn("192.0.2.3", self.getBL())
            self.console('unblacklistIP(newCA("192.0.2.3"))')
            self.assertNotIn("192.0.2.3", self.getBL())
        output = self.runWforce(requests_while_running)

        def adds(event, key):
            return len([l for l in output.splitlines() if event in l and key in l])
        # before this change the static ones were added 1 + NUM_LUA_STATES times
        self.assertEqual(adds("addBLEntry", "ip=192.0.2.1/32 "), 1)
        self.assertEqual(adds("addWLEntry", "login=static-wl "), 1)
        self.assertEqual(adds("addBLEntry", "login=runtime-bl "), 1)
        self.assertEqual(adds("addBLEntry", "ip=192.0.2.3/32 "), 1)
        self.assertEqual(adds("deleteBLEntry", "ip=192.0.2.3/32"), 1)
