#!/usr/bin/env python3
"""Offline tests of install_check.py: every state an installation can be in, with no box and no device.

    python sdwan-bgp-loopback/scripts/install_check_offline_test.py

Three things are tested. `assess`, which turns what was read into the RESULT and the NEXT lines:
for each state, is the next step the right one, and is it never a step that would write twice?
`gather`, with a stand-in for the box: does it only read, does nothing secret reach its facts, and
does a read that fails end the check instead of counting as "not there"? And `main`: what it
refuses before it reads anything.
"""
import copy
import importlib.util
import io
import json
import os
import sys
import types
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))        # build_lib, for the definition main() reads
spec = importlib.util.spec_from_file_location("install_check", HERE / "install_check.py")
ic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ic)

FAILS = []


def check(label, cond):
    print(("ok    " if cond else "FAIL  ") + label)
    if not cond:
        FAILS.append(label)


CID = "11111111-2222-3333-4444-555555555555"
ALL = ["password", "psk", "tenant", "username", "verify_pings"]
READY = {"version": ic.VER, "active": True, "status": "Completed"}
NO_LISTS = {n: False for n in ic.PICKLISTS}


def facts(**change):
    """A box with the whole solution on it. Each test takes something away."""
    f = {"folder_version": ic.VER, "gates_wanted": [], "expect": (36, 35), "built_file": False, "version": "8.0.1-6095",
         "connector": dict(READY),
         "configs": [{"name": "sdwan-lab", "config_id": CID, "filled": list(ALL)},
                     {"name": "spoke-2", "config_id": "g", "filled": ["host"]}],
         "customer_health": "Available",
         "picklists": {n: True for n in ic.PICKLISTS}, "staged": True, "live": True, "grant": True,
         "playbooks": [{"active": True, "steps": 36, "routes": 35, "trigger": True, "configs_used": [CID]}],
         "records": 0, "records_denied": False}
    f = copy.deepcopy(f)
    f.update(change)
    return f


def verdict(**change):
    rows, result, nxt, code = ic.assess(facts(**change))
    return {w: s for _n, w, s, _t in rows}, result, "\n".join(nxt), code, " ".join(t for _n, _w, _s, t in rows)


EMPTY = dict(connector=None, configs=[], customer_health=None, picklists=NO_LISTS,
             staged=False, live=False, grant=None, playbooks=[], records=None, records_denied=False)
NO_MODULE = dict(live=False, staged=False, playbooks=[], picklists=NO_LISTS, grant=None)

# ---- the install, state by state
st, result, nxt, code, _ = verdict()
check("a box with everything on it: installed, exit 0, and no command of the install is named",
      result == "installed" and code == 0 and "build_" not in nxt and "connector_test.py install" not in nxt)

st, result, nxt, code, _ = verdict(**EMPTY)
check("an empty box: the connector is next, then the check again; no other command of the install yet",
      code == 2 and "NEXT (agent)" in nxt and "connector_test.py install" in nxt and "run this check again" in nxt
      and "connector_test.py lab" not in nxt and "build_" not in nxt)
check("an empty box: the exit code 1 of the first install is announced as expected", "exit code 1" in nxt and "expected" in nxt)

st, result, nxt, code, _ = verdict(**dict(EMPTY, gates_wanted=["spoke-2"]))
check("an empty box and a gate the owner asked for: still the connector first", "connector_test.py install" in nxt and "NEXT (owner)" not in nxt)

st, result, nxt, code, _ = verdict(**dict(EMPTY, connector=dict(READY)))
check("the connector alone: the owner is next, with all four fields of the customer by their names in the form",
      code == 2 and "NEXT (owner)" in nxt and all(t in nxt for _k, t in ic.NEEDED) and "`sdwan-lab`" in nxt)
check("the connector alone: no build command is offered while the owner still has to type",
      "build_" not in nxt and "connector_test.py install" not in nxt)
check("the connector alone: its own check is named before the owner is asked to type, and has to pass",
      "connector_test.py lab" in nxt and nxt.index("connector_test.py lab") < nxt.index("NEXT (owner)")
      and "If it does not pass, stop" in nxt)

