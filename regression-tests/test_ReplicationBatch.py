import json
import os
import requests
import tempfile
import time
import unittest
from contextlib import ExitStack
from test_helper import running_process_on_port

KEY = "Ay9KXgU3g4ygK+qWT0Ut4gH8PPz02gbtPeXWPdjD0HE="
C_KEY = "lykfkV/07VPMK80nLNOTWtlMsLz9y7X0r6t9zcFNTmE="
EVENTS = 500

COMMON = """
addListener("0.0.0.0:%d", false, "", "", {})
setWebserverPassword("super")
setKey("%s")
siblingListener("0.0.0.0:%d")
%s

field_map = {}
field_map["count"] = "int"
newStringStatsDB("BatchDB", 60, 10, field_map)
sdb = getStringStatsDB("BatchDB")
sdb:twEnableReplication()

function bump(args)
  for i = 1, tonumber(args.attrs.n) do
    sdb:twAdd("batch-key", "count", 1)
  end
  return true, {}
end
setCustomEndpoint("bump", false, bump)

function count(args)
  return true, { count = tostring(sdb:twGet("batch-key", "count")) }
end
setCustomEndpoint("count", false, count)
"""

# A sends to B over UDP with the default key and to C over TCP with C's key
NODES = {
    "A": (8097, KEY, 4021, """
addSibling("127.0.0.1:4022")
addSiblingWithKey("127.0.0.1:4023:tcp", "%s")
setSiblingBatch(1400, 20)
""" % C_KEY),
    "B": (8098, KEY, 4022, 'addSibling("127.0.0.1:4021:none")'),
    "C": (8099, C_KEY, 4023, 'addSibling("127.0.0.1:4021:none")'),
}


class TestReplicationBatch(unittest.TestCase):

    def post(self, node, command, attrs):
        r = requests.post("http://127.0.0.1:%d/?command=%s" % (NODES[node][0], command),
                          data=json.dumps({"attrs": attrs}), auth=("wforce", "super"),
                          headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 200)
        return r.json()

    def count(self, node):
        return int(self.post(node, "count", {})["r_attrs"]["count"])

    def metrics(self):
        r = requests.get("http://127.0.0.1:%d/metrics" % NODES["A"][0], auth=("wforce", "super"))
        return r.text.splitlines()

    def sent(self, sibling, metric="wforce_replication_sent_total"):
        total = 0
        for line in self.metrics():
            if line.startswith(metric + "{") and sibling in line and ('status="ok"' in line or "status" not in line):
                total += float(line.split()[-1])
        return total

    def test_Batch(self):
        with tempfile.TemporaryDirectory(dir=".") as tmpdir, ExitStack() as stack:
            for name, (port, key, sib_port, extra) in NODES.items():
                # in the current directory: wforce resolves -R relative to the config file
                conf = "./wforce-batch-%s.conf" % name
                with open(conf, "w") as f:
                    f.write(COMMON % (port, key, sib_port, extra))
                stack.callback(os.remove, conf)
                logf = stack.enter_context(open(os.path.join(tmpdir, name + ".log"), "w"))
                cmd = ["../wforce/wforce", "-D", "-C", conf, "-R", "../wforce/regexes.yaml"]
                stack.enter_context(running_process_on_port(cmd, port, stdout=logf, stderr=logf, close_fds=True))

            self.post("A", "bump", {"n": str(EVENTS)})
            for node in ("B", "C"):
                for _ in range(50):
                    if self.count(node) == EVENTS:
                        break
                    time.sleep(0.1)
                self.assertEqual(self.count(node), EVENTS, node)

            # all events arrived, in far fewer packets
            for sibling in ("127.0.0.1:4022", "127.0.0.1:4023"):
                sent = self.sent(sibling)
                self.assertGreater(sent, 0, sibling)
                self.assertLess(sent, EVENTS / 5, sibling)
                # the events counter counts each event of a batch
                self.assertEqual(self.sent(sibling, "wforce_replication_sent_events_total"), EVENTS, sibling)

            self.assertTrue(any(l.startswith('wforce_build_info{version="') and l.endswith(" 1")
                                for l in self.metrics()))
