import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest

import requests

from test_helper import running_process_on_port

PORT_A = 8102
PORT_B = 8103
CTRL_A = 4112
REPL_A = 4031
REPL_B = 4032
NUM_LUA_STATES = 4
NUM_STATIC = 20
KEY = "Ay9KXgU3g4ygK+qWT0Ut4gH8PPz02gbtPeXWPdjD0HE="
# absolute: wforce resolves -R relative to the config file, which is in a temporary directory
REGEXES = os.path.abspath("../wforce/regexes.yaml")

CONFIG_B = """
addListener("0.0.0.0:%d", false, "", "", {})
setWebserverPassword("super")
setKey("%s")
setNumLuaStates(1)
siblingListener("0.0.0.0:%d")
addSibling("127.0.0.1:%d")
""" % (PORT_B, KEY, REPL_B, REPL_A)

CONFIG_A = """
addListener("0.0.0.0:%(port)d", false, "", "", {})
setWebserverPassword("super")
controlSocket("127.0.0.1:%(ctrl)d")
setKey("%(key)s")
setNumLuaStates(%(states)d)
setNumWorkerThreads(%(states)d)  -- not more than the Lua states: empty pool crash (TODO §12)
setNumSiblingThreads(1)
siblingListener("0.0.0.0:%(repl_a)d")
addSibling("127.0.0.1:%(repl_b)d")

for i = 1, %(nstatic)d do
    blacklistIP(newCA("192.0.2." .. i), 3600, "static")
end

-- unique per Lua state: two live tables can't share an address
local state_id = string.gsub(tostring({}), "table: ", "")

local function busy()
    local t = os.clock() + 0.02
    while os.clock() < t do end
end

local argsets = {
    Netmask = {"nm"}, IP = {"ca"}, Login = {"login"}, IPLogin = {"ca", "login"},
    IPPrefixLogin = {"ca", "login", "prefix"}, JA3 = {"ja3"}, IPJA3 = {"ca", "ja3"},
    IPPrefixJA3 = {"ca", "ja3", "prefix"}
}

-- spec: op|kind|ip|login|ja3|netmask|prefix, e.g. blacklist|IPJA3|10.0.0.1|-|abcd...|-|-
local function doSpec(spec, where)
    local f = {}
    for p in string.gmatch(spec, "[^|]+") do table.insert(f, p) end
    local op, kind = f[1], f[2]
    local vals = {
        nm = function() return newNetmask(f[6]) end,
        ca = function() return newCA(f[3]) end,
        login = function() return f[4] end,
        ja3 = function() return f[5] end,
        prefix = function() return tonumber(f[7]) end
    }
    local args = {}
    for _, a in ipairs(argsets[kind]) do table.insert(args, vals[a]()) end
    if op == "blacklist" or op == "whitelist" then
        table.insert(args, 3600)
        table.insert(args, "rt-" .. where)
    end
    busy()
    _G[op .. kind](unpack(args))
    warnLog("LSTEST", { state = state_id, where = where, fn = op .. kind })
    return state_id
end

setAllow(function(lt)
    if lt.attrs.spec then
        return 0, "", "", { lsstate = doSpec(lt.attrs.spec, "allow") }
    end
    return 0, "", "", {}
end)

setReport(function(lt)
    if lt.attrs.spec then
        doSpec(lt.attrs.spec, "report")
    end
end)

setReset(function(type, login, ip)
    if string.sub(login, 1, 2) == "R:" then
        doSpec(string.sub(login, 3), "reset")
    end
    return true
end)

setCanonicalize(function(login)
    if string.sub(login, 1, 2) == "C:" then
        doSpec(string.sub(login, 3), "canonicalize")
    end
    return login
end)

setCustomEndpoint("lsop", false, function(args)
    return true, { lsstate = doSpec(args.attrs.spec, "custom") }
end)

local get_count = 0
setCustomGetEndpoint("lsget", function()
    get_count = get_count + 1
    local login = "get-" .. state_id .. "-" .. get_count
    doSpec("blacklist|Login|-|" .. login .. "|-|-|-", "customget")
    return login
end)
""" % dict(port=PORT_A, ctrl=CTRL_A, key=KEY, states=NUM_LUA_STATES, repl_a=REPL_A,
           repl_b=REPL_B, nstatic=NUM_STATIC)

