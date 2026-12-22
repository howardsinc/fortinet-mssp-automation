#!/usr/bin/env python3
"""Offline tests of the connector: no box, no FortiGate, no login. Run before every install.

    python sdwan-bgp-loopback/scripts/connector_offline_test.py

It loads connector.py by path and replaces the SSH session with a scripted one, so the loop of
run_commands (send, detect a refused line, stop, unwind, mask) is tested without a device.
"""
import importlib.util
import sys
import types
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent / "connector" / "dhoward-sdwan-provision"
spec = importlib.util.spec_from_file_location("conn", FOLDER / "connector.py")
conn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conn)
real = conn._lab()                       # the lab's fgt_ssh.py: its ERROR_RE and mask are used as they are

CONFIG = {"host": "192.0.2.10", "port": 22, "username": "admin", "password": "Secret-PW-1", "timeout": 5}
FAILS = []


def check(name, cond):
    print(("ok    " if cond else "FAIL  ") + name)
    if not cond:
        FAILS.append(name)


class FakeSession:
    """Answers from a script: {line: output}. Records what was sent."""
    script = {}
    sent = []
    die_on = None

    def __init__(self, host, username, password, port=22, timeout=20):
        FakeSession.sent = []

    def run(self, line, timeout=20.0):
        FakeSession.sent.append(line)
        if FakeSession.die_on and line == FakeSession.die_on:
            raise TimeoutError("no prompt after 20s; tail='192.0.2.10 Secret-PW-1'")
        return FakeSession.script.get(line, "")

    def close(self):
        pass


conn._lab = lambda: types.SimpleNamespace(FgtSession=FakeSession, ERROR_RE=real.ERROR_RE, mask=real.mask)


def run(commands, script=None, die_on=None, **params):
    FakeSession.script, FakeSession.die_on = script or {}, die_on
    return conn.op_run_commands(CONFIG, dict(commands=commands, **params))


# ---- prepare
check("prepare drops blank lines and comments",
      conn.prepare("# a note\n\nconfig system global\n    set alias x\nend\n") == ["config system global", "    set alias x", "end"])
check("prepare accepts a list", conn.prepare(["get system status", "", "# no"]) == ["get system status"])
for bad, why in (("", "empty"), ("# only a comment", "comment only"), ("get system status\nexecute factoryreset", "factory reset"),
                 ("exec formatlogdisk", "format log disk"), ("execute disk format 1", "disk format")):
    try:
        conn.prepare(bad)
        check(f"prepare refuses: {why}", False)
    except conn.ConnectorError:
        check(f"prepare refuses: {why}", True)
check("prepare lets a restore and a reboot through", len(conn.prepare("execute restore config flash 5\nexecute reboot")) == 2)

# ---- every line accepted
r = run("config system interface\nedit port3\nset alias test\nend")
check("all accepted: ok, 4 of 4 sent", r["ok"] and r["sent"] == 4 and r["total"] == 4 and r["not_sent"] == 0 and r["stopped_at"] is None)
check("one login is reported", r["login_attempts"] == 1)

# ---- a refused line stops the run and unwinds
bad_out = "command parse error before 'bogus'\nCommand fail. Return code -61"
r = run("config system global\nset bogus 1\nset alias never\nend", {"set bogus 1": bad_out})
check("refused line: not ok, stopped at line 2", (not r["ok"]) and r["stopped_at"] == 2 and r["errors"] == 1)
check("refused line: the lines after it are not sent", r["sent"] == 2 and r["not_sent"] == 2 and "set alias never" not in FakeSession.sent)
check("refused line: unwound with end four times", FakeSession.sent[-4:] == ["end"] * 4)
check("refused line: the FortiOS answer is returned", "parse error" in r["results"][1]["output"] and r["results"][1]["error"])

# ---- stop_on_error off: keeps going, still not ok
r = run("get a\nget b\nget c", {"get b": "command parse error before 'b'"}, stop_on_error=False)
check("stop off: all 3 sent, 1 error, not ok", r["sent"] == 3 and r["errors"] == 1 and not r["ok"] and r["stopped_at"] is None)
r = run("get a\nget b", {"get b": "command parse error"}, stop_on_error="false")
check("stop off given as the text false", r["sent"] == 2 and r["stopped_at"] is None)

# ---- nothing secret leaves
r = run("config vpn ipsec phase1-interface\nedit t1\nset psksecret My-Tunnel-Key\nend",
        {"edit t1": "new entry 't1' added, peer 192.0.2.10 with Secret-PW-1"})
flat = repr(r)
check("the tunnel key is masked in the echoed command", "My-Tunnel-Key" not in flat and "set psksecret ***" in flat)
check("the password and the address are not in the result", "Secret-PW-1" not in flat and "192.0.2.10" not in flat)