st, result, nxt, code, _ = verdict(**dict(EMPTY, connector={"version": ic.VER, "active": False, "status": "In-progress"}))
check("a connector the box is still installing: wait and check again, once; nothing is installed over it",
      code == 2 and result == "not installed yet" and "wait one minute" in nxt and "a second time, stop" in nxt
      and "connector_test.py install" not in nxt and st["connector"] == "wait")

some = [{"name": "sdwan-lab", "config_id": CID, "filled": ["password", "tenant", "username"]}]
st, result, nxt, code, _ = verdict(configs=some, customer_health=None, **NO_MODULE)
check("a customer without a tunnel key: only the tunnel key is asked for",
      "Tunnel key" in nxt and "Username" not in nxt.split("fill in on")[1].split("\n")[0] and "build_" not in nxt)

st, result, nxt, code, text = verdict(customer_health="refused", **NO_MODULE)
check("customer values the box does not accept: the owner corrects them, and is sent to the GUI for the reason",
      "NEXT (owner)" in nxt and "correct the Customer values" in nxt and "in the GUI" in nxt and "build_" not in nxt)

held = [{"name": "sdwan-lab", "config_id": CID, "filled": ALL + ["host"]}, {"name": "golden-fixture", "config_id": "x", "filled": ["psk", "tenant"]}]
st, result, nxt, code, text = verdict(configs=held, customer_health="not asked", **NO_MODULE)
check("a customer that holds an address: the owner empties the field, and the values count as not validated",
      "NEXT (owner)" in nxt and "empty the field FortiGate address" in nxt and "not validated" in nxt and "build_" not in nxt)
check("a leftover fixture is said, and neither it nor the customer counts as a gate",
      "left over" in text and "gates with an address: none" in text)

st, result, nxt, code, _ = verdict(**NO_MODULE)
check("configurations done, no module: plan, then build, the logout is said first, and the check comes again",
      code == 2 and "NEXT (agent)" in nxt and nxt.index("plan") < nxt.index("build_site_module.py build")
      and "logged out" in nxt and "Then run this check again" in nxt and "build_provision_playbook" not in nxt
      and "smoke" not in nxt and "NEXT (owner)" not in nxt)

st, result, nxt, code, _ = verdict(live=False, staged=True, playbooks=[], grant=None)
check("a module that is staged but not live: build again, which publishes", "finds the staging entry" in nxt and code == 2)

st, result, nxt, code, _ = verdict(grant=False, playbooks=[])
check("a live module without its role grant: a person grants it; the playbook waits",
      "NEXT (owner)" in nxt and "Settings > Roles" in nxt and "build_provision_playbook" not in nxt and st["module"] == "owner")

st, result, nxt, code, _ = verdict(playbooks=[])
check("module done, no playbook: the module's test, the dry run, then the build; nothing is removed, no connector check",
      code == 2 and nxt.index("build_site_module.py smoke") < nxt.index("--dry-run") < nxt.rindex("build_provision_playbook.py")
      and "--remove" not in nxt and "has to end with exit code 0" in nxt and "build no playbook" in nxt
      and "connector_test.py lab" not in nxt)

st, result, nxt, code, text = verdict(playbooks=[], records_denied=True)
check("a key the box refuses the site records, though the role grant is there: the owner grants its role; no playbook yet",
      code == 2 and "NEXT (owner)" in nxt and "role of the operator's key" in nxt and "build_provision_playbook" not in nxt
      and "smoke" not in nxt and st["module"] == "owner" and "may not read its records" in text)

st, result, nxt, code, _ = verdict(records_denied=True)
check("the same with the playbook on the box: installed, with the grant left for the owner",
      result == "installed, with something left for the owner" and code == 2 and "NEXT (agent)" not in nxt)

st, result, nxt, code, _ = verdict(playbooks=[], built_file=True)
check("no playbook, but the file of an earlier build is in the clone: clear it first",
      nxt.index("--remove") < nxt.index("build_site_module.py smoke") < nxt.index("--dry-run"))

