#!/usr/bin/env python3
"""Deploy a new SD-WAN site through FortiSOAR from a site file. The agent's way in; the form is the person's.

    python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py template
    python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py check  --site <file> [--gate <name>]
    python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py deploy --site <file> --gate <name>
    python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py access --key <site key>
    python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py status --key <site key>
    python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py list
    python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py remove --key <site key>

template  prints a site file to fill in.
check     creates the site's record with action `Render only` and waits for the playbook. NO DEVICE IS
          TOUCHED, but the record is a write on the box, and an earlier record of the same site key
          that left nothing on a gate (Rendered, Refused, Rolled Back) is replaced; what it said is
          printed first. Ends `Rendered` (the values are good; the derived values are printed) or
          `Refused` (the sentence says which value to change).
deploy    asks the owner's window for the gate (scripts/go_gate.py), runs `check`, then creates the
          record with action `Provision` and waits. THE PLAYBOOK WRITES TO THE GATE: it checks the
          device, takes a snapshot, pushes, reads back, and restores the snapshot by itself when the
          push fails. Ends `Proven`, `Refused` (nothing was touched), `Rolled Back` or `Failed`.
access    the hand-over: where the operator logs in to look at a deployed site. The record in
          FortiSOAR, and the FortiGate itself: its address, its admin GUI port (read from the gate
          with one read-only login through the box), the SSH port and the name of the login. THIS
          IS THE ONE STEP THAT PRINTS THE GATE'S ADDRESS: it is for the operator's eyes, not for a
          change log, a commit or a file. No password is ever printed.
status    prints what the playbook wrote on a site's record.
list      every site record with its status.
remove    deletes a site's record. The gate is not touched.

The record this creates is the one a person sees in the GUI under `DHOWARD SD-WAN Sites`: an agent
deploys, a person watches the same record.

--gate is the FortiGate by the name the owner's window uses (the lab's test gate is `spoke-2`). The
site key may be any name. The gate's management address comes from the first of these that has it:
--lab (the lab's local inventory, read for --gate), `mgmt_address` in the site file, or the box
itself: the configuration of the connector that is named after --gate (the lab's `spoke-2` has one),
so a machine with no lab checkout needs no address at all. Public addresses and serial numbers are
never printed, except by `access`, which exists to hand the address to the operator.

Exit code: 0 the status that was asked for (Rendered for check, Proven for deploy); 2 Refused;
3 Rolled Back; 4 Failed; 5 no final status in time; 1 the tool stopped before it created anything
(a missing file, address or option, a NO GO from the window, a record that is in the way).
"""
import argparse
import ipaddress
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE = "dhoward_sdwan_sites"
CUSTOMER = "sdwan-lab"                 # version one has one customer: the playbook names this configuration
FORM_CIRCUITS = (("WAN1", "wan1"), ("WAN2", "wan2"), ("5G", "fiveG"))
RUNNING = ("Submitted", "Validating", "Snapshot Taken", "Pushing", "Verifying")
DONE = ("Refused", "Rendered", "Proven", "Rolled Back", "Failed")
EXIT_FIELDS = ("status", "verdict", "derivedValues", "deviceInfo", "snapshotRevision", "pushSummary",
               "evidence", "configSha256", "runLog")
EXIT_CODES = {"Refused": 2, "Rolled Back": 3, "Failed": 4}
NOT_ON_THE_FORM = ("role", "schema_version", "modules", "site_server_ip", "mgmt_address", "serial", "customer")