# ---- the session dies half-way
r = run("get a\nget b\nget c", die_on="get b")
check("session lost: not ok, reported, nothing more sent", (not r["ok"]) and r["session_error"] and r["sent"] == 2 and r["not_sent"] == 1)
check("session lost: the error text carries no password and no address",
      "Secret-PW-1" not in r["session_error"] and "192.0.2.10" not in r["session_error"])

# ---- no login in the configuration
try:
    conn.op_run_commands({"host": "192.0.2.10"}, {"commands": "get system status"})
    check("refuses to run without a login in the configuration", False)
except conn.ConnectorError:
    check("refuses to run without a login in the configuration", True)

# ---- the status parser
first = "Version: FortiGate-ARM64-AWS v7.6.8,build3744,250101 (GA.M)"
rest = "\nSerial-Number: FGVMXXXX000000\nBIOS version: 04000002\nHostname: spoke-2\nOperation Mode: NAT\nCurrent HA mode: standalone\n"
for name, text in (("plain", first + rest), ("prompt in front", "sdwan-spoke-2 # " + first + rest),
                   ("CRLF", ("spoke-2 $ " + first + rest).replace("\n", "\r\n")), ("prompt on its own line", "spoke-2 # \n" + first + rest)):
    p = conn.parse_status(text)
    check(f"status parser: {name}", p.get("version", "").startswith("FortiGate-ARM64-AWS v7.6.8") and p.get("hostname") == "spoke-2")
check("status parser: no version line gives no version", "version" not in conn.parse_status(rest))

# ---- the address of the gate: the operation's, else the configuration's
check("the address comes from the configuration when the operation names none",
      conn._settings(CONFIG)["host"] == "192.0.2.10" and conn._settings(CONFIG, {})["host"] == "192.0.2.10")
check("the operation's address wins over the configuration's",
      conn._settings(CONFIG, {"host": " 198.51.100.7 "})["host"] == "198.51.100.7")
customer_only = {"username": "admin", "password": "Secret-PW-1", "tenant": "as_number: 65000"}
check("a customer's configuration has no address of its own: the operation brings it",
      conn._settings(customer_only, {"host": "198.51.100.7"})["host"] == "198.51.100.7")
try:
    conn._settings(customer_only, {})
    check("no address anywhere is refused", False)
except conn.ConnectorError:
    check("no address anywhere is refused", True)
r = conn.op_run_commands(customer_only, {"commands": "get system status", "host": "198.51.100.7"})
check("run_commands takes the address as a parameter", r["ok"] and r["sent"] == 1)
FakeSession.script = {"get a": "peer 198.51.100.7"}
r = conn.op_run_commands(customer_only, {"commands": "get a", "host": "198.51.100.7"})
check("an address given as a parameter is not in the result either", "198.51.100.7" not in repr(r))

# ---- the lab code inside the connector (lab/, carried unchanged from the reference design): the pin, the six renders,
# ---- the refused inputs. Fixtures: ../tests/lab-golden, written by the same script from the lab's own files.
import hashlib
import json

FIX = Path(__file__).resolve().parent.parent / "tests" / "lab-golden"
load = lambda name: json.loads((FIX / name).read_text(encoding="utf-8"))  # noqa: E731
tenant, sites, variants, golden, refused = (load(n) for n in ("tenant.json", "sites.json", "variants.json",
                                                              "golden.json", "refused.json"))
KEY = "Offline-Tunnel-Key-7"
CUSTOMER = {"tenant": tenant, "psk": KEY, "username": "admin", "password": "Secret-PW-1"}

pin = conn.lab_pin()
check(f"the carried lab files match their pin (lab commit {str(pin.get('lab_commit'))[:7]}, schema {pin.get('schema_version')})",
      pin["present"] and pin["intact"] and pin["files"] == 9)
check("runtime_check reports the pin", conn.op_runtime_check({}, {})["lab"]["intact"] is True)
check("the placeholders are the lab's own (golden/values.fixture.yaml)", conn.PLACEHOLDERS == golden["values"])


def others(key, pool):
    return [s for s in pool if s["key"] != key]


def site_of(key, pool):
    return next(s for s in pool if s["key"] == key)


for t in golden["targets"]:
    r = conn.op_render_site(CUSTOMER, {"site": site_of(t["device"], sites), "other_sites": others(t["device"], sites)})
    check(f"render {t['device']}: the lab's golden SHA-256, stages {t['stages']}, {t['lines']} lines",
          r["ok"] and r["sha256"] == t["sha256"] and r["site"]["stages"] == t["stages"] and r["lines"] == t["lines"]
          and hashlib.sha256(r["config"].encode("utf-8")).hexdigest() == t["sha256"])
    check(f"render {t['device']}: the tunnel key is not in the result", KEY not in repr(r) and "<PSK>" in r["config"])
