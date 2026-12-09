import json
import os
import requests
import tempfile
import time
import unittest
from contextlib import ExitStack
from test_helper import running_process_on_port

KEY = "Ay9KXgU3g4ygK+qWT0Ut4gH8PPz02gbtPeXWPdjD0HE="
EVENTS = 2000

COMMON = """
addListener("0.0.0.0:%d", false, "", "", {})
setWebserverPassword("super")
setKey("%s")
siblingListener("0.0.0.0:%d")
%s

field_map = {}
field_map["count"] = "int"
newStringStatsDB("QueueDB", 60, 10, field_map)
sdb = getStringStatsDB("QueueDB")
sdb:twEnableReplication()

function bump(args)
  for i = 1, tonumber(args.attrs.n) do
    sdb:twAdd("queue-key", "count", 1)
  end
  return true, {}
end
setCustomEndpoint("bump", false, bump)
"""

# A floods B over UDP; B's receive queue only holds one message
NODES = {
    "A": (8106, 4026, 'addSibling("127.0.0.1:4027")'),
    "B": (8107, 4027, 'addSibling("127.0.0.1:4026:none")\nsetMaxSiblingQueueSize(1)'),
}


class TestReplicationQueueMetrics(unittest.TestCase):

    def metric(self, node, name):
        r = requests.get("http://127.0.0.1:%d/metrics" % NODES[node][0], auth=("wforce", "super"))
        total = 0
        for line in r.text.splitlines():
            if line.startswith(name + "{"):
                total += float(line.split()[-1])
        return total

    def test_RcvdQueueError(self):
        with tempfile.TemporaryDirectory(dir=".") as tmpdir, ExitStack() as stack:
            for name, (port, sib_port, extra) in NODES.items():
                # in the current directory: wforce resolves -R relative to the config file
                conf = "./wforce-queue-%s.conf" % name
                with open(conf, "w") as f:
                    f.write(COMMON % (port, KEY, sib_port, extra))
                stack.callback(os.remove, conf)
                logf = stack.enter_context(open(os.path.join(tmpdir, name + ".log"), "w"))
                cmd = ["../wforce/wforce", "-D", "-C", conf, "-R", "../wforce/regexes.yaml"]
                stack.enter_context(running_process_on_port(cmd, port, stdout=logf, stderr=logf, close_fds=True))

            r = requests.post("http://127.0.0.1:%d/?command=bump" % NODES["A"][0],
                              data=json.dumps({"attrs": {"n": str(EVENTS)}}), auth=("wforce", "super"),
                              headers={"Content-Type": "application/json"})
            self.assertEqual(r.status_code, 200)
            time.sleep(1)

            # B drops what doesn't fit in its receive queue, and counts it as a receive error
            self.assertGreater(self.metric("B", "wforce_replication_rcvd_queue_error_total"), 0)
            self.assertEqual(self.metric("B", "wforce_replication_send_queue_error_total"), 0)