TEMPLATE = """\
# One SD-WAN site. Fill in, save OUTSIDE any repository (for example ~/.fortisoar/sites/<key>.yaml):
# the management address is a public address and must not be committed.
key: site-12                 # short name: lower-case letters, digits, hyphens. Unique.
hostname: sdwan-site-12      # the FortiGate's host name
site_id: 12                  # any free whole number; it decides the site's loopback address
mgmt_address: 203.0.113.10   # where FortiSOAR reaches the gate by SSH: the WAN1 port's public address.
                             # Leave out when the box already knows the gate named by --gate
                             # (the lab's spoke-2), or when --lab names a lab gate.
# serial: FGVMxxxxxxxxxxxx   # optional and recommended: the run refuses a device with another serial

lan_port: port3
lan_ip: 10.210.30.10         # the FortiGate's address on the LAN: always static, any private subnet
lan_mask: 255.255.255.0

transports:                  # WAN1 is required and is the port FortiSOAR logs in through
  - name: WAN1
    port: port1              # DHCP is the default: a port and nothing more
  - name: WAN2
    port: port2
  # a static circuit instead:
  # - name: WAN2
  #   port: port2
  #   mode: static
  #   ip: 198.51.100.10
  #   mask: 255.255.255.0
  #   gateway: 198.51.100.1
  # a third circuit, when the site has one:
  # - name: 5G
  #   port: port4

vlans:                       # optional: VLANs on the LAN port, the FortiGate's address in each
  - {id: 11, ip: 192.168.11.1, mask: 255.255.255.0}
  - {id: 20, ip: 172.16.20.1, mask: 255.255.255.0}
"""


class SiteFileError(Exception):
    """A site file this tool cannot turn into a record. The text says what to change."""


# ---------------------------------------------------------------- pure: no box, no file

def record_fields(site):
    """The entry fields of the form for one site in the lab's site format. Pure, so it is tested
    offline against the connector's own reading of a record (`site_from_record`). Every entry field
    is stated, an absent circuit as an empty port: the form's defaults (WAN2 on port2) must not add
    a circuit the site file does not have. Addressing is the text `DHCP` or `Static`."""
    if not isinstance(site, dict):
        raise SiteFileError("the site file must be one mapping of keys and values")
    for key in ("key", "hostname", "site_id", "lan_port", "lan_ip", "lan_mask", "transports"):
        if site.get(key) in (None, "", []):
            raise SiteFileError(f"`{key}` is missing")
    if str(site.get("role") or "spoke") != "spoke":
        raise SiteFileError(f"this solution deploys a spoke; the file says role {site['role']!r}")
    if str(site.get("customer") or CUSTOMER) != CUSTOMER:
        raise SiteFileError(f"version one has one customer, `{CUSTOMER}`; the file says {site['customer']!r}")
    rec = {"name": str(site["key"]), "hostname": str(site["hostname"]), "siteId": site["site_id"],
           "customer": CUSTOMER, "lanPort": str(site["lan_port"]), "lanIp": str(site["lan_ip"]),
           "lanMask": str(site["lan_mask"]), "serialNumber": str(site.get("serial") or "")}
    circuits = site["transports"]
    if not isinstance(circuits, list) or not all(isinstance(t, dict) for t in circuits):
        raise SiteFileError("`transports` must be a list of circuits")
    names = [str(t.get("name")) for t in circuits]
    known = [n for n, _ in FORM_CIRCUITS]
    for n in names:
        if n not in known:
            raise SiteFileError(f"circuit {n!r}: the form holds {', '.join(known)}")
    if len(set(names)) != len(names):
        raise SiteFileError("a circuit name appears twice")
    if names[0] != "WAN1":
        raise SiteFileError("the first circuit must be WAN1: FortiSOAR logs in through its port")
    if names != [n for n in known if n in names]:
        raise SiteFileError(f"list the circuits in the form's order: {', '.join(known)}")
    by_name = {str(t["name"]): t for t in circuits}
    for name, prefix in FORM_CIRCUITS:
        t = by_name.get(name)
        if t is None:
            rec.update({prefix + "Port": "", prefix + "Mode": "DHCP", prefix + "Ip": "", prefix + "Mask": "",
                        prefix + "Gateway": ""})
            continue
        if not t.get("port"):
            raise SiteFileError(f"{name}: `port` is missing")
        stated = any(k in t for k in ("ip", "mask", "gateway"))
        mode = str(t.get("mode") or ("static" if stated else "dhcp")).lower()      # the lab schema's rule
        if mode not in ("dhcp", "static"):
            raise SiteFileError(f"{name}: mode must be dhcp or static (got {t.get('mode')!r})")
        if mode == "dhcp" and stated:
            raise SiteFileError(f"{name}: a DHCP circuit states no ip, mask or gateway")
        rec.update({prefix + "Port": str(t["port"]), prefix + "Mode": "Static" if mode == "static" else "DHCP",
                    prefix + "Ip": str(t.get("ip") or ""), prefix + "Mask": str(t.get("mask") or ""),
                    prefix + "Gateway": str(t.get("gateway") or "")})
    lines = []
    for v in site.get("vlans") or []:
        try:
            prefix_len = ipaddress.IPv4Network(f"0.0.0.0/{v['mask']}").prefixlen
            lines.append(f"{int(v['id'])}, {v['ip']}/{prefix_len}")
        except (KeyError, TypeError, ValueError) as e:
            raise SiteFileError(f"a VLAN needs id, ip and mask ({type(e).__name__}: {e})")
    rec["vlans"] = "\n".join(lines)
    return rec