st, result, nxt, code, _ = verdict(grant=None)
check("a role this key cannot read does not block, and the line says so", result == "installed" and code == 0)

# ---- states the install does not cover: stop, and never a second write
two = [{"active": True, "steps": 36, "routes": 35, "trigger": True, "configs_used": [CID]}] * 2
st, result, nxt, code, _ = verdict(playbooks=two)
check("two playbooks of the same name: STOP, exit 3, and no site record is to be created",
      result == "STOP" and code == 3 and "Create no site record" in nxt and "NEXT (agent)" not in nxt)

for label, book in (("inactive", dict(active=False)), ("with fewer steps", dict(steps=30)), ("without a trigger", dict(trigger=False)),
                    ("on a configuration that is gone", dict(configs_used=["another-id"]))):
    b = dict(two[0], **book)
    st, result, nxt, code, _ = verdict(playbooks=[b])
    check(f"a playbook {label}: STOP, and building a second one is ruled out",
          code == 3 and "Do not build a second one" in nxt and "NEXT (agent)" not in nxt)

st, result, nxt, code, _ = verdict(connector=None, configs=[], customer_health=None)
check("a playbook whose connector is gone: STOP, and the connector is not installed under it",
      code == 3 and "the connector it calls is not on the box" in nxt and "connector_test.py install" not in nxt)

st, result, nxt, code, _ = verdict(configs=[{"name": "spoke-2", "config_id": "g", "filled": ["host"]}], customer_health=None)
check("a playbook whose customer configuration is gone: STOP before the owner makes a new one",
      code == 3 and "it was built on is not on the box" in nxt and "NEXT (owner)" not in nxt and "create no site record" in nxt)

st, result, nxt, code, _ = verdict(connector={"version": "0.2.0", "active": True, "status": "Completed"})
check("another version of the connector on the box: STOP, the owner decides", code == 3 and "0.2.0" in nxt and "owner decides" in nxt)

st, result, nxt, code, _ = verdict(picklists=dict({n: True for n in ic.PICKLISTS}, **{ic.PICKLISTS[0]: False}))
check("a live module with a picklist missing: STOP", code == 3 and st["module"] == "STOP")

st, result, nxt, code, _ = verdict(live=False, staged=False, grant=None, picklists=NO_LISTS)
check("a playbook whose module is gone: STOP", code == 3 and "its module is not live" in nxt)

# ---- the notes
st, result, nxt, code, _ = verdict(gates_wanted=["spoke-2", "spoke-9"])
check("a gate the owner asked for and the box does not know: the owner creates its configuration, address only",
      code == 2 and "`spoke-9`" in nxt and "`spoke-2`" not in nxt and "nothing else" in nxt
      and result == "installed, with something left for the owner")

st, result, nxt, code, _ = verdict(version="7.6.4-5507")
check("another FortiSOAR version: the note names what is proven", "proven on 8.0.1 only" in nxt and code == 0)

st, result, nxt, code, text = verdict(configs=[{"name": "sdwan-lab", "config_id": CID, "filled": ["password", "psk", "tenant", "username"]}])
check("no ping targets: the line says a run then proves no pings", "no Ping targets" in text and result == "installed")

# ---- gather: a stand-in for the box
SECRETS = {"host": "8.8.4.4", "password": "Sup3r-Secret!", "psk": "tunnel-key-123456", "username": "soar-admin",
           "tenant": "as: 65000\nhubs:\n  hub-1: {wan1: 8.8.8.8}", "verify_pings": "hub-1: 10.0.0.10"}
BOXSAYS = "the customer values are refused: hubs.hub-1.wan1 (got 34.201.5.256) soar-host.example.net"


