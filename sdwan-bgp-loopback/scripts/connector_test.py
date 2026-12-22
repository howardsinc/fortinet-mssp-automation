#!/usr/bin/env python3
"""Install the solution's connector on the box, check it, and send CLI lines through it.

    python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py install \
        --inventory <lab repo>/terraform/inventory.local.json --device spoke-2
    python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py status --device spoke-2
    python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py run --device spoke-2 --file lines.txt
    python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py lab
    python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py uninstall

install    packs the connector folder and installs it. Over an older version this is an upgrade: the
           box keeps the configurations and their logins. If no configuration is named after the
           device, it creates one with the address and NO login. Then it runs the health check and
           the two operations that need no login: runtime_check and ssh_reach.
status     runs device_status once: one login with the login in the configuration. It is sent with
           no retry, because a retry is a second login.
run        sends the CLI lines of --file through run_commands: one login, no retry, and it stops at
           the first line FortiOS refuses (--keep-going turns that off; --show prints the output).
           THIS WRITES whatever the lines say. A device write needs the owner's go.
lab        design rung 2: the lab code inside the installed connector. Renders the four lab devices
           and the two DHCP variants and compares each SHA-256 with the lab's golden file, replays
           the inputs the lab refuses, and checks that no answer holds the tunnel key. It makes one
           configuration (`golden-fixture`, a made-up key, no address, no login) and removes it.
           No device is contacted.
uninstall  removes the configurations and the connector.

The address of the gate comes from the lab inventory file and goes into the configuration. It is never
printed here and never written into this repository. No login passes through this script at all.
"""
import argparse
import importlib.util
import json
import sys
import time
import uuid
from pathlib import Path

from fsr import api, execute

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FOLDER = HERE.parent / "connector" / "dhoward-sdwan-provision"

_spec = importlib.util.spec_from_file_location("connector_chain", REPO / "scripts" / "connector_chain.py")
chain = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chain)          # pack() and find(), already proven on this box

INFO = json.loads((FOLDER / "info.json").read_text(encoding="utf-8"))
NAME, VER = INFO["name"], INFO["version"]


def configurations(version=VER):
    d = api("POST", f"/api/integration/connectors/{NAME}/{version}/", {}, quiet=True) or {}
    if "_status" in d:
        return []
    return d.get("configuration") or d.get("configurations") or []


def config_named(name):
    hits = [c for c in configurations() if c.get("name") == name]
    return hits[0] if hits else None


def gate_address(inventory, device, via):
    inv = json.loads(Path(inventory).read_text(encoding="utf-8"))
    if device in (inv.get("hubs") or {}):
        return inv["hubs"][device]["public_ip"]
    spoke = (inv.get("spokes") or {}).get(device)
    if not spoke:
        sys.exit(f"{device} is not in the inventory")
    circuits = spoke["transports"]
    if via:
        circuits = [t for t in circuits if t["name"].lower() == via.lower()]
        if not circuits:
            sys.exit(f"{device} has no circuit named {via}")
    return circuits[0]["public_ip"]


def show(label, envelope):
    """Print an execute or health answer without any address in it."""
    text = json.dumps(envelope, indent=2, default=str) if not isinstance(envelope, str) else envelope
    print(f"{label}:\n{text}\n")


def install(a):
    import requests
    blob = chain.pack(FOLDER)
    print(f"1 pack      {NAME}-{VER}.tgz, {len(blob)} bytes")
    r = requests.post(f"{chain.BASE}/api/3/solutionpacks/install", params={"$type": "connector", "$replace": "true"},
                      headers=chain.AUTH, files={"file": (f"{NAME}.tgz", blob, "application/gzip")}, verify=False, timeout=300)
    # The body is NOT printed: an install over an older version answers with the configurations it
    # carried over, and those hold the address of the gate.
    print(f"2 install   -> {r.status_code}")
    if r.status_code not in (200, 201):
        sys.exit(1)
    time.sleep(3)
    c = chain.find(NAME)
    if not c:
        sys.exit("3 find      NOT in the connector list after install")
    print(f"3 find      id={c['id']} version={c.get('version')} active={c.get('active')} status={c.get('status')} "
          f"install_result={c.get('install_result')}")

    cfg = config_named(a.device)
    if cfg:
        print(f"4 config    '{a.device}' already exists (config_id {cfg['config_id']}); left as it is")
    else:
        if not a.inventory:
            sys.exit(f"4 config    the connector is installed. It has no configuration named '{a.device}' yet: create it in "
                     "the GUI (sdwan-bgp-loopback/README.md, Install step 2), or give --inventory (a lab inventory file) "
                     "so the address can be read")
        body = {"connector": c["id"], "connector_name": NAME, "connector_version": VER, "name": a.device,
                "config_id": str(uuid.uuid4()), "default": True,
                "config": {"host": gate_address(a.inventory, a.device, a.via), "port": a.port, "timeout": 20}}
        made = api("POST", "/api/integration/configuration/", body, quiet=True) or {}
        if "_status" in made:
            sys.exit(f"4 config    refused: {made['_status']}")
        print(f"4 config    '{a.device}' created with an address and no login (config_id {made.get('config_id')})")
        cfg = config_named(a.device) or made
    cid = cfg["config_id"]

    h = api("GET", f"/api/integration/connectors/healthcheck/{NAME}/{VER}/?config={cid}", quiet=True, timeout=90)
    show("5 health check (an SSH handshake, no login)", h)
    show("6 runtime_check", execute(NAME, VER, cid, "runtime_check", {}, quiet=True))
    show("7 ssh_reach (no login)", execute(NAME, VER, cid, "ssh_reach", {}, timeout=90, quiet=True))