for v in golden["variants"]:
    pool = [variants[v["name"]] if s["key"] == v["device"] else s for s in sites]
    r = conn.op_render_site(CUSTOMER, {"site": variants[v["name"]], "other_sites": others(v["device"], pool)})
    check(f"render variant {v['name']}: the lab's golden SHA-256, stages {v['stages']}",
          r["ok"] and r["sha256"] == v["sha256"] and r["site"]["stages"] == v["stages"] and r["writes_interfaces"] is True)

# one record is one site: a spoke rendered alone must be the spoke rendered among its neighbours
for t in golden["targets"]:
    if not t["device"].startswith("spoke"):
        continue
    r = conn.op_render_site(CUSTOMER, {"site": site_of(t["device"], sites)})
    check(f"render {t['device']} alone, without the other sites: the same SHA-256", r["ok"] and r["sha256"] == t["sha256"])
v = golden["variants"][-1]
r = conn.op_render_site(CUSTOMER, {"site": json.dumps(variants[v["name"]])})
check(f"render {v['name']} alone, the site given as JSON text: the same SHA-256", r["ok"] and r["sha256"] == v["sha256"])

r = conn.op_validate_site(CUSTOMER, {"site": variants["spoke-2.dhcp-both-wans"]})
s = r["site"] or {}
check("validate: the derived values of the DHCP site (loopback, both circuits DHCP, VLAN names, stages)",
      r["ok"] and r["refused"] is None and s.get("loopback") == "172.20.0.2" and s.get("lan_cidr") == "10.210.30.0/24"
      and [c["mode"] for c in s["circuits"]] == ["dhcp", "dhcp"] and [c["port"] for c in s["circuits"]] == ["port1", "port2"]
      and [x["name"] for x in s["vlans"]] == ["VLAN_11", "VLAN_20"] and s["stages"] == "ABDEFGI" and r["writes_interfaces"])
check("validate returns no configuration", "config" not in r and "sha256" not in r)

# every input the lab refuses is refused here, with the lab's sentence, and nothing is rendered
wrong = []
for case in refused:
    params = {"site": site_of(case["device"], case["sites"]), "other_sites": others(case["device"], case["sites"]),
              "tenant": case["tenant"]}
    if case["stages"]:
        params["stages"] = case["stages"]
    for op in (conn.op_validate_site, conn.op_render_site):
        r = op(CUSTOMER, params)
        if r["ok"] or r["refused"] != case["sentence"] or "config" in r:
            wrong.append(f"{case['name']} ({op.__name__}): {r['refused']!r}")
check(f"the {len(refused)} inputs the lab refuses are refused with the lab's sentence, by both operations", not wrong)
for w in wrong[:5]:
    print("        " + w)

# the customer's configuration
r = conn.op_render_site({"tenant": tenant}, {"site": site_of("spoke-2", sites)})
check("no tunnel key in the configuration: refused, with a sentence",
      (not r["ok"]) and "tunnel key" in (r["refused"] or "") and "config" not in r)
r = conn.op_render_site({"tenant": yaml_text, "psk": KEY} if (yaml_text := json.dumps(tenant)) else {}, {"site": site_of("spoke-2", sites)})
check("customer values typed as text in the configuration are read", r["ok"] and r["sha256"] == golden["targets"][3]["sha256"])
for bad_config, why in (({"psk": KEY}, "no customer values"), ({"tenant": "as_number: [1, 2", "psk": KEY}, "unreadable customer values")):
    try:
        conn.op_validate_site(bad_config, {"site": site_of("spoke-2", sites)})
        check(f"{why}: an error, not an answer", False)
    except conn.ConnectorError:
        check(f"{why}: an error, not an answer", True)
try:
    conn.op_validate_site(CUSTOMER, {})
    check("no site given: an error", False)
except conn.ConnectorError:
    check("no site given: an error", True)

# the health check of a customer's configuration: the lab's check of the customer values, no device
check("health: a customer's configuration with good values passes without a device", conn.health(CUSTOMER) is True)
for bad_config, why in (({}, "neither an address nor customer values"),
                        ({"tenant": dict(tenant, as_number="sixty-five thousand")}, "customer values the lab refuses")):
    try:
        conn.health(bad_config)
        check(f"health refuses: {why}", False)
    except conn.ConnectorError as e:
        check(f"health refuses: {why}", True)

# a carried file that no longer matches its pin stops everything
real_pin = conn.lab_pin
conn._LABCODE = None
conn.lab_pin = lambda: {"present": True, "intact": False, "different": ["lab/templates/spoke.conf.j2"]}
try:
    conn.op_render_site(CUSTOMER, {"site": site_of("spoke-2", sites)})
    check("a carried file that differs from its pin: nothing is rendered", False)
