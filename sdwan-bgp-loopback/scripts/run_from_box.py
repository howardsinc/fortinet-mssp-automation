#!/usr/bin/env python3
"""Drive the run on a lab gate THROUGH THE BOX: the connector's device operations, one call each.

    python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py customer --lab <lab repo>
    python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py check    --lab <lab repo> --site <site.yaml>
    python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py undo     --lab <lab repo>
    python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py provision --lab <lab repo> --site <site.yaml>
    python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py restore  [--lab <lab repo>] --revision N
    python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py hash     [--lab <lab repo>]

customer    makes (or replaces) the configuration `sdwan-lab` of the connector: the lab as one customer.
            Its values come from the lab's Terraform inventory, its tunnel key and login from the
            lab's local secrets file. No value is printed and none is written into this repository.
check       design rung 3: validate the site, then ONE login from the box, reads only.
hash        the comparable hash of the running configuration and the revisions on the gate.
undo        design rung 4: snapshot, one harmless address object, restore, wait, compare the hashes.
            THE GATE REBOOTS.
provision   design rung 5: check, push (with its snapshot), then verify until the overlay is up or
            the time is over. With --break-at N the push must fail at command N; the snapshot is
            then restored and the hashes compared. THIS WRITES TO THE GATE.
verify      read the gate back once.
restore     load a revision (THE GATE REBOOTS), wait, and print the hash.

A write to a gate needs the owner's go and a window in the TARGET file of the box (framework rule 2):
undo, provision and restore ask scripts/go_gate.py first and stop on NO GO.
Every call that logs in is sent with no retry: a retry is a second login.
The gate's address is read from the lab inventory and sent as the `host` parameter; it is never printed.
`hash` and `restore` also run without --lab, on a machine that has no lab checkout: the address is then
the one the box holds in the connector configuration named after --device (the lab's `spoke-2`).
"""
import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import yaml

from fsr import api, execute
from go_gate import require_go

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FOLDER = HERE.parent / "connector" / "dhoward-sdwan-provision"
INFO = json.loads((FOLDER / "info.json").read_text(encoding="utf-8"))
NAME, VER = INFO["name"], INFO["version"]
CUSTOMER = "sdwan-lab"
SELFTEST_OBJECT = "FSR-UNDO-SELFTEST"


def lab_files(a):
    lab = Path(a.lab)
    inv = json.loads((lab / "terraform" / "inventory.local.json").read_text(encoding="utf-8"))
    return lab, inv


def gate_host(inv, device, via=None):
    circuits = inv["spokes"][device]["transports"]
    if via:
        circuits = [t for t in circuits if t["name"].lower() == via.lower()]
    return circuits[0]["public_ip"]


def configurations():
    d = api("POST", f"/api/integration/connectors/{NAME}/{VER}/", {}, quiet=True) or {}
    return d.get("configuration") or []


def host_of(a, device):
    """The gate's address: the lab inventory with --lab, else what the box itself holds for the gate."""
    if a.lab:
        _lab, inv = lab_files(a)
        return gate_host(inv, device, a.via)
    hits = [c for c in configurations() if c.get("name") == device]
    host = str(((hits[0].get("config") or {}) if hits else {}).get("host") or "").strip()
    if not host:
        sys.exit(f"no --lab, and the box holds no connector configuration named {device!r} with an address")
    return host


def customer_config():
    hits = [c for c in configurations() if c.get("name") == CUSTOMER]
    if not hits:
        sys.exit(f"no configuration named {CUSTOMER}: create it first (sdwan-bgp-loopback/README.md, Install step 2)")
    return hits[0]["config_id"]


def call(cid, op, params, timeout=300):
    """One operation, no retry. Returns the operation's own answer, or exits with what the box said."""
    t0 = time.time()
    env = execute(NAME, VER, cid, op, params, timeout=timeout, retries=0, quiet=True) or {}
    data = env.get("data") if isinstance(env, dict) else None
    took = round(time.time() - t0, 1)
    if not isinstance(data, dict):
        text = json.dumps(env, default=str)[:600] if isinstance(env, dict) else str(env)[:600]
        sys.exit(f"{op}: no answer of the operation after {took} s. The box said: {text}")
    data["_seconds"] = took
    return data