def status(a):
    cfg = config_named(a.device)
    if not cfg:
        sys.exit(f"no configuration named {a.device}: run install first")
    show("device_status (ONE login, no retry)",
         execute(NAME, VER, cfg["config_id"], "device_status", {}, timeout=90, retries=0, quiet=True))


def run(a):
    """Send the CLI lines of a file through run_commands: ONE login, no retry. THIS CAN WRITE."""
    cfg = config_named(a.device)
    if not cfg:
        sys.exit(f"no configuration named {a.device}: run install first")
    text = Path(a.file).read_text(encoding="utf-8")
    env = execute(NAME, VER, cfg["config_id"], "run_commands",
                  {"commands": text, "stop_on_error": not a.keep_going}, timeout=600, retries=0, quiet=True) or {}
    d = env.get("data")
    if not isinstance(d, dict):
        show("run_commands did not return a result", env)
        sys.exit(1)
    print(f"ok={d['ok']}  sent {d['sent']} of {d['total']}  errors={d['errors']}  stopped_at={d['stopped_at']}  "
          f"not_sent={d['not_sent']}  logins={d['login_attempts']}  {d['elapsed_ms']} ms  session_error={d['session_error']}")
    for row in d["results"]:
        out = row["output"]
        print(f"  {row['n']:>3} {'ERROR' if row['error'] else 'ok   '} {row['command']}   ({len(out.splitlines())} lines back)")
        if a.show or row["error"]:
            for ln in out.splitlines()[: (200 if a.show else 6)]:
                print(f"        {ln}")
    sys.exit(0 if d["ok"] else 1)