except conn.ConnectorError as e:
    check("a carried file that differs from its pin: nothing is rendered", "spoke.conf.j2" in str(e))
conn.lab_pin = real_pin
check("the lab's plain module name is not left behind in the runtime", "sdwan_schema" not in sys.modules)

# ---- the run on a device, against a scripted FortiGate: the wiring of check_device, snapshot,
# ---- config_hash, restore, push and verify around the lab's own functions. No device, no login.
import re


class FakeGate:
    """A spoke that answers the commands the lab's run sends. `provisioned` False is day-0."""

    def __init__(self, provisioned=False, local_port=None, arrives_on="10.210.24.10", serial="FGVMTEST00000001"):
        self.provisioned, self.local_port, self.arrives_on, self.serial = provisioned, local_port, arrives_on, serial
        self.revisions = {1: "day-0"}
        self.config = "config system global\n    set hostname \"sdwan-spoke-2\"\nend"
        self.saved = {1: self.config}
        self.sent, self.logins, self.closed = [], 0, 0
        gate = self

        class _Sock:
            def getsockname(self):
                if gate.local_port is None:
                    raise OSError("no socket")
                return ("10.0.0.5", gate.local_port)

        class _Transport:
            sock = _Sock()

        class _Client:
            def get_transport(self):
                return _Transport()

        self.client = _Client()

    def login(self, _settings):
        self.logins += 1
        return self

    def close(self):
        self.closed += 1

    def run(self, line, timeout=20.0):
        self.sent.append(line)
        cmd = line.strip()
        if cmd == "get system status":
            return ("Version: FortiGate-ARM64-AWS v7.6.8,build3744,250101 (GA.M)\nSerial-Number: " + self.serial +
                    "\nLicense Status: Valid\nHostname: sdwan-spoke-2\nOperation Mode: NAT\nCurrent HA mode: standalone")
        if cmd.startswith("get system session list"):
            return f"tcp     3599   198.51.100.7:{self.local_port} -                {self.arrives_on}:22  -               "
        if cmd == "get system interface":
            return ("name: port1   mode: static    ip: 10.210.24.10 255.255.255.0   status: up\n"
                    "name: port2   mode: static    ip: 10.210.25.10 255.255.255.0   status: up\n"
                    "name: port3   mode: static    ip: 10.210.30.10 255.255.255.0   status: up")
        if cmd == "get router info routing-table static":
            return ("S*      0.0.0.0/0 [10/0] via 10.210.24.1, port1, [10/0]\n"
                    "                  [10/0] via 10.210.25.1, port2, [20/0]")
        if cmd == "show vpn ipsec phase1-interface":
            return "config vpn ipsec phase1-interface\n" + ('    edit "H1_WAN1"\n    next\n' if self.provisioned else "") + "end"
        if cmd == "show router bgp":
            return "config router bgp\n" + ("    set as 65000\n" if self.provisioned else "") + "end"
        if cmd == "execute revision list config":
            return "ID TIME                   ADMIN  FROM  COMMENT\n" + "\n".join(
                f"  {i}  2026-11-25 10:00:00  admin  ssh  {c}" for i, c in sorted(self.revisions.items()))
        if cmd.startswith("execute backup config flash "):
            n = max(self.revisions) + 1
            self.revisions[n], self.saved[n] = cmd.split()[-1], self.config
            return "Please wait...\nConfig backed up to flash disk done."
        if cmd.startswith("execute restore config flash "):
            self.config = self.saved[int(cmd.split()[-1])]
            self.provisioned = False
            return "This operation will overwrite the current setting\nFile check OK."
        if cmd == "show":
            return self.config
        if cmd.startswith("show full-configuration"):
            return ""
        if cmd == "set not-a-fortios-setting 1":
            return "command parse error before 'not-a-fortios-setting'\nCommand fail. Return code -61"
        if cmd == "get vpn ipsec tunnel summary":
            return "\n".join(f"'{n}' 203.0.113.1:0  selectors(total,up): 1/1  rx(pkt,err): 5/0  tx(pkt,err): 5/0"
                             for n in ("H1_WAN1", "H1_WAN2", "H2_WAN1", "H2_WAN2")) if self.provisioned else ""
        if cmd == "get router info bgp summary":
            return ("172.20.255.1    4      65000     120     118       12    0    0 00:10:01        5\n"
                    "172.20.255.2    4      65000     120     118       12    0    0 00:10:01        5") if self.provisioned else ""
        if cmd == "diagnose sys sdwan health-check":
            return "Health Check(HUB_HC):\n" + "\n".join(
                f"Seq({i} {n}): state(alive), packet-loss(0.000%) latency(0.400), jitter(0.010), sla_map=0x1"
                for i, n in ((11, "H1_WAN1"), (12, "H1_WAN2"), (21, "H2_WAN1"), (22, "H2_WAN2"))) if self.provisioned else ""
        if cmd.startswith("execute ping ") and not cmd.startswith("execute ping-options"):
            return "3 packets transmitted, 3 packets received, 0% packet loss"
        return ""