def show_checks(d):
    for c in d.get("checks") or []:
        print(f"      {'ok  ' if c['ok'] else 'FAIL'} {c['check']}: {c['detail']}")


def customer(a):
    lab, inv = lab_files(a)
    secrets = yaml.safe_load((lab / "fortios-configs" / "secrets.local.yaml").read_text(encoding="utf-8")) or {}
    sys.path.insert(0, str(lab / "fortios-configs"))
    import sdwan_schema as S
    tenant, _sites = S.from_inventory(S.load_schema(), inv)
    pings = {k: h["lan"]["ip"] for k, h in inv["hubs"].items()}
    from importlib import util
    spec = util.spec_from_file_location("connector_chain", REPO / "scripts" / "connector_chain.py")
    chain = util.module_from_spec(spec)
    spec.loader.exec_module(chain)
    c = chain.find(NAME)
    if not c or c.get("version") != VER:
        sys.exit(f"the box has {c.get('version') if c else 'no'} version of {NAME}; this folder is {VER}")
    for old in [x for x in configurations() if x.get("name") == CUSTOMER]:
        api("DELETE", f"/api/integration/configuration/{old['id']}/", quiet=True)
        print(f"configuration '{CUSTOMER}': the old one removed")
    made = api("POST", "/api/integration/configuration/",
               {"connector": c["id"], "connector_name": NAME, "connector_version": VER, "name": CUSTOMER,
                "config_id": str(uuid.uuid4()), "default": False,
                "config": {"tenant": json.dumps(tenant, indent=1), "psk": secrets["psk"], "username": "admin",
                           "password": secrets["admin_password"], "port": 22, "timeout": 20,
                           "verify_pings": json.dumps(pings)}}, quiet=True) or {}
    if "_status" in made:
        sys.exit(f"configuration '{CUSTOMER}': refused by the box ({made['_status']})")
    cid = customer_config()
    back = next(x for x in configurations() if x.get("name") == CUSTOMER)
    kept = back.get("config") or {}
    leaked = any(str(kept.get(k) or "") in (secrets["psk"], secrets["admin_password"]) for k in ("psk", "password"))
    print(f"configuration '{CUSTOMER}' created: customer values ({len(tenant['hubs'])} hubs, {len(tenant['transports'])} circuit names), "
          f"tunnel key, login, {len(pings)} ping targets, no address")
    print(f"  read back: fields {sorted(kept)}; a secret returned as plain text: {leaked}")
    h = api("GET", f"/api/integration/connectors/healthcheck/{NAME}/{VER}/?config={cid}", quiet=True, timeout=90) or {}
    print(f"  health check (the lab's own check of the customer values, no device): {h.get('status')}")


def site_values(a):
    site = yaml.safe_load(Path(a.site).read_text(encoding="utf-8"))
    return site


def check(a):
    _lab, inv = lab_files(a)
    site = site_values(a)
    cid = customer_config()
    d = call(cid, "check_device", {"site": site, "host": gate_host(inv, site["key"], a.via)})
    print(f"check_device: ok={d['ok']}  logins={d['login_attempts']}  {d['_seconds']} s  "
          f"device={(d.get('device') or {}).get('version')}  serial read={'yes' if (d.get('device') or {}).get('serial') else 'no'}")
    show_checks(d)
    if d.get("refused"):
        print(f"  refused: {d['refused']}")
    return d


def config_hash(a, label="hash"):
    cid = customer_config()
    d = call(cid, "config_hash", {"host": host_of(a, a.device)})
    print(f"{label}: sha256 {d['sha256'][:16]}  {d['lines']} lines  revisions {d['revisions']}  {d['_seconds']} s")
    return d