KINDS = ["Netmask", "IP", "Login", "IPLogin", "IPPrefixLogin", "JA3", "IPJA3", "IPPrefixJA3"]
ENTRY_POINTS = ["allow", "report", "custom", "reset", "canonicalize"]
PER_BATCH = 8  # concurrent requests per (entry point, function), to use every Lua state


class Keys:
    """Unique keys; token() is a string that appears only in that entry's key"""
    n = 0

    def __init__(self, kind):
        Keys.n += 1
        n = Keys.n
        self.kind = kind
        self.ip = "10.%d.%d.%d" % (n >> 16, (n >> 8) & 255, n & 255)
        if "Prefix" in kind:
            self.ip = "30.%d.%d.1" % ((n >> 8) & 255, n & 255)
        self.login = "lsu%dx" % n
        self.ja3 = hashlib.md5(b"ja3-%d" % n).hexdigest()
        self.nm = "20.%d.%d.0/24" % ((n >> 8) & 255, n & 255)

    def spec(self, op):
        login = self.login if "Login" in self.kind else "-"
        ja3 = self.ja3 if "JA3" in self.kind else "-"
        return "|".join([op, self.kind, self.ip, login, ja3, self.nm, "24"])

    def token(self):
        if "Login" in self.kind:
            return self.login
        if "JA3" in self.kind:
            return self.ja3
        if self.kind == "Netmask":
            return self.nm
        return self.ip + "/32"


def auth():
    return ("wforce", "super")


def post(port, command, payload):
    return requests.post("http://127.0.0.1:%d/?command=%s" % (port, command), data=json.dumps(payload),
                         auth=auth(), headers={"Content-Type": "application/json"}, timeout=30)


def lists(port):
    return (requests.get("http://127.0.0.1:%d/?command=getBL" % port, auth=auth()).text,
            requests.get("http://127.0.0.1:%d/?command=getWL" % port, auth=auth()).text)


def call(entry, spec):
    """Run spec through one Lua entry point of node A; returns the Lua state id if the reply has it"""
    if entry == "allow":
        r = post(PORT_A, "allow", {"login": "x", "remote": "192.0.2.250", "pwhash": "x",
                                   "attrs": {"spec": spec}})
        return dict(r.json()["r_attrs"]).get("lsstate")
    if entry == "report":
        r = post(PORT_A, "report", {"login": "x", "remote": "192.0.2.250", "pwhash": "x",
                                    "success": True, "attrs": {"spec": spec}})
        assert r.status_code == 200, r.text
        return None
    if entry == "custom":
        r = post(PORT_A, "lsop", {"attrs": {"spec": spec}})
        return r.json()["r_attrs"]["lsstate"]
    if entry == "reset":
        r = post(PORT_A, "reset", {"login": "R:" + spec, "ip": "192.0.2.251"})
        assert r.status_code == 200, r.text
        return None
    if entry == "canonicalize":
        r = post(PORT_A, "reset", {"login": "C:" + spec, "ip": "192.0.2.252"})
        assert r.status_code == 200, r.text
        return None
    raise ValueError(entry)


def wait_for(pred, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.2)
    return pred()