real_login = conn._login
SPOKE2 = site_of("spoke-2", sites)
RUNNER = dict(CUSTOMER, verify_pings={"hub-1": "10.210.11.10", "hub-2": "10.210.12.10"})
AT = {"site": SPOKE2, "host": "198.51.100.7"}


def on(gate):
    conn._login = gate.login
    return gate


g = on(FakeGate())
r = conn.op_check_device(RUNNER, AT)
check("check_device, a day-0 device: ok, one login, the lab's checks and the device named",
      r["ok"] and r["refused"] is None and r["login_attempts"] == 1 and g.logins == 1 and g.closed == 1
      and r["device"]["version"].startswith("FortiGate-ARM64-AWS v7.6.8") and len(r["checks"]) >= 7
      and all(c["ok"] for c in r["checks"]))
check("check_device sends nothing that changes the device", not any(c.split()[0] in ("config", "set", "edit", "execute") for c in g.sent))
g = on(FakeGate(provisioned=True))
r = conn.op_check_device(RUNNER, AT)
check("check_device, a device that already has tunnels: refused, with the reason",
      (not r["ok"]) and "starting state" in r["refused"] and "tunnel" in r["refused"])
g = on(FakeGate())
r = conn.op_check_device(RUNNER, dict(AT, serial="FGVMOTHER0000002"))
check("check_device, another serial than the one given: refused", (not r["ok"]) and "serial" in r["refused"])
r = conn.op_check_device(RUNNER, dict(AT, serial="fgvmtest00000001"))
check("check_device, the right serial in another case: ok", r["ok"])
g = on(FakeGate(local_port=40222))
r = conn.op_check_device(RUNNER, AT)
arrived = [c for c in r["checks"] if "first circuit's port" in c["check"]][0]
check("check_device reads the port the session arrived on: port1, the first circuit", r["ok"] and arrived["detail"].startswith("port1"))
g = on(FakeGate(local_port=40222, arrives_on="10.210.25.10"))
r = conn.op_check_device(RUNNER, AT)
check("check_device, logged in through the second circuit's port: refused", (not r["ok"]) and "arrived on port2" in r["refused"])
g = on(FakeGate())
r = conn.op_check_device(RUNNER, {"site": dict(SPOKE2, lan_ip="100.64.0.10"), "host": "198.51.100.7"})
check("check_device, values the lab refuses: refused before any login", (not r["ok"]) and g.logins == 0 and r["login_attempts"] == 0)
r = conn.op_check_device(RUNNER, {"site": site_of("hub-1", sites), "other_sites": others("hub-1", sites), "host": "198.51.100.7"})
check("check_device, a hub: refused before any login (this solution provisions a spoke)",
      (not r["ok"]) and "provisions a spoke" in r["refused"] and g.logins == 0)

g = on(FakeGate())
r = conn.op_snapshot(RUNNER, {"host": "198.51.100.7", "comment": "offline-test"})
check("snapshot: a new revision number, one login", r["ok"] and r["revision"] == 2 and g.logins == 1 and len(r["sha256"]) == 64)
h1 = conn.op_config_hash(RUNNER, {"host": "198.51.100.7"})
check("config_hash: a hash and the revisions on the device", h1["ok"] and h1["revisions"] == [1, 2] and h1["sha256"] == r["sha256"])
try:
    conn.op_restore(RUNNER, {"host": "198.51.100.7", "revision": 9})
    check("restore of a revision the device does not have: an error text, not the end of the process", False)
except conn.ConnectorError as e:
    check("restore of a revision the device does not have: an error text, not the end of the process", "revision 9" in str(e))
r = conn.op_restore(RUNNER, {"host": "198.51.100.7", "revision": 2})
check("restore: sent, and the answer says the device reboots", r["ok"] and r["reboots"] and "File check OK" in r["device_said"])
try:
    conn.op_snapshot(RUNNER, {"host": "198.51.100.7", "comment": "no spaces allowed"})
    check("snapshot refuses a comment FortiOS would misread", False)
except conn.ConnectorError:
    check("snapshot refuses a comment FortiOS would misread", True)

g = on(FakeGate())
r = conn.op_push(RUNNER, AT)
want_cmds = golden["targets"][3]
sent_config = [c for c in g.sent if c.strip().startswith("set psksecret")]
check("push, a day-0 device: checks pass, snapshot taken, every command sent, one login",
      r["ok"] and r["pushed"] and r["snapshot_revision"] == 2 and r["push"]["sent"] == r["push"]["of"] == r["commands"]
      and r["push"]["error_line"] is None and g.logins == 1 and r["config_sha256"] == want_cmds["sha256"])