class Box:
    """Answers like a FortiSOAR, and remembers every call.
    kind: full (the whole solution), empty, busy (it publishes: 503 on the API), refused (the key: 401),
    page (the connector list is an error page), held (the customer holds an address), bad (customer values refused),
    bad400 (refused with an HTTP error), health503, nogrant (a live module nobody was granted), noconf (the
    connector's answer lacks its configurations), oddroles (the roles answer is no list)."""
    def __init__(self, kind="full"):
        self.kind, self.calls, self.kwargs = kind, [], {}

    def api(self, method, path, body=None, quiet=False, timeout=60, **more):
        self.calls.append((method, path))
        self.kwargs[path] = more
        if path == "/api/version":
            return {"version": "8.0.1-6095"}
        if self.kind == "refused":
            return {"_status": 401, "_text": '{"message": "An authentication exception occurred."}'}
        if self.kind == "busy" and path.startswith("/api/3/"):
            return {"_status": 503, "_text": "Service Unavailable"}
        if path.startswith("/api/integration/connectors/?page="):
            if self.kind == "page":
                return {"_status": 200, "_text": "<html><body>Bad Gateway</body></html>"}
            page = int(path.split("=")[1])
            mine = [] if self.kind == "empty" or page == 1 else [dict(READY, name=ic.NAME, config_count="2")]
            more = {"next": 2} if page == 1 else {"nextPage": None}      # both names of the link to the next page
            return dict({"data": [{"name": "another-connector"}] + mine}, **more)
        if self.kind == "empty":
            if path.startswith(f"/api/3/{ic.MODULE}"):
                return {"_status": 404, "_text": "No route found"}
            if path.startswith("/api/3/roles"):
                return {"_status": 403, "_text": "Forbidden"}
            return {"hydra:member": []}
        if path.startswith(f"/api/integration/connectors/{ic.NAME}/") and self.kind == "noconf":
            return {"id": 37, "operations": []}
        if path.startswith(f"/api/integration/connectors/{ic.NAME}/"):
            customer = {k: v for k, v in SECRETS.items() if k != "host" or self.kind == "held"}
            return {"configuration": [{"name": "sdwan-lab", "config_id": CID, "config": customer},
                                      {"name": "spoke-2", "config_id": "g", "config": {"host": SECRETS["host"], "port": 22, "username": ""}}]}
        if path.startswith("/api/integration/connectors/healthcheck/"):
            if self.kind == "bad":
                return {"status": "Disconnected", "message": BOXSAYS, "_status": False}
            if self.kind == "bad400":
                return {"_status": 400, "_text": BOXSAYS}
            if self.kind == "health503":
                return {"_status": 503, "_text": "Service Unavailable"}
            return {"status": "Available", "message": "Connector is available", "_status": True}
        if "picklist_names" in path:
            return {"hydra:member": [{"name": path.split("name=")[1].replace("%20", " ")}]}
        if "staging_model_metadatas" in path or path.startswith("/api/3/modules"):
            return {"hydra:member": [{"type": ic.MODULE}]}
        if path.startswith("/api/3/roles?"):
            return {"total": 1} if self.kind == "oddroles" else {"hydra:member": [{"name": ic.ROLE, "uuid": "r1"}]}
        if path.startswith("/api/3/roles/r1") and self.kind == "nogrant":
            return {"modulePermissions": [{"module": {"type": "alerts"}, "canCreate": True, "canRead": True, "canUpdate": True,
                                           "canDelete": True, "canExecute": True}]}
        if path.startswith(f"/api/3/{ic.MODULE}") and self.kind == "nogrant":
            return {"_status": 403, "_text": "Access denied"}
        if path.startswith("/api/3/workflows?name=") and self.kind == "nogrant":
            return {"hydra:member": []}
        if path.startswith("/api/3/roles/r1"):
            return {"modulePermissions": [{"module": {"type": ic.MODULE}, "canCreate": True, "canRead": True, "canUpdate": True,
                                           "canDelete": True, "canExecute": True}]}
        if path.startswith("/api/3/workflows?name="):
            return {"hydra:member": [{"name": ic.WORKFLOW, "@id": "/api/3/workflows/w1"}, {"name": ic.WORKFLOW + " copy", "@id": "/x"}]}
        if path.startswith("/api/3/workflows/w1"):
            steps = [{"arguments": {"connector": ic.NAME, "config": CID}}] * 9 + [{"arguments": {}}] * 27
            return {"isActive": True, "steps": steps, "routes": [{}] * 35, "triggerStep": "/api/3/workflow_steps/s1"}
        if path.startswith(f"/api/3/{ic.MODULE}"):
            return {"hydra:totalItems": 3, "hydra:member": [{}]}
        raise AssertionError(f"an unexpected call: {method} {path}")