class TestLuaStatesRuntime(unittest.TestCase):

    # Blacklist/whitelist changes made at request time, in the setNumLuaStates() states, must be
    # applied and replicated exactly once, also while a console command runs in those states;
    # static entries from the config are sent to the sibling once
    def test_RuntimeListChanges(self):
        with tempfile.TemporaryDirectory(dir=".") as tmpdir:
            conf_a = os.path.join(tmpdir, "a.conf")
            conf_b = os.path.join(tmpdir, "b.conf")
            log_a = os.path.join(tmpdir, "a.log")
            log_b = os.path.join(tmpdir, "b.log")
            with open(conf_a, "w") as f:
                f.write(CONFIG_A)
            with open(conf_b, "w") as f:
                f.write(CONFIG_B)
            cmd = ["../wforce/wforce", "-D", "-R", REGEXES, "-C"]
            with open(log_b, "w") as lb, open(log_a, "w") as la:
                with running_process_on_port(cmd + [conf_b], PORT_B, stdout=lb, stderr=lb, close_fds=True):
                    with running_process_on_port(cmd + [conf_a], PORT_A, stdout=la, stderr=la, close_fds=True):
                        self.run_checks(conf_a, log_a, log_b)

    def run_checks(self, conf_a, log_a, log_b):
        failures = []
        states = {}  # entry point -> set of Lua state ids seen

        # static config entries: sent to the sibling once each (before: 1 + NUM_LUA_STATES times)
        self.assertTrue(wait_for(lambda: all("192.0.2.%d/32" % i in lists(PORT_B)[0]
                                             for i in range(1, NUM_STATIC + 1))))
        time.sleep(1)
        metrics = requests.get("http://127.0.0.1:%d/metrics" % PORT_A, auth=auth()).text
        sent = re.findall(r'wforce_replication_sent_total\{sibling="127.0.0.1:%d",status="ok"\} (\d+)'
                          % REPL_B, metrics)
        static_rcvd = [len([l for l in open(log_b) if "addBLEntry" in l and "ip=192.0.2.%d/32 " % i in l])
                       for i in range(1, NUM_STATIC + 1)]

        # console commands run in every Lua state with the flag set on the console thread; requests
        # handled meanwhile by the worker threads must not be affected
        stop = threading.Event()
        console_runs = [0]

        def console_loop():
            while not stop.is_set():
                subprocess.run(["../wforce/wforce", "-c", conf_a, "-R", REGEXES, "-e",
                                "local t = os.clock() + 0.05 while os.clock() < t do end"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                console_runs[0] += 1
        console = threading.Thread(target=console_loop)
        console.start()

        all_keys = []
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=PER_BATCH) as ex:
                for entry in ENTRY_POINTS:
                    for listname in ["black", "white"]:
                        for kind in KINDS:
                            keys = [Keys(kind) for _ in range(PER_BATCH)]
                            for op in [listname + "list", "un" + listname + "list"]:
                                res = list(ex.map(lambda k: call(entry, k.spec(op)), keys))
                                states.setdefault(entry, set()).update(s for s in res if s)
                                adding = not op.startswith("un")
                                idx = 0 if listname == "black" else 1

                                def ok_a():
                                    l = lists(PORT_A)[idx]
                                    return all((k.token() in l) == adding for k in keys)

                                def ok_b():
                                    l = lists(PORT_B)[idx]
                                    return all((k.token() in l) == adding for k in keys)
                                if not wait_for(ok_a, 5):
                                    failures.append("A: %s %s%s not applied" % (entry, op, kind))
                                if not wait_for(ok_b, 5):
                                    failures.append("B: %s %s%s not replicated" % (entry, op, kind))
                            all_keys += [(entry, listname, k) for k in keys]
                # custom GET endpoint: fixed blacklistLogin, keys come back in the reply
                gets = list(ex.map(lambda _: requests.get("http://127.0.0.1:%d/?command=lsget" % PORT_A,
                                                          auth=auth()).text, range(4 * PER_BATCH)))
        finally:
            stop.set()
            console.join()

        bl_a = lists(PORT_A)[0]
        states["customget"] = set()
        for g in gets:
            m = re.search(r"get-([0-9a-fx]+)-\d+", g)
            if not m or m.group(0) not in bl_a:
                failures.append("customget: %r not blacklisted" % g)
            else:
                states["customget"].add(m.group(1))

        # every runtime change logged exactly once on A (applied once) and on B (replicated once)
        out_a = open(log_a).read().splitlines()
        out_b = open(log_b).read().splitlines()
        for entry, listname, k in all_keys:
            ev = "BLEntry" if listname == "black" else "WLEntry"
            tok = k.token()
            for name, out in (("A", out_a), ("B", out_b)):
                for what in ("add", "delete"):
                    # "|": the reset handler's own deletes for the login it got, which is a spec here
                    n = len([l for l in out if what + ev in l and tok in l and "|" not in l])
                    if n != 1:
                        failures.append("%s: %s %s %s%s logged %d times" % (name, entry, what, listname, k.kind, n))

        # Lua states used per entry point, from the LSTEST log lines (covers report/reset/canonicalize too)
        for l in out_a:
            if "LSTEST" in l:
                st = re.search(r'state="?([0-9a-fx]+)', l)
                wh = re.search(r'where="?([a-z]+)', l)
                if st and wh:
                    states.setdefault(wh.group(1), set()).add(st.group(1))
        self.assertGreater(console_runs[0], 5)
        self.assertEqual(len(failures), 0, "%d failures:\n" % len(failures) + "\n".join(failures[:40]))
        for entry in ENTRY_POINTS + ["customget"]:
            self.assertEqual(len(states.get(entry, ())), NUM_LUA_STATES, entry)
        self.assertEqual(sorted(set(static_rcvd)), [1])
        self.assertEqual(sent, [str(NUM_STATIC)])