check("push sends the real tunnel key to the device, and the answer does not hold it",
      sent_config and all(c.strip() == "set psksecret " + KEY for c in sent_config) and KEY not in repr(r))
check("push: no address and no password in the answer", "198.51.100.7" not in repr(r) and "Secret-PW-1" not in repr(r))
order = [i for i, c in enumerate(g.sent) if c.startswith("execute backup config flash")]
first_change = next(i for i, c in enumerate(g.sent) if c.strip().startswith("config system") and i > 8)
check("push takes the snapshot before the first change", order and order[0] < first_change)
g = on(FakeGate(provisioned=True))
r = conn.op_push(RUNNER, AT)
check("push, a device that is not in its starting state: refused, nothing sent, no snapshot",
      (not r["ok"]) and (not r["pushed"]) and "starting state" in r["refused"] and "snapshot_revision" not in r
      and not any(c.startswith("execute backup") or c.strip().startswith("set ") for c in g.sent))
g = on(FakeGate())
r = conn.op_push(RUNNER, dict(AT, break_at=40))
check("push with a command broken on purpose: stops at that command, not ok, the snapshot number returned",
      (not r["ok"]) and (not r["pushed"]) and r["push"]["error_line"] == 40 and r["push"]["sent"] == 40
      and r["snapshot_revision"] == 2 and "parse error" in r["push"]["error_text"])

g = on(FakeGate(provisioned=True))
real = conn._site_run(RUNNER, AT, real_key=True)[1]["rendered"]
g.config = real
r = conn.op_verify(RUNNER, AT)
check("verify, a provisioned device: proven (every setting, 4 of 4 tunnels, BGP with both hubs, SLA, pings)",
      r["ok"] and r["proven"] and r["settings"]["on_device"] == r["settings"]["checked"] > 200
      and r["tunnels"]["up"] == r["tunnels"]["expected"] and len(r["tunnels"]["up"]) == 4
      and r["bgp"]["established"] == ["hub-1", "hub-2"] and len(r["sla"]["inside"]) == 4
      and r["pings"]["LAN"] == {"hub-1": 3, "hub-2": 3} and set(r["pings"]) == {"LAN", "VLAN_11", "VLAN_20"})
check("verify: the tunnel key, the address and the password are not in the answer",
      KEY not in repr(r) and "198.51.100.7" not in repr(r) and "Secret-PW-1" not in repr(r))
check("verify changes nothing but the ping options", not any(c.strip().split()[0] in ("config", "set", "edit") for c in g.sent))
g = on(FakeGate())
r = conn.op_verify(RUNNER, AT)
check("verify, a device with nothing on it: not proven, and it says what is missing",
      (not r["ok"]) and (not r["proven"]) and r["settings"]["on_device"] < r["settings"]["checked"] and r["tunnels"]["up"] == [])
g = on(FakeGate(provisioned=True))
g.config = real
r = conn.op_verify(CUSTOMER, AT)
check("verify without ping targets in the configuration: proven on the rest, and it says no ping was run",
      r["proven"] and isinstance(r["pings"], str))
conn._login = real_login
check("the lab's plain module names are not left behind after the run code loaded",
      not any(n in sys.modules for n in ("sdwan_schema", "render", "undo", "device_baseline")))
try:
    conn.op_config_hash({"tenant": tenant, "psk": KEY}, {"host": "198.51.100.7"})
    check("a device operation without a login in the configuration: an error before any connection", False)
except conn.ConnectorError as e:
    check("a device operation without a login in the configuration: an error before any connection", "username" in str(e))

# ---- the form: a record of the module becomes the lab's site values
RECORD = {"name": "spoke-2", "hostname": "sdwan-spoke-2", "siteId": 2, "mgmtAddress": "198.51.100.7",
          "lanPort": "port3", "lanIp": "10.210.30.10", "lanMask": "255.255.255.0",
          "wan1Port": "port1", "wan1Mode": {"itemValue": "DHCP", "@id": "/api/3/picklists/x"},
          "wan2Port": "port2", "wan2Mode": None, "fiveGPort": "",
          "vlans": "11, 192.168.11.1/24\n20,172.16.20.1/24\n", "serialNumber": ""}
want = dict(variants["spoke-2.dhcp-both-wans"])
want.pop("site_server_ip")               # the form has no such field: the lab's variant keeps it for its ZTNA stage
got = conn.site_from_record(RECORD, "2.1.0")
check("a record with both WANs left on DHCP becomes the lab's DHCP site values",
      got == dict(want, transports=[dict(x, mode="dhcp") for x in want["transports"]]))