def unreadable(kind):
    box = Box(kind)
    try:
        ic.gather(box.api, expect=(36, 35), built_file=False)
    except ic.Unreadable as e:
        return e, box
    return None, box


READ_OF_CONFIGS = ("POST", f"/api/integration/connectors/{ic.NAME}/{ic.VER}/")
box = Box()
f = ic.gather(box.api, gates=["spoke-2"], expect=(36, 35), built_file=False)
rows, result, nxt, code = ic.assess(f)
check("gather on a box with the solution: the facts add up to installed", result == "installed" and code == 0 and f["records"] == 3)
check("gather: the connector is found on the second page of the box's list, by either name of the page link", f["connector"] == READY)
check("gather: a playbook whose name only starts the same is not counted", len(f["playbooks"]) == 1)
dump = json.dumps(f) + json.dumps(rows) + "\n".join(nxt)
check("gather: no address, login, tunnel key or customer value reaches the facts or the lines",
      not any(secret in dump for secret in ("8.8.4.4", "8.8.8.8", "Sup3r-Secret!", "tunnel-key-123456", "soar-admin", "65000")))
check("gather: nothing but reads (the one POST is how the box hands out a connector's configurations)",
      not [call for call in box.calls if call[0] != "GET" and call != READ_OF_CONFIGS])
health = [p for _m, p in box.calls if "healthcheck" in p]
check("gather: the health check is asked once, of the customer's configuration only, and never sent a second time",
      len(health) == 1 and CID in health[0] and box.kwargs[health[0]].get("retries") == 0)

box = Box("bad")
f = ic.gather(box.api, expect=(36, 35), built_file=False)
rows, result, nxt, code = ic.assess(f)
dump = json.dumps(f) + json.dumps(rows) + "\n".join(nxt)
check("customer values the box refuses: the owner's step, and the box's sentence is not repeated (it can quote a value)",
      f["customer_health"] == "refused" and "NEXT (owner)" in "\n".join(nxt)
      and not any(piece in dump for piece in ("34.201.5.256", "soar-host.example.net", "got ")))

box = Box("held")
f = ic.gather(box.api, expect=(36, 35), built_file=False)
check("a customer that holds an address: its health check is not asked, because it would reach out to that address",
      f["customer_health"] == "not asked" and not [p for _m, p in box.calls if "healthcheck" in p])

box = Box("empty")
f = ic.gather(box.api, expect=(36, 35), built_file=False)
rows, result, nxt, code = ic.assess(f)
check("gather on an empty box: no connector, no configuration, no module, no playbook; the role is unreadable, not missing",
      f["connector"] is None and f["configs"] == [] and not f["live"] and f["playbooks"] == [] and f["grant"] is None
      and f["records"] is None)
check("gather on an empty box: every call is a GET", all(m == "GET" for m, _p in box.calls))
check("an empty box, end to end: the connector is the next step", code == 2 and "connector_test.py install" in "\n".join(nxt))

# ---- a read that fails is not "not there"
e, box = unreadable("busy")
check("a box that publishes (503) with the whole solution on it: the check ends, and nothing is judged missing",
      e is not None and e.status == 503)
e, box = unreadable("refused")
check("a key the box refuses (401): the check ends before anything counts as missing", e is not None and e.status == 401)
e, box = unreadable("page")
check("an error page in place of the connector list: the check ends, the connector does not count as missing", e is not None)
e, box = unreadable("health503")
check("a busy box at the health check: the check ends, and the customer values are not called wrong", e is not None and e.status == 503)
e, box = unreadable("noconf")
check("an answer without the configurations the box counts: the check ends, they do not count as deleted", e is not None)
e, box = unreadable("oddroles")
check("a roles answer that is no list: the check ends, the grant does not count as unreadable", e is not None)