def ignored_keys(site):
    """Keys of a lab site file that the form of version one does not hold."""
    used = {"key", "hostname", "site_id", "lan_port", "lan_ip", "lan_mask", "transports", "vlans"}
    return sorted(k for k in site if k not in used and k not in ("mgmt_address", "serial", "customer", "role"))


def mask_public(text):
    """Public IPv4 addresses and FortiGate serial numbers out of anything that is printed."""
    def swap(m):
        try:
            return "<public address>" if ipaddress.ip_address(m.group(0)).is_global else m.group(0)
        except ValueError:
            return m.group(0)
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", swap, str(text))
    return re.sub(r"\bFG[A-Z0-9]{2,4}[A-Z0-9]{10,12}\b", "<serial>", text)


def text_of(value):
    return value.get("itemValue") if isinstance(value, dict) else value


def same(sent, kept):
    """Does the record hold what was sent? Empty and absent are the same; a picklist is read by its text."""
    a, b = text_of(sent), text_of(kept)
    blank = lambda x: x is None or str(x).strip() == ""  # noqa: E731
    if blank(a) and blank(b):
        return True
    return str(a).replace("\r", "").strip() == str(b).replace("\r", "").strip()


# ---------------------------------------------------------------- the box

def _api(*a, **k):
    from fsr import api
    return api(*a, **k)


def picklist_iris(name):
    got = [g for g in _api("GET", f"/api/3/picklist_names?$relationships=true&name={name.replace(' ', '%20')}")["hydra:member"]
           if g.get("name") == name]
    if not got:
        sys.exit(f"the picklist {name!r} is not on the box: is the solution built there? "
                 "(sdwan-bgp-loopback/scripts/build_site_module.py plan)")
    return {p["itemValue"]: p["@id"] for p in got[0]["picklists"]}


def find(key):
    hits = (_api("GET", f"/api/3/{MODULE}?name={key}", quiet=True) or {}).get("hydra:member", [])
    return [r for r in hits if r.get("name") == key]


def load_site(path):
    import yaml
    p = Path(path).expanduser()
    if not p.is_file():
        sys.exit(f"no site file at {p}")
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        sys.exit(f"the site file is not YAML: {e}")


def connector_configurations():
    """(the connector's info.json, its configurations on the box)."""
    info = json.loads((HERE.parent / "connector" / "dhoward-sdwan-provision" / "info.json").read_text(encoding="utf-8"))
    d = _api("POST", f"/api/integration/connectors/{info['name']}/{info['version']}/", {}, quiet=True) or {}
    return info, d.get("configuration") or []


def address_on_the_box(gate):
    """The address the box itself holds for a gate: the configuration of the provisioning connector
    that is named after the gate. None when there is no such configuration or it holds no address."""
    _info, configs = connector_configurations()
    for c in configs:
        if c.get("name") == gate:
            return str((c.get("config") or {}).get("host") or "").strip() or None
    return None