r = conn.op_render_site(CUSTOMER, {"record": RECORD})
check("the record renders the lab's golden file of that variant (the same SHA-256)",
      r["ok"] and r["sha256"] == next(v["sha256"] for v in golden["variants"] if v["name"] == "spoke-2.dhcp-both-wans"))
static = dict(RECORD, wan1Mode="Static", wan1Ip="10.210.24.10", wan1Mask="255.255.255.0", wan1Gateway="10.210.24.1",
              wan2Mode={"itemValue": "DHCP"})
r = conn.op_render_site(CUSTOMER, {"record": json.dumps(static)})
check("WAN1 static and WAN2 on DHCP, the record given as JSON text: the lab's golden file of that variant",
      r["ok"] and r["sha256"] == next(v["sha256"] for v in golden["variants"] if v["name"] == "spoke-2.dhcp-wan2"))
for bad, why, word in ((dict(RECORD, siteId="two"), "a site ID that is not a number", "whole number"),
                       (dict(RECORD, vlans="11 192.168.11.1"), "a VLAN line without a prefix length", "VLANs, line 1"),
                       (dict(RECORD, wan1Mode="PPPoE"), "an addressing that is neither DHCP nor Static", "DHCP or Static"),
                       (dict(RECORD, lanIp=""), "no LAN address", "lan_ip is required"),
                       (dict(RECORD, wan1Mode="Static"), "a static circuit with no address", "gateway"),
                       (dict(RECORD, wan1Port="", wan2Port=""), "no circuit at all", "transports")):
    r = conn.op_validate_site(CUSTOMER, {"record": bad})
    check(f"the form refuses {why}, with a sentence", (not r["ok"]) and word in (r["refused"] or ""))
g = on(FakeGate(local_port=40222))
r = conn.op_check_device(RUNNER, {"record": dict(static, wan2Mode="Static", wan2Ip="10.210.25.10", wan2Mask="255.255.255.0",
                                                 wan2Gateway="10.210.25.1", serialNumber="FGVMTEST00000001")})
check("check_device from a record: the address and the serial come from the record", r["ok"] and g.logins == 1
      and any(c["check"] == "serial number" and c["ok"] for c in r["checks"]) and "198.51.100.7" not in repr(r))
conn._login = real_login

# ---- what a record shows: every run operation returns a verdict, a log line and its texts
g = on(FakeGate(local_port=40222))
r = conn.op_render_site(CUSTOMER, {"record": RECORD})
check("render says a sentence, a log line and the derived values as text",
      r["verdict"].startswith("Rendered") and r["log_line"].endswith(r["verdict"]) and "loopback 172.20.0.2" in r["derived_text"]
      and "WAN1 on port1: DHCP" in r["derived_text"])
r = conn.op_validate_site(CUSTOMER, {"record": dict(RECORD, siteId="two")})
check("a refusal says its sentence as the verdict too", r["verdict"].startswith("Refused: Site ID must be a whole number"))
r = conn.op_check_device(RUNNER, AT)
check("check_device says a verdict and lists its checks as text", "starting state" in r["verdict"] and "ok   FortiOS version" in r["checks_text"]
      and r["device_text"].startswith("FortiGate-ARM64-AWS v7.6.8, serial"))
g = on(FakeGate())
r = conn.op_push(RUNNER, AT)
check("push says what it sent and names the snapshot", r["verdict"].startswith("Pushed") and "snapshot revision 2" in r["verdict"]
      and "no FortiOS error" in r["push_text"] and r["changed"] is True)
g = on(FakeGate())
r = conn.op_push(RUNNER, dict(AT, break_at=40))
check("a push that stops says where and what FortiOS refused", "stopped at command 40" in r["verdict"] and "FortiOS said" in r["push_text"])
g = on(FakeGate(provisioned=True))
r = conn.op_push(RUNNER, AT)
check("a refused push says that nothing was changed", r["verdict"].endswith("Nothing was changed.") and r["changed"] is False)
g = on(FakeGate(provisioned=True))
g.config = real
r = conn.op_verify(RUNNER, AT)
check("verify says Proven and writes the evidence as text", r["verdict"].startswith("Proven:") and "tunnels up: 4 of 4" in r["evidence_text"]
      and "ping from the VLAN_20 address" in r["evidence_text"] and KEY not in repr(r))


def refuse_login(_settings):
    raise conn.ConnectorError(conn.REFUSED)


conn._login = refuse_login
for op, name in ((conn.op_check_device, "check_device"), (conn.op_push, "push"), (conn.op_verify, "verify")):
    r = op(RUNNER, AT)
    check(f"{name}: a login the gate refuses is an answer with its sentence, not a failed step",
          (not r["ok"]) and "refused the login" in r["verdict"] and r["login_attempts"] == 1)