def wait_for_gate(cid, host, label="the gate"):
    """After a restore: the SSH port must stop answering and answer again. Handshakes only, no login."""
    t0, down, up = time.time(), None, None
    while time.time() - t0 < 600:
        env = execute(NAME, VER, cid, "ssh_reach", {"host": host}, timeout=60, retries=0, quiet=True) or {}
        reachable = isinstance(env.get("data"), dict) and env["data"].get("reachable") is True
        now = round(time.time() - t0)
        if not reachable and down is None:
            down = now
        if reachable and (down is not None or now > 150):
            up = now
            break
        time.sleep(8)
    print(f"  {label}: SSH closed after {down} s, answering again after {up} s (handshakes from the box, no login)")
    if up is None:
        sys.exit("  the gate did not answer again within 10 minutes: NOT logging in")
    time.sleep(45)                # the lab waits for the port to stay open before its one login
    return {"down_after_s": down, "up_after_s": up}


def undo(a):
    require_go("the undo selftest (snapshot, one address object, restore)", target=a.device)
    _lab, inv = lab_files(a)
    cid = customer_config()
    host = gate_host(inv, a.device, a.via)
    snap = call(cid, "snapshot", {"host": host, "comment": "fsr-undo-selftest-" + time.strftime("%Y%m%dT%H%MZ", time.gmtime())})
    print(f"1 snapshot: revision {snap['revision']}  sha256 {snap['sha256'][:16]}  {snap['lines']} lines  {snap['_seconds']} s")
    lines = "\n".join(["config firewall address", f'edit "{SELFTEST_OBJECT}"', "set subnet 192.0.2.1 255.255.255.255",
                       'set comment "harmless change made by the undo selftest from FortiSOAR"', "next", "end"])
    ch = call(cid, "run_commands", {"commands": lines, "host": host})
    print(f"2 harmless change: ok={ch['ok']}  sent {ch['sent']} of {ch['total']}")
    if not ch["ok"]:
        sys.exit("  the harmless change was refused: stopping before the restore")
    mid = call(cid, "config_hash", {"host": host})
    print(f"3 hash with the change: {mid['sha256'][:16]}  {mid['lines']} lines  (differs from the snapshot: {mid['sha256'] != snap['sha256']})")
    if mid["sha256"] == snap["sha256"]:
        sys.exit("  the change is not on the gate: nothing to undo, stopping before the restore")
    rs = call(cid, "restore", {"host": host, "revision": snap["revision"]})
    print(f"4 restore of revision {rs['revision']} sent: {rs['device_said']}  {rs['_seconds']} s")
    wait_for_gate(cid, host)
    after = call(cid, "config_hash", {"host": host})
    same = after["sha256"] == snap["sha256"]
    print(f"5 hash after the restore: {after['sha256'][:16]}  {after['lines']} lines  -> {'IDENTICAL to' if same else 'DIFFERENT from'} the snapshot")
    print("UNDO PROVEN FROM THE BOX" if same else "UNDO NOT PROVEN")
    sys.exit(0 if same else 1)


def verify_once(cid, site, host):
    d = call(cid, "verify", {"site": site, "host": host})
    s = d.get("settings") or {}
    print(f"  verify: proven={d.get('proven')}  settings {s.get('on_device')} of {s.get('checked')} ({s.get('hidden_defaults')} hidden defaults)  "
          f"tunnels {len((d.get('tunnels') or {}).get('up', []))} of {len((d.get('tunnels') or {}).get('expected', []))}  "
          f"BGP {(d.get('bgp') or {}).get('established')}  SLA {len((d.get('sla') or {}).get('inside', []))}  pings {d.get('pings')}  {d['_seconds']} s")
    return d


def verify(a):
    _lab, inv = lab_files(a)
    site = site_values(a)
    d = verify_once(customer_config(), site, gate_host(inv, site["key"], a.via))
    for line in (d.get("settings") or {}).get("not_on_device", [])[:15]:
        print("      not on the gate: " + line)