def lab(a):
    """Design rung 2 on the box: the lab code inside the installed connector. No device is contacted.
    It makes one configuration, `golden-fixture`: the lab's golden customer values and a tunnel key
    made up for this run (not a real one). No address, no login. Removed at the end unless --keep."""
    import hashlib
    import secrets as pysecrets
    fix = HERE.parent / "tests" / "lab-golden"
    tenant, sites, variants, golden, refused = (json.loads((fix / n).read_text(encoding="utf-8"))
                                                for n in ("tenant.json", "sites.json", "variants.json", "golden.json", "refused.json"))
    c = chain.find(NAME)
    if not c or c.get("version") != VER:
        sys.exit(f"the box has {c.get('version') if c else 'no'} version of {NAME}; this folder is {VER}: run install first")
    key = "probe-" + pysecrets.token_urlsafe(18)
    name = "golden-fixture"
    cfg = config_named(name)
    if cfg:
        sys.exit(f"a configuration named {name} already exists: remove it first (its tunnel key is not known here)")
    made = api("POST", "/api/integration/configuration/",
               {"connector": c["id"], "connector_name": NAME, "connector_version": VER, "name": name,
                "config_id": str(uuid.uuid4()), "default": False,
                "config": {"tenant": json.dumps(tenant, indent=1), "psk": key, "port": 22, "timeout": 20}}, quiet=True) or {}
    if "_status" in made:
        sys.exit(f"1 config    refused: {made['_status']}")
    cfg = config_named(name) or made
    cid = cfg["config_id"]
    print(f"1 config    '{name}' created: customer values and a made-up tunnel key, no address, no login")
    fails = []

    def check(label, cond):
        print(("  ok    " if cond else "  FAIL  ") + label)
        if not cond:
            fails.append(label)

    def call(op, params):
        env = execute(NAME, VER, cid, op, params, timeout=120, quiet=True) or {}
        d = env.get("data")
        return (d if isinstance(d, dict) else {}), env

    try:
        h = api("GET", f"/api/integration/connectors/healthcheck/{NAME}/{VER}/?config={cid}", quiet=True, timeout=90) or {}
        check(f"2 health check of a customer's configuration (no device): {h.get('status')}", str(h.get("status")).lower() == "available")
        d, _ = call("runtime_check", {})
        pin = d.get("lab") or {}
        check(f"3 the carried lab files match their pin on the box (lab commit {str(pin.get('lab_commit'))[:7]}, "
              f"schema {pin.get('schema_version')}, {pin.get('files')} files)", pin.get("intact") is True)

        def site_of(k, pool):
            return next(s for s in pool if s["key"] == k)

        def others(k, pool):
            return [s for s in pool if s["key"] != k]

        seen = []
        for t in golden["targets"]:
            d, env = call("render_site", {"site": site_of(t["device"], sites), "other_sites": others(t["device"], sites)})
            seen.append(json.dumps(env))
            check(f"4 render {t['device']}: the lab's golden SHA-256, stages {t['stages']}, {t['lines']} lines",
                  d.get("ok") is True and d.get("sha256") == t["sha256"] and d.get("lines") == t["lines"]
                  and hashlib.sha256(str(d.get("config", "")).encode("utf-8")).hexdigest() == t["sha256"])
        for v in golden["variants"]:
            pool = [variants[v["name"]] if s["key"] == v["device"] else s for s in sites]
            d, env = call("render_site", {"site": variants[v["name"]], "other_sites": others(v["device"], pool)})
            seen.append(json.dumps(env))
            check(f"4 render variant {v['name']}: the lab's golden SHA-256, stages {v['stages']}",
                  d.get("ok") is True and d.get("sha256") == v["sha256"] and (d.get("site") or {}).get("stages") == v["stages"])
        for t in golden["targets"]:
            if t["device"].startswith("spoke"):
                d, env = call("render_site", {"site": site_of(t["device"], sites)})
                seen.append(json.dumps(env))
                check(f"5 render {t['device']} alone, as one record is one site: the same SHA-256", d.get("sha256") == t["sha256"])
        d, env = call("validate_site", {"site": variants["spoke-2.dhcp-both-wans"]})
        seen.append(json.dumps(env))
        s = d.get("site") or {}
        check("6 validate the DHCP site: loopback, both circuits DHCP, stages ABDEFGI, no configuration returned",
              d.get("ok") is True and s.get("loopback") == "172.20.0.2" and [x["mode"] for x in s.get("circuits", [])] == ["dhcp", "dhcp"]
              and s.get("stages") == "ABDEFGI" and "config" not in d)
        wrong = []
        for case in refused:
            params = {"site": site_of(case["device"], case["sites"]), "other_sites": others(case["device"], case["sites"]),
                      "tenant": case["tenant"]}
            if case["stages"]:
                params["stages"] = case["stages"]
            d, env = call("validate_site", params)
            seen.append(json.dumps(env))
            if d.get("ok") is not False or d.get("refused") != case["sentence"]:
                wrong.append(f"{case['name']}: {d.get('refused')!r}")
        check(f"7 the {len(refused)} inputs the lab refuses are refused with the lab's sentence", not wrong)
        for w in wrong[:6]:
            print("          " + w)
        check("8 the tunnel key is in no answer of the box", not any(key in text for text in seen))
    finally:
        if a.keep:
            print(f"9 config    '{name}' kept (--keep)")
        else:
            r = api("DELETE", f"/api/integration/configuration/{cfg['id']}/", quiet=True)
            print(f"9 config    '{name}' removed: {r if r else 'ok'}")
    print()
    print("rung 2 on the box: all checks passed" if not fails else f"{len(fails)} FAILED")
    sys.exit(1 if fails else 0)


def uninstall(a):
    c = chain.find(NAME)
    if not c:
        print("not installed")
        return
    # the version that is installed, which is not always the version in this folder
    for cfg in configurations(c.get("version") or VER):
        r = api("DELETE", f"/api/integration/configuration/{cfg['id']}/", quiet=True)
        print(f"configuration '{cfg.get('name')}' removed: {r if r else 'ok'}")
    r = api("DELETE", f"/api/integration/connectors/{c['id']}/", quiet=True, timeout=180)
    print(f"connector removed: {r if r else 'ok'}")
    time.sleep(3)
    print("still listed:", bool(chain.find(NAME)))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("install", "status", "run", "lab", "uninstall"))
    ap.add_argument("--inventory")
    ap.add_argument("--device", default="spoke-2")
    ap.add_argument("--via")
    ap.add_argument("--port", type=int, default=22)
    ap.add_argument("--file", help="run: a text file with one CLI line per line")
    ap.add_argument("--keep-going", action="store_true", help="run: do not stop at the first refused line")
    ap.add_argument("--show", action="store_true", help="run: print what each line returned")
    ap.add_argument("--keep", action="store_true", help="lab: keep the golden-fixture configuration")
    args = ap.parse_args()
    if args.step == "run" and not args.file:
        sys.exit("run needs --file")
    {"install": install, "status": status, "run": run, "lab": lab, "uninstall": uninstall}[args.step](args)