conn._login = real_login
python_text = repr(dict(RECORD, wan2Mode=None))
check("a record that arrives as Python-style text is read", conn.op_validate_site(CUSTOMER, {"record": python_text})["ok"])

# ---- the agent's tool (scripts/site_deploy.py): a site file becomes the record the form would hold.
# ---- Its mapping is the reverse of the connector's site_from_record, so the two are held together here.
import yaml

spec_sd = importlib.util.spec_from_file_location("site_deploy", Path(__file__).resolve().parent / "site_deploy.py")
sd = importlib.util.module_from_spec(spec_sd)
spec_sd.loader.exec_module(sd)


def as_typed(site):
    """A lab site as the form can hold it: the lab's rule for an unstated mode, nothing the form lacks."""
    out = {k: site[k] for k in ("key", "hostname", "site_id", "lan_port", "lan_ip", "lan_mask")}
    out["transports"] = [dict({k: t[k] for k in ("name", "port", "ip", "mask", "gateway") if k in t},
                              mode=t.get("mode") or ("static" if "ip" in t else "dhcp")) for t in site["transports"]]
    if site.get("vlans"):
        out["vlans"] = site["vlans"]
    return out


for name, site in [(s["key"], s) for s in sites if s.get("role") == "spoke"] + sorted(variants.items()):
    back = conn.site_from_record(sd.record_fields(site), "2.1.0")
    got = {k: v for k, v in back.items() if k not in ("schema_version", "role", "modules")}
    check(f"site file to record and back, {name}: the connector reads the site that was written", got == as_typed(site))
for v in golden["variants"]:
    r = conn.op_render_site(CUSTOMER, {"record": sd.record_fields(variants[v["name"]])})
    check(f"the record the tool writes for {v['name']} renders the lab's golden SHA-256", r["ok"] and r["sha256"] == v["sha256"])
dhcp_site = variants["spoke-2.dhcp-both-wans"]
f = sd.record_fields(dict(dhcp_site, transports=[{"name": "WAN1", "port": "port1"}]))
check("a site with one circuit: WAN2 and 5G are stated as empty, and the connector reads one circuit",
      f["wan2Port"] == "" and f["fiveGPort"] == ""
      and [t["name"] for t in conn.site_from_record(f, "2.1.0")["transports"]] == ["WAN1"])
for bad, why in ((dict(dhcp_site, transports=[{"name": "WAN2", "port": "port2"}]), "the first circuit is not WAN1"),
                 (dict(dhcp_site, transports=[{"name": "WAN1", "port": "port1"}, {"name": "LTE", "port": "port4"}]),
                  "a circuit the form does not hold"),
                 (dict(dhcp_site, transports=[{"name": "WAN1", "port": "port1", "mode": "dhcp", "ip": "10.0.0.1"}]),
                  "a DHCP circuit that states an address"),
                 (dict(dhcp_site, customer="acme"), "a customer other than the one of version one"),
                 (dict(dhcp_site, role="hub"), "a hub"),
                 ({k: x for k, x in dhcp_site.items() if k != "site_id"}, "no site ID")):
    try:
        sd.record_fields(bad)
        check(f"the tool refuses a site file: {why}", False)
    except sd.SiteFileError:
        check(f"the tool refuses a site file: {why}", True)
r = conn.op_validate_site(CUSTOMER, {"record": sd.record_fields(yaml.safe_load(sd.TEMPLATE))})
check("the template the tool prints is a site the lab accepts", r["ok"] and r["site"]["loopback"].endswith(".12"))
shown = sd.mask_public("hub 8.8.8.8, LAN 10.210.30.10, loopback 172.20.0.2, serial FGVMMLTM12345678")
check("what the tool prints: public addresses and serial numbers are taken out, private addresses stay",
      "8.8.8.8" not in shown and "FGVMMLTM12345678" not in shown and "10.210.30.10" in shown and "172.20.0.2" in shown)
check("the read-back comparison: a picklist by its text, empty equals absent, a default that crept in is seen",
      sd.same("DHCP", {"itemValue": "DHCP"}) and sd.same("", None) and not sd.same("", "port2"))

# info.json and the code agree
info = json.loads((FOLDER / "info.json").read_text(encoding="utf-8"))
check("info.json lists exactly the operations the code has",
      sorted(o["operation"] for o in info["operations"]) == sorted(conn.OPERATIONS))
check("every operation that talks to a gate takes the address as a parameter",
      all(any(p["name"] == "host" for p in o["parameters"]) for o in info["operations"]
          if o["operation"] not in ("runtime_check", "validate_site", "render_site")))

print()
print("all offline tests passed" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