def management_address(site, a):
    """The first source that has it: --lab, the site file, the box. The address is never printed."""
    if a.lab:
        if not a.gate:
            sys.exit("--lab needs --gate: the lab gate whose address is read from the inventory")
        inv_file = Path(a.lab).expanduser() / "terraform" / "inventory.local.json"
        if not inv_file.is_file():
            sys.exit(f"no lab inventory at {inv_file}")
        inv = json.loads(inv_file.read_text(encoding="utf-8"))
        gate = (inv.get("spokes") or {}).get(a.gate)
        if not gate:
            sys.exit(f"the lab inventory has no spoke named {a.gate!r} (it has: {', '.join(inv.get('spokes') or {})})")
        print(f"management address: from the lab inventory, gate {a.gate}")
        return gate["transports"][0]["public_ip"]
    address = str(site.get("mgmt_address") or "").strip()
    if address:
        try:
            ipaddress.ip_address(address)
        except ValueError:
            sys.exit("`mgmt_address` is not an IPv4 or IPv6 address")
        print("management address: from the site file")
        return address
    if a.gate:
        address = address_on_the_box(a.gate)
        if address:
            print(f"management address: from the box, connector configuration `{a.gate}`")
            return address
        sys.exit(f"no management address: the site file states none, and the box holds no connector configuration "
                 f"named {a.gate!r} with an address. State `mgmt_address` in the site file.")
    sys.exit("no management address: state `mgmt_address` in the site file, or name with --gate a gate the box "
             "already knows (the lab's test gate is spoke-2)")


def show(rec, fields=EXIT_FIELDS):
    for field in fields:
        value = text_of(rec.get(field))
        if value in (None, ""):
            continue
        value = mask_public(value)
        if "\n" in value:
            print(f"  {field}:")
            for line in value.splitlines():
                print("      " + line)
        else:
            print(f"  {field}: {value}")
    config = str(rec.get("renderedConfig") or "")
    if config:
        print(f"  renderedConfig: {len(config.splitlines())} lines on the record (tunnel key shown as <PSK>: {'<PSK>' in config})")


def clear_the_key(key, replace):
    """Make room for a new record of this site. A record that left nothing on a gate is replaced;
    one that may have (Proven, Failed) only on --replace; a run in progress never."""
    for old in find(key):
        status = text_of(old.get("status"))
        if status in RUNNING:
            sys.exit(f"a run for site {key} is in progress (status {status}). Wait for it: "
                     f"`status --key {key}`. A record stuck there for more than 15 minutes: `remove --key {key} --force`.")
        if status in ("Proven", "Failed") and not replace:
            sys.exit(f"site {key} has a record that ended {status}. A gate is provisioned once: a second run on it is "
                     f"refused by the device check. To run the site again after its gate was put back to its "
                     f"starting state, pass --replace.")
        verdict = mask_public(str(text_of(old.get("verdict")) or "")).strip()
        _api("DELETE", old["@id"], quiet=True)
        print(f"the earlier record of {key} ({status}) was replaced" + (f"; it said: {verdict}" if verdict else ""))


def submit(fields, action, address, patience):
    """Create the record, confirm it holds what was sent, wait for the playbook's final status."""
    modes = picklist_iris("DHOWARD SD-WAN Addressing")
    actions = picklist_iris("DHOWARD SD-WAN Action")
    body = dict(fields, mgmtAddress=address, action=actions[action])
    for _, prefix in FORM_CIRCUITS:
        body[prefix + "Mode"] = modes[fields[prefix + "Mode"]]
    made = _api("POST", f"/api/3/{MODULE}", body, quiet=True) or {}
    if "@id" not in made:
        sys.exit(f"the box did not take the record: {made.get('_status')} {mask_public(str(made.get('_text'))[:300])}")
    iri, t0, last = made["@id"], time.time(), None
    print(f"record created: site {fields['name']}, action {action}; waiting for the playbook")
    back = {}
    while time.time() - t0 < patience:
        time.sleep(5)
        back = _api("GET", iri, quiet=True) or {}
        status = text_of(back.get("status"))
        if status != last:
            print(f"  {round(time.time() - t0):>4} s  {status}")
            last = status
        if status in DONE:
            break
    else:
        print(f"  no final status within {patience} s")
    differ = [k for k, v in dict(fields, action=action).items() if not same(v, back.get(k))]
    if differ:
        print(f"WARNING: the record does not hold what was sent for: {', '.join(differ)}. Read the record before trusting the run.")
    return back, differ