def provision(a):
    _lab, inv = lab_files(a)
    site = site_values(a)
    require_go("provisioning from the box", target=site["key"])
    cid = customer_config()
    host = gate_host(inv, site["key"], a.via)
    params = {"site": site, "host": host}
    if a.break_at:
        params["break_at"] = a.break_at
    p = call(cid, "push", params, timeout=600)
    print(f"1 push: ok={p['ok']}  pushed={p.get('pushed')}  logins={p['login_attempts']}  {p['_seconds']} s  "
          f"snapshot revision {p.get('snapshot_revision')}  render sha256 {str(p.get('config_sha256'))[:16]}")
    show_checks(p)
    if p.get("refused"):
        print(f"  refused: {p['refused']}\n  nothing was changed")
        sys.exit(1)
    push = p.get("push") or {}
    if p.get("session_error"):
        print(f"  the session was lost during the push: {p['session_error']}")
    else:
        print(f"  sent {push.get('sent')} of {push.get('of')} commands in {push.get('seconds')} s; first error at: {push.get('error_line')}")
    if not p["ok"]:
        if push.get("error_line"):
            print(f"  FortiOS refused: {push.get('error_command')}\n      {push.get('error_text')}")
        if a.no_rollback:
            print(f"  left as it is (--no-rollback). Undo: restore --revision {p.get('snapshot_revision')}")
            sys.exit(1)
        rs = call(cid, "restore", {"host": host, "revision": p["snapshot_revision"]})
        print(f"2 rollback: restore of revision {rs['revision']} sent: {rs['device_said']}")
        wait_for_gate(cid, host)
        after = call(cid, "config_hash", {"host": host})
        same = after["sha256"] == p["sha256_before"]
        print(f"3 hash after the rollback: {after['sha256'][:16]} -> {'IDENTICAL to' if same else 'DIFFERENT from'} the one before the push")
        print("ROLLED BACK" if same else "ROLLBACK NOT PROVEN")
        sys.exit(1)
    t0, d = time.time(), {}
    print("2 verify, repeated until the overlay is up or the time is over:")
    while True:
        d = verify_once(cid, site, host)
        if d.get("proven") or time.time() - t0 > a.settle:
            break
        time.sleep(20)
    for line in (d.get("settings") or {}).get("not_on_device", [])[:15]:
        print("      not on the gate: " + line)
    print(f"{'PROVEN' if d.get('proven') else 'NOT PROVEN'} after {round(time.time() - t0)} s of verifying. "
          f"Undo: restore --revision {p.get('snapshot_revision')}")
    sys.exit(0 if d.get("proven") else 1)


def restore(a):
    require_go(f"the restore of revision {a.revision}", target=a.device)
    cid = customer_config()
    host = host_of(a, a.device)
    rs = call(cid, "restore", {"host": host, "revision": a.revision})
    print(f"restore of revision {rs['revision']} sent: {rs['device_said']}")
    wait_for_gate(cid, host)
    config_hash(a, "hash after the restore")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("step", choices=("customer", "check", "hash", "undo", "provision", "verify", "restore"))
    ap.add_argument("--lab", help="a checkout of the lab repository with its local inventory and secrets files "
                                  "(needed by every step except hash and restore)")
    ap.add_argument("--site", help="a site file in the lab's format (check, provision, verify)")
    ap.add_argument("--device", default="spoke-2", help="the gate, for the steps that take no site file")
    ap.add_argument("--via", help="reach the gate through this circuit (default: its first)")
    ap.add_argument("--revision", type=int)
    ap.add_argument("--break-at", type=int, help="provision: TEST ONLY, break command N to prove the rollback")
    ap.add_argument("--no-rollback", action="store_true")
    ap.add_argument("--settle", type=int, default=300, help="provision: seconds to keep verifying")
    args = ap.parse_args()
    if args.step in ("check", "provision", "verify") and not args.site:
        sys.exit(f"{args.step} needs --site")
    if args.step == "restore" and args.revision is None:
        sys.exit("restore needs --revision")
    if args.step not in ("hash", "restore") and not args.lab:
        sys.exit(f"{args.step} needs --lab")
    {"customer": customer, "check": check, "hash": config_hash, "undo": undo, "provision": provision,
     "verify": verify, "restore": restore}[args.step](args)