# ---- answers that look like failures and are not
box = Box("bad400")
f = ic.gather(box.api, expect=(36, 35), built_file=False)
dump = json.dumps(f)
check("customer values refused with an HTTP error: still the owner's step, and the box's sentence is not kept",
      f["customer_health"] == "refused" and "34.201.5.256" not in dump)

box = Box("nogrant")
f = ic.gather(box.api, expect=(36, 35), built_file=False)
rows, result, nxt, code = ic.assess(f)
check("a live module nobody was granted (403 on its records): read as that, and the owner makes the grant",
      f["live"] and f["grant"] is False and f["records_denied"] and code == 2 and "NEXT (owner)" in "\n".join(nxt)
      and "Settings > Roles" in "\n".join(nxt) and "build_provision_playbook" not in "\n".join(nxt))

check("the same box under two spellings is the same box; another host or another port is not",
      ic.same_box("https://SOAR.example.net", "https://soar.example.net/") and ic.same_box("https://soar.example.net:443/", "https://soar.example.net")
      and not ic.same_box("https://soar.example.net:8443", "https://soar.example.net")
      and not ic.same_box("https://other.example.net", "https://soar.example.net"))

# ---- main: what it refuses, with a stand-in for the credential helper
def run_main(registry, base, api, env_url=None):
    fake = types.ModuleType("fsr")
    fake.REGISTRY, fake.BOX, fake.BASE, fake.api, fake.picklist = registry, (next(iter(registry)) if registry else None), base, api, None
    sys.modules["fsr"] = fake
    argv, sys.argv = sys.argv, ["install_check.py"]
    old = os.environ.pop("FSR_URL", None)
    if env_url:
        os.environ["FSR_URL"] = env_url
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            ic.main()
        said = 0
    except SystemExit as e:
        said = e.code
    finally:
        sys.argv = argv
        os.environ.pop("FSR_URL", None)
        if old is not None:
            os.environ["FSR_URL"] = old
        for name in ("fsr", "build_lib"):
            sys.modules.pop(name, None)
    return said, out.getvalue()


LAB = {"lab-soar": {"hosts": ["soar.example.net"]}}
box = Box()
said, out = run_main({}, "", box.api)
check("a clone with no registered box: the check refuses before it reads anything",
      "no FortiSOAR is registered" in str(said) and out == "" and not box.calls)

box = Box()
said, out = run_main(LAB, "https://soar.example.net", box.api, env_url="https://other.example.net")
check("FSR_URL in the shell names another box than the credential file: refused, nothing read, neither address printed",
      "FSR_URL is set in this shell" in str(said) and not box.calls and "example.net" not in str(said) + out)

box = Box()
said, out = run_main(LAB, "https://soar.example.net", box.api, env_url="https://soar.example.net/")
check("main on a box with the solution: RESULT: installed, exit 0, and nothing of the box's address in the output",
      said == 0 and "RESULT: installed" in out and "example.net" not in out and "8.8." not in out)

box = Box("nogrant")
said, out = run_main(LAB, "https://soar.example.net", box.api)
check("main on a live module nobody was granted: a RESULT and the owner's step, not a failed check",
      said == 2 and "RESULT: not installed yet" in out and "NEXT (owner)" in out and "this key may not read them" in out)

box = Box("busy")
said, out = run_main(LAB, "https://soar.example.net", box.api)
check("main on a box that publishes: exit with a sentence, no RESULT, no NEXT, and the advice to wait",
      isinstance(said, str) and "could not read" in said and "Nothing was concluded" in said and "Wait" in said
      and "RESULT" not in said + out and "NEXT" not in said + out)

box = Box("refused")
said, out = run_main(LAB, "https://soar.example.net", box.api)
check("main with a refused key: the key is named as the reason, and no install command",
      isinstance(said, str) and "refuses the key" in said and "connector_test.py install" not in said + out)

print()
print("all install-check tests passed" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