def finish(rec, wanted):
    status = text_of(rec.get("status"))
    show(rec)
    if status == wanted:
        print(f"RESULT: {status}")
        if status == "Proven":
            print(f"hand over: the step `access --key {rec.get('name')}` prints where the operator logs in to look at the site")
        return 0
    if status not in DONE:
        print(f"RESULT: no final status (the record says {status}). Look again with: status --key {rec.get('name')}")
        return 5
    print(f"RESULT: {status}" + {
        "Refused": ". Nothing was changed on any device. The verdict says why.",
        "Rolled Back": ". The push stopped and the gate was restored to its snapshot. The verdict has FortiOS's message.",
        "Failed": ". The gate's state is NOT confirmed. Stop and read the log; do not submit again.",
    }.get(status, ""))
    return EXIT_CODES.get(status, 1)


# ---------------------------------------------------------------- the steps

def prepared(a):
    site = load_site(a.site)
    try:
        fields = record_fields(site)
    except SiteFileError as e:
        sys.exit(f"the site file cannot be submitted: {e}")
    skipped = ignored_keys(site)
    if skipped:
        print(f"not on the form of version one, left out: {', '.join(skipped)}")
    return site, fields, management_address(site, a)


def step_check(a):
    _site, fields, address = prepared(a)
    clear_the_key(fields["name"], a.replace)
    rec, differ = submit(fields, "Render only", address, 180)
    code = finish(rec, "Rendered")
    sys.exit(1 if differ and code == 0 else code)


def step_deploy(a):
    if not a.gate:
        sys.exit("deploy needs --gate: the FortiGate, by the name the owner's window uses")
    from go_gate import require_go
    _site, fields, address = prepared(a)
    require_go(f"provision site {fields['name']} on the gate {a.gate} from FortiSOAR", target=a.gate)
    clear_the_key(fields["name"], a.replace)
    print("step 1 of 2: the values, with no device touched")
    rec, differ = submit(fields, "Render only", address, 180)
    if text_of(rec.get("status")) != "Rendered" or differ:
        code = finish(rec, "Rendered")
        print("not provisioned: the values did not pass. No device was touched.")
        sys.exit(code or 1)
    print("  the values pass; derived:")
    for line in mask_public(text_of(rec.get("derivedValues")) or "").splitlines():
        print("      " + line)
    _api("DELETE", rec["@id"], quiet=True)
    print("step 2 of 2: provision (device check, snapshot, push, read back)")
    rec, _ = submit(fields, "Provision", address, a.patience)
    sys.exit(finish(rec, "Proven"))


def step_status(a):
    hits = find(a.key)
    if not hits:
        sys.exit(f"no record with the site key {a.key}")
    show(hits[0], ("name", "hostname", "siteId", "action") + EXIT_FIELDS)


