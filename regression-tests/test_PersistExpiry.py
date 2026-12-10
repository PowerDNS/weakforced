import json
import os
import requests
import tempfile
import unittest
from contextlib import ExitStack
from test_helper import running_process_on_port

PORT = 8112
CONFIG = """
addListener("0.0.0.0:%d", false, "", "", {})
setWebserverPassword("super")
setKey("MzfImn71m3bYrlPApe+PR7tY/RXoZ4IdpWvUc4o5OnQ=")
blacklistPersistDB("redis", 6379)
blacklistRedisUsername("neil")
blacklistRedisPassword("barfoo")
whitelistPersistDB("redis", 6379)
whitelistRedisUsername("neil")
whitelistRedisPassword("barfoo")
""" % PORT

# far beyond 2038-01-19, when the expiry time no longer fits in 32 bits
FAR = 400000000
# the largest expiry the REST API and the Lua functions accept
MAX = 4294967295


class TestPersistExpiry(unittest.TestCase):

    def post(self, command, payload):
        # errors come back with HTTP 500 and status "failure"
        r = requests.post("http://127.0.0.1:%d/?command=%s" % (PORT, command), data=json.dumps(payload),
                          auth=("wforce", "super"), headers={"Content-Type": "application/json"})
        return r.json()

    def entries(self, command, list_name, key_name):
        r = requests.get("http://127.0.0.1:%d/?command=%s" % (PORT, command), auth=("wforce", "super"))
        self.assertEqual(r.status_code, 200)
        return {e[key_name]: e["expiration"] for e in r.json()[list_name] if key_name in e}

    def start(self, stack, conf, log):
        cmd = ["../wforce/wforce", "-D", "-C", conf, "-R", "../wforce/regexes.yaml"]
        return stack.enter_context(running_process_on_port(cmd, PORT, stdout=log, stderr=log, close_fds=True))

    def test_ExpiryAfter2038(self):
        with tempfile.TemporaryDirectory(dir=".") as tmpdir:
            # in the current directory: wforce resolves -R relative to the config file
            conf = "./wforce-persist-expiry.conf"
            with open(conf, "w") as f:
                f.write(CONFIG)
            try:
                with open(os.path.join(tmpdir, "wforce.log"), "w") as log:
                    with ExitStack() as stack:
                        self.start(stack, conf, log)
                        self.assertEqual(self.post("addWLEntry", {"netmask": "192.0.2.0/24", "expire_secs": FAR,
                                                                  "reason": "far"})["status"], "ok")
                        self.assertEqual(self.post("addBLEntry", {"ip": "198.51.100.7", "expire_secs": MAX,
                                                                  "reason": "max"})["status"], "ok")

                    # a restart loads the entries back from Redis
                    with ExitStack() as stack:
                        self.start(stack, conf, log)
                        wl = self.entries("getWL", "wl_entries", "ip")
                        bl = self.entries("getBL", "bl_entries", "ip")
                        self.assertIn("192.0.2.0/24", wl)
                        self.assertIn("198.51.100.7/32", bl)
                        # e.g. "2039-Jul-15 10:00:00" and "2162-Jan-17 ..."
                        self.assertGreaterEqual(int(wl["192.0.2.0/24"][:4]), 2038)
                        self.assertGreaterEqual(int(bl["198.51.100.7/32"][:4]), 2150)
                        # more than the Lua functions accept is refused, not wrapped around
                        self.assertEqual(self.post("addBLEntry", {"ip": "198.51.100.8", "expire_secs": MAX + 1,
                                                                  "reason": "too far"})["status"], "failure")
                        self.assertNotIn("198.51.100.8/32", self.entries("getBL", "bl_entries", "ip"))
                        self.post("delWLEntry", {"netmask": "192.0.2.0/24"})
                        self.post("delBLEntry", {"ip": "198.51.100.7"})
            finally:
                os.remove(conf)
