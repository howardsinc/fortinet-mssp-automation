#!/usr/bin/env python3
"""Provision a lab spoke from day-0 state and prove the result.

    python provision.py --device spoke-2 --check-only      # validate and render: nothing is changed
    python provision.py --device spoke-2                   # the whole run
    python provision.py --device spoke-2 --tenant <file> --sites <folder or .csv>   # values from files

Without --tenant and --sites the values come from the Terraform inventory, which knows no VLANs.
The inventory is always read for the address the device is reached on.

The order is validate -> snapshot -> render -> push -> verify -> record, and the undo exists before
the first change:

  1. validate   the inputs (the schema's own checks) and the device, read-only: version, licence,
                the interface addresses and default routes the site values state, and that no
                overlay is configured yet (day-0 state). Anything else is refused.
                A circuit is DHCP or static. With the `interfaces` module (stage I) the run writes
                the addressing of every port itself, except the port it is logged in through:
                that one is only checked, never re-addressed. With that module the run must be
                logged in through the site's first circuit, whose port the template writes last
                (a login through another circuit is refused).
  2. snapshot   the running configuration is saved as a revision on the device (undo.py).
  3. render     from tenant and site values with render_site(), the call a FortiSOAR connector makes.
                When a golden file exists for the device and its stages, the render must equal it
                apart from the lines that hold the tunnel key and public addresses.
  4. push       line by line over the same SSH session; the first FortiOS error stops it.
                After an error the snapshot is restored (the device reboots) and the run ends as
                "rolled back".
  5. verify     by reading the device back, never by trusting the push:
                every rendered setting is on the device (device_baseline), every tunnel is up,
                BGP is established with every hub, every overlay is alive and inside the SLA, and
                a ping to each hub's LAN address answers from the spoke's LAN address and from
                the address of every VLAN (which proves each subnet is routed both ways).
  6. record     one JSON file per run in --logs, and a transcript with secrets masked.

One SSH login per run (two when a rollback reboots the device). A failed login is never retried.
Nothing secret is printed, and neither is a public address or a serial number.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

import device_baseline as B
import render
import sdwan_schema as S
import undo
from fgt_ssh import ERROR_RE, FgtSession, device_host, mask

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "golden"


def utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hide_values(text: str) -> str:
    """A line with its tunnel key and public addresses blanked: what may differ from a golden file."""
    text = re.sub(r"(set psksecret\s+).*$", r"\1***", text)
    return B.PUBLIC_IP.sub("<public>", text)


def against_golden(rendered: str, device: str, stages: str) -> dict:
    """Compare a render made from real values with the committed golden file of the same device.
    A device's own golden file is binding: the run refuses a render that differs from it. When the
    stages have no golden file of their own, a variant (golden/variants/) that the render equals is
    named in the record; when none fits, no golden file applies."""
    def compare(path: Path) -> dict:
        want, got = path.read_text(encoding="utf-8").splitlines(), rendered.splitlines()
        differ = [i for i, (a, b) in enumerate(zip(want, got), 1) if a != b]
        explained = [i for i in differ if hide_values(want[i - 1]) == hide_values(got[i - 1])]
        return {"file": path.name, "lines": len(got), "same_length": len(want) == len(got),
                "differing_lines": len(differ), "explained_by_key_and_addresses": len(explained),
                "equal": len(want) == len(got) and len(differ) == len(explained)}

    path = GOLDEN / f"{device}.{stages}.conf"
    if path.exists():
        return compare(path)
    for variant in sorted((GOLDEN / "variants").glob(f"{device}.*.{stages}.conf")):
        result = compare(variant)
        if result["equal"]:
            return {**result, "file": f"variants/{variant.name}"}
    return {"file": None}


def validate_device(s: FgtSession, site: dict, fortios: str, stages: str = "",
                    via: str | None = None) -> list[tuple[str, bool, str]]:
    """Read-only checks that the device is the one the site values describe, in day-0 state.
    `site` is a load_site() result. Without stage I every port must already be addressed as the
    site values say: a static circuit by its address and default route, a DHCP circuit by its mode,
    a lease and a default route. With stage I the run writes the addressing itself, so only the
    circuit the run is logged in through (`via`, default: the first) is checked. That port is never
    re-addressed: if it is not what the site values say, the run is refused."""
    checks = []
    writes = "I" in stages
    riding = next((t["name"] for t in site["transports"] if via and t["name"].lower() == via.lower()),
                  via or site["transports"][0]["name"])   # the catalog spelling of --via
    status = s.run("get system status", timeout=30)
    version = next((line.split(":", 1)[1].strip() for line in status.splitlines() if line.startswith("Version:")), "?")
    checks.append(("FortiOS version", f"v{fortios}," in version, version.split(",")[0]))
    lic = next((line.split(":", 1)[1].strip() for line in status.splitlines() if line.startswith("License Status:")), "?")
    checks.append(("licence", lic == "Valid", lic))

    ifaces, modes = {}, {}
    for line in s.run("get system interface", timeout=60).splitlines():
        m = re.search(r"name:\s+(\S+).*?\bip:\s+(\S+)\s+(\S+)", line)
        if m:
            ifaces[m.group(1)] = (m.group(2), m.group(3))
            mode = re.search(r"\bmode:\s+(\S+)", line)
            modes[m.group(1)] = mode.group(1) if mode else "?"
    checked = [t for t in site["transports"] if not writes or t["name"] == riding]
    if writes and not checked:
        checks.append((f"the circuit the run is logged in through ({riding})", False, "not a circuit of this site"))
    if writes:
        # Stage I writes the first circuit's port last, so that the session through it is never
        # behind a better default route of another port. That only holds for the first circuit.
        first = site["transports"][0]["name"]
        checks.append(("the run is logged in through the site's first circuit", riding == first,
                       f"{first}: its port is written last" if riding == first
                       else f"logged in through {riding}; with the interfaces module only {first} is safe"))
    wanted = [(t["port"], t.get("ip"), t.get("mask"), f"{t['name']} address") for t in checked if t["mode"] == "static"]
    if not writes:
        wanted.append((site["lan_port"], site["lan_ip"], site["lan_mask"], "LAN address"))
    for port, ip, msk, label in wanted:
        if ip is None:
            continue
        have = ifaces.get(port)
        checks.append((f"{label} on {port}", have == (ip, msk), "as stated" if have == (ip, msk) else f"device has {have}"))
    for t in checked:
        if t["mode"] == "dhcp":
            have, mode = ifaces.get(t["port"]), modes.get(t["port"], "?")
            ok = mode == "dhcp" and have is not None and have[0] != "0.0.0.0"
            checks.append((f"{t['name']} on {t['port']} is DHCP and has a lease", ok,
                           "as stated" if ok else f"device has mode {mode}, address {have[0] if have else 'none'}"))

    routes = s.run("get router info routing-table static", timeout=30)
    routes_all = s.run("get router info routing-table all", timeout=30) if any(t["mode"] == "dhcp" for t in checked) else ""
    for t in checked:
        if t["mode"] == "dhcp":
            # the lease's default route: its gateway is not in the site values, so any next hop on that port counts
            ok = re.search(rf"via \d+\.\d+\.\d+\.\d+, {re.escape(t['port'])}\b", routes_all) is not None
            checks.append((f"default route of {t['name']} from its lease", ok, "present" if ok else "missing"))
            continue
        ok = re.search(rf"via {re.escape(t['gateway'])}, {re.escape(t['port'])}\b", routes) is not None
        checks.append((f"default route of {t['name']} via its gateway", ok, "present" if ok else "missing"))
    if writes:
        others = [t["name"] for t in site["transports"] if t["name"] != riding]
        checks.append(("ports the run addresses itself (stage I)", True,
                       ", ".join(others + ["LAN"]) + f"; {riding} is only checked, never re-addressed"))

    tunnels = len(re.findall(r"^\s*edit ", s.run("show vpn ipsec phase1-interface", timeout=30), re.M))
    bgp = "set as " in s.run("show router bgp", timeout=30)
    checks.append(("day-0 state: no tunnel and no BGP configured", tunnels == 0 and not bgp,
                   "clean" if tunnels == 0 and not bgp else f"{tunnels} tunnel(s), BGP {'configured' if bgp else 'not configured'}"))
    return checks


def push_lines(s: FgtSession, cmds: list[str], log, hide: list[str]) -> dict:
    """Send line by line; stop at the first FortiOS error and unwind to the top prompt."""
    t0 = time.time()
    for i, cmd in enumerate(cmds, 1):
        out = s.run(cmd)
        log.write(f"> {mask(cmd, hide)}\n")
        if out.strip():
            log.write(mask(out, hide) + "\n")
        if ERROR_RE.search(out):
            for _ in range(4):
                s.run("end")
            return {"sent": i, "of": len(cmds), "error_line": i, "error_command": mask(cmd, hide),
                    "error_text": mask(out, hide).strip()[:300], "seconds": round(time.time() - t0)}
    return {"sent": len(cmds), "of": len(cmds), "error_line": None, "seconds": round(time.time() - t0)}


def read_state(s: FgtSession, tunnels: list[str], hubs: dict, sources: dict) -> dict:
    """What the overlay looks like right now. Every value is read from the device."""
    out = s.run("get vpn ipsec tunnel summary", timeout=30)
    up = {m.group(1): (int(m.group(2)), int(m.group(3)))
          for m in re.finditer(r"'([^']+)'.*?selectors\(total,up\):\s*(\d+)/(\d+)", out)}
    tunnels_up = sorted(n for n in tunnels if n in up and up[n][0] >= 1 and up[n][0] == up[n][1])

    out = s.run("get router info bgp summary", timeout=30)
    established = sorted(k for k, h in hubs.items()
                         if re.search(rf"^{re.escape(h['bgp_lo'])}\s.*\s\d+\s*$", out, re.M))

    out = s.run("diagnose sys sdwan health-check", timeout=30)
    block = out.split("Health Check(HUB_HC):", 1)[1].split("Health Check(", 1)[0] if "Health Check(HUB_HC):" in out else ""
    members = re.findall(r"Seq\(\d+ (\S+)\): state\((\w+)\).*?sla_map=(0x[0-9a-f]+)", block)
    in_sla = sorted(n for n, state, sla in members if state == "alive" and int(sla, 16) != 0)

    pings = {}
    s.run("execute ping-options repeat-count 3")
    for name, address in sources.items():       # the LAN, then every VLAN
        s.run(f"execute ping-options source {address}")
        pings[name] = {}
        for k, h in hubs.items():
            out = s.run(f"execute ping {h['lan']['ip']}", timeout=40)
            m = re.search(r"(\d+) packets transmitted, (\d+) packets received", out)
            pings[name][k] = int(m.group(2)) if m else 0
    s.run("execute ping-options reset")
    return {"tunnels_up": tunnels_up, "bgp_established": established, "overlays_in_sla": in_sla, "ping_received_of_3": pings}


def state_ok(state: dict, tunnels: list[str], hubs: dict) -> bool:
    return (state["tunnels_up"] == sorted(tunnels) and state["bgp_established"] == sorted(hubs)
            and state["overlays_in_sla"] == sorted(tunnels)
            and all(v == 3 for per_hub in state["ping_received_of_3"].values() for v in per_hub.values()))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--device", required=True, help="a spoke of the inventory")
    ap.add_argument("--via", help="reach it through this transport (WAN1 | WAN2 | 5G)")
    ap.add_argument("--inventory", type=Path, default=render.INVENTORY)
    ap.add_argument("--tenant", type=Path, help="tenant values file; with --sites it replaces the inventory as the source of values")
    ap.add_argument("--sites", type=Path, help="site values: a folder of *.yaml, one YAML file, or one CSV file")
    ap.add_argument("--secrets", type=Path, default=render.SECRETS)
    ap.add_argument("--logs", type=Path, default=HERE / "logs", help="folder for the record and the transcript (keep it out of git)")
    ap.add_argument("--check-only", action="store_true", help="validate and render; change nothing")
    ap.add_argument("--no-rollback", action="store_true", help="after a push error leave the device as it is")
    ap.add_argument("--settle", type=int, default=240, help="seconds to wait for the overlay to come up")
    ap.add_argument("--break-at", type=int, metavar="N",
                    help="TEST ONLY: replace command N with one FortiOS refuses, to prove the rollback")
    args = ap.parse_args()

    record = {"device": args.device, "started": utc(), "status": "Validating"}
    inv = json.loads(args.inventory.read_text(encoding="utf-8"))
    secrets = yaml.safe_load(args.secrets.read_text(encoding="utf-8")) or {}
    if args.device not in inv.get("spokes", {}):
        sys.exit(f"refused: {args.device} is not a spoke of the inventory")
    hide = [secrets.get(k, "") for k in ("psk", "admin_password", "readonly_password", "ztna_password")]

    # ---- 1. validate the inputs, then render (no device needed for either) --------------------------
    schema = S.load_schema()
    try:
        if args.tenant or args.sites:
            if not (args.tenant and args.sites):
                raise S.InputError("--tenant and --sites go together")
            tenant_data = yaml.safe_load(args.tenant.read_text(encoding="utf-8"))
            sites_data = render.load_sites(args.sites, tenant_data)
        else:
            tenant_data, sites_data = S.from_inventory(schema, inv)
        _, _, stages = render.context_for(tenant_data, sites_data, secrets, args.device, schema=schema)
        rendered = render.render_site(tenant_data, sites_data, secrets, args.device)
    except S.InputError as e:
        sys.exit(f"refused: {e}")
    # the validated site: every circuit carries its mode (dhcp or static), stated or derived
    site = S.load_site(schema, S.load_tenant(schema, tenant_data), next(d for d in sites_data if d["key"] == args.device))
    by_key = {d["key"]: d for d in sites_data}
    hubs = {h["key"]: {"bgp_lo": h["bgp_lo"], "lan": {"ip": by_key[h["key"]]["lan_ip"]}}
            for h in tenant_data["hubs"] if h["key"] in by_key}
    sources = {"LAN": site["lan_ip"], **{f"VLAN_{v['id']}": v["ip"] for v in site.get("vlans", [])}}
    cmds = [line.rstrip("\r\n") for line in rendered.splitlines() if line.strip() and not line.strip().startswith("#")]
    golden = against_golden(rendered, args.device, stages)
    record.update(schema_version=schema["meta"]["version"], stages=stages,
                  render={"lines": len(rendered.splitlines()), "commands": len(cmds),
                          "sha256": hashlib.sha256(rendered.encode()).hexdigest()}, golden=golden)
    print(f"inputs accepted by schema {schema['meta']['version']}; stages {stages}; {len(cmds)} commands rendered")
    if golden["file"]:
        print(f"golden file {golden['file']}: {'EQUAL' if golden['equal'] else 'DIFFERENT'} "
              f"({golden['differing_lines']} lines differ, {golden['explained_by_key_and_addresses']} of them only in the "
              f"tunnel key or a public address)")
        if not golden["equal"]:
            sys.exit("refused: the render is not the golden configuration")
    tunnels = sorted(set(re.findall(r'^\s*edit "(H\d+_[A-Za-z0-9]+)"', rendered, re.M)))
    if args.break_at:
        if not 1 <= args.break_at <= len(cmds):
            sys.exit(f"--break-at: the render has {len(cmds)} commands")
        cmds[args.break_at - 1] = "set not-a-fortios-setting 1"
        record["test_break_at"] = args.break_at
        print(f"TEST: command {args.break_at} replaced by one FortiOS refuses; the run must end rolled back")

    # ---- the device ---------------------------------------------------------------------------------
    host = device_host(inv, args.device, args.via)
    s = FgtSession(host, "admin", secrets["admin_password"])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.logs.mkdir(parents=True, exist_ok=True)
    record_file = args.logs / f"provision-{args.device}-{stamp}.json"
    rolled_back = False
    try:
        checks = validate_device(s, site, schema["meta"]["fortios"], stages, args.via)
        record["validate"] = [{"check": c, "ok": ok, "detail": d} for c, ok, d in checks]
        for c, ok, d in checks:
            print(f"  {'ok  ' if ok else 'FAIL'} {c}: {d}")
        if not all(ok for _, ok, _ in checks):
            record["status"] = "Refused"
            print("refused: the device is not what the site values describe, or not in day-0 state. Nothing was changed.")
            return 1
        if args.check_only:
            record["status"] = "Checked"
            print("check only: nothing was changed")
            return 0

        # ---- 2. snapshot ----------------------------------------------------------------------------
        before = undo.comparable(s.run("show", timeout=300))
        revision = undo.snapshot(s, f"before-provision-{stamp}")
        record.update(status="Snapshot Taken", snapshot_revision=revision)
        print(f"snapshot taken: revision {revision}")

        # ---- 4. push --------------------------------------------------------------------------------
        record["status"] = "Pushing"
        with (args.logs / f"provision-{args.device}-{stamp}.log").open("w", encoding="utf-8") as log:
            log.write(f"# provision {args.device} stages {stages} {stamp}\n")
            pushed = push_lines(s, cmds, log, hide)
        record["push"] = pushed
        if pushed["error_line"]:
            print(f"PUSH ERROR at command {pushed['error_line']} of {pushed['of']}: {pushed['error_command']}\n    {pushed['error_text']}")
            if args.no_rollback:
                record["status"] = "Failed"
                print(f"left as it is (--no-rollback). To undo: python undo.py --device {args.device} restore --revision {revision}")
                return 1
            print(f"rolling back: restoring revision {revision} (the device reboots)")
            undo.restore(s, revision)
            s.close()
            watch = undo.wait_for_reboot(host)
            record["rollback"] = watch
            if watch["up_after_s"] is None:
                record["status"] = "Failed"
                print("the device did not come back within the waiting time: NOT logging in")
                return 2
            s = FgtSession(host, "admin", secrets["admin_password"])   # one login, never retried
            rolled_back = undo.comparable(s.run("show", timeout=300)) == before
            record["status"] = "Rolled Back" if rolled_back else "Failed"
            print("ROLLED BACK: the configuration is the one before the push" if rolled_back
                  else "ROLLBACK NOT PROVEN: the configuration differs from the one before the push")
            return 1
        print(f"pushed {pushed['sent']} commands in {pushed['seconds']} s, no FortiOS error")

        # ---- 5. verify ------------------------------------------------------------------------------
        record["status"] = "Verifying"
        got = B.check_device(s, rendered)
        record["verify_config"] = {"checked": got["checked"], "on_device": got["checked"] - len(got["missing"]),
                                   "of_which_hidden_defaults": got["confirmed"],
                                   "not_on_device": [B.PUBLIC_IP.sub("<public>", f"[{w}] {line}") for w, line, _ in got["missing"]]}
        print(f"configuration read back: {got['checked'] - len(got['missing'])} of {got['checked']} rendered settings are on the device"
              f" ({got['confirmed']} are defaults that `show` hides)")
        for w, line, other in got["missing"]:
            print("  " + ("DIFFERENT  " if other else "MISSING    ") + B.PUBLIC_IP.sub("<public>", f"[{w}]  {line}"))

        t0, state = time.time(), {}
        while True:
            state = read_state(s, tunnels, hubs, sources)
            if state_ok(state, tunnels, hubs) or time.time() - t0 > args.settle:
                break
            time.sleep(10)
        state["settled_after_s"] = round(time.time() - t0)
        record["verify_state"] = state
        print(f"overlay read back after {state['settled_after_s']} s:")
        print(f"  tunnels up: {len(state['tunnels_up'])} of {len(tunnels)} {state['tunnels_up']}")
        print(f"  BGP established with: {state['bgp_established']} (expected {sorted(hubs)})")
        print(f"  overlays alive and inside the SLA: {len(state['overlays_in_sla'])} of {len(tunnels)}")
        for name, per_hub in state["ping_received_of_3"].items():
            print(f"  ping from the {name} address to each hub's LAN address, answers of 3: {per_hub}")
        proven = not got["missing"] and state_ok(state, tunnels, hubs)
        record["status"] = "Proven" if proven else "Failed"
        print("PROVEN" if proven else f"NOT PROVEN. To undo: python undo.py --device {args.device} restore --revision {revision}")
        return 0 if proven else 1
    finally:
        try:
            s.close()
        except Exception:
            pass
        record["finished"] = utc()
        record_file.write_text(json.dumps(record, indent=1), encoding="utf-8", newline="\n")
        print(f"record: {record_file.name} (status {record['status']})")


if __name__ == "__main__":
    sys.exit(main())