def step_access(a):
    """The hand-over. The one place where the gate's address is printed: the operator asked for it."""
    hits = find(a.key)
    if not hits:
        sys.exit(f"no record with the site key {a.key}")
    rec = hits[0]
    status = text_of(rec.get("status"))
    box = os.environ.get("FSR_URL", "").rstrip("/")
    print(f"site {rec.get('name')} ({rec.get('hostname')}): {status}")
    print("In FortiSOAR, the record with the values, the verdict, the log, the configuration and the evidence:")
    print(f"  {box}/modules/{MODULE}/{str(rec.get('@id') or '').rsplit('/', 1)[-1]}")
    print(f"  or: {box}, left menu `DHOWARD SD-WAN Sites`, record `{rec.get('name')}`")
    if status != "Proven":
        print(f"The site is not deployed (status {status}), so there is no gate to hand over.")
        return
    address = str(rec.get("mgmtAddress") or "").strip()
    info, configs = connector_configurations()
    customer = next((c for c in configs if c.get("name") == CUSTOMER), None)
    cfg = (customer or {}).get("config") or {}
    user = str(cfg.get("username") or "").strip()
    gui_port, note = None, "the box holds no configuration of the customer"
    if customer and address:
        from fsr import execute
        env = execute(info["name"], info["version"], customer["config_id"], "run_commands",
                      {"commands": "get system global | grep admin-sport", "host": address, "stop_on_error": False},
                      timeout=90, retries=0, quiet=True) or {}
        data = env.get("data") if isinstance(env, dict) else None
        out = " ".join(str(r.get("output")) for r in ((data or {}).get("results") or []))
        m = re.search(r"admin-sport\s*:\s*(\d+)", out)
        gui_port, note = (m.group(1), "") if m else (None, "the gate did not say")
    loop = re.search(r"loopback (\d+\.\d+\.\d+\.\d+)", str(rec.get("derivedValues") or ""))
    print("The FortiGate itself:")
    if gui_port:
        print(f"  GUI    https://{address}" + ("" if gui_port == "443" else f":{gui_port}"))
    else:
        print(f"  GUI    https://{address}   (the admin port could not be read: {note}; try it without a port, then ask)")
    print(f"  SSH    {address}, port {cfg.get('port') or 22}")
    print(f"  login  the administrator {('`' + user + '`') if user else ''} that the customer's configuration `{CUSTOMER}` uses. "
          "The password is not shown: the operator has it.")
    if loop:
        print(f"  loopback {loop.group(1)}: the site's stable address inside the overlay (it answers ping; no admin login on it)")
    print("For the operator's eyes: do not copy the address into the change log, a commit or a file.")


def step_list(_a):
    got = _api("GET", f"/api/3/{MODULE}?$limit=200", quiet=True) or {}
    if "_status" in got:
        code = got["_status"]
        sys.exit(f"the box did not list the site records (HTTP {code}). Is the solution built on this box, "
                 f"and may this key read the module `{MODULE}`? (sdwan-bgp-loopback/README.md, Install)")
    recs = got.get("hydra:member", [])
    if not recs:
        print("no site record")
    for r in sorted(recs, key=lambda r: str(r.get("name"))):
        print(f"  {str(r.get('name')):<20} site ID {str(r.get('siteId')):<6} {str(text_of(r.get('action'))):<12} "
              f"{str(text_of(r.get('status'))):<12} {mask_public(str(text_of(r.get('verdict')) or ''))[:90]}")


def step_remove(a):
    hits = find(a.key)
    if not hits:
        sys.exit(f"no record with the site key {a.key}")
    for r in hits:
        status = text_of(r.get("status"))
        if status in RUNNING and not a.force:
            sys.exit(f"the run for site {a.key} is in progress (status {status}); --force removes the record anyway")
        _api("DELETE", r["@id"], quiet=True)
        print(f"record {a.key} ({status}) deleted. The gate was not touched.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("step", choices=("template", "check", "deploy", "access", "status", "list", "remove"))
    ap.add_argument("--site", help="the site file (YAML)")
    ap.add_argument("--gate", help="the FortiGate, by the name the owner's window uses")
    ap.add_argument("--lab", help="a checkout of the lab repository: --gate's management address is read from its inventory")
    ap.add_argument("--key", help="a site key, for access, status and remove")
    ap.add_argument("--replace", action="store_true", help="replace a record of this site that ended Proven or Failed")
    ap.add_argument("--force", action="store_true", help="remove: also a record whose run is in progress")
    ap.add_argument("--patience", type=int, default=540,
                    help="deploy: seconds to wait for the final status (default 540: a run that ends Proven takes about "
                         "130, one that rolls back about 160; after that, `status` reads the record)")
    args = ap.parse_args()
    if args.step == "template":
        print(TEMPLATE, end="")
        sys.exit(0)
    if args.step in ("check", "deploy") and not args.site:
        sys.exit(f"{args.step} needs --site")
    if args.step in ("access", "status", "remove") and not args.key:
        sys.exit(f"{args.step} needs --key")
    {"check": step_check, "deploy": step_deploy, "access": step_access, "status": step_status, "list": step_list,
     "remove": step_remove}[args.step](args)
