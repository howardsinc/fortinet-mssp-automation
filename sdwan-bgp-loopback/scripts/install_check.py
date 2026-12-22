#!/usr/bin/env python3
"""Where does the installation of this solution stand on the box? READS ONLY, and names the next step.

    python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py
    python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py --gate <gate> [--gate <gate> ...]

It reads the four things the install creates (sdwan-bgp-loopback/README.md, "Install it on your FortiSOAR"):
the connector, its configurations, the module with its picklists and role grant, and the playbook.
Then it prints one line per thing, a RESULT line and what comes NEXT, and who does it:

    NEXT (agent)   a command of the install, run from the root of the repository
    NEXT (owner)   something only a person can do in the FortiSOAR GUI: stop and hand it over
    STOP           a state the install does not cover. Change nothing; show the owner this output

--gate names a FortiGate the owner wants ready for deployments: the check then also asks for a
connector configuration of that name with an address in it.

Exit codes: 0 installed, 2 not installed yet (NEXT says what is missing), 3 STOP, 1 the check
itself could not run or could not read something. With exit code 1 there is no RESULT and no NEXT.

A read that fails is never taken for "not there". While the box publishes it answers 503 for about
a minute, and a refused key answers 401: read as "nothing is installed", either would send an
install over a solution that is on the box. So one failed read ends the check with exit code 1.

What it never does: write on the box, contact a FortiGate, or print an address, a login, a tunnel
key, the customer values or a sentence of the box that could quote one. Of a configuration it
prints the name and which fields are filled. The one call that is more than a plain read is the
health check of the customer's configuration, which makes the box validate the customer values.
It is left out when that configuration holds an address, because the health check would then make
an SSH handshake with that address.

Why it exists: three of the install's scripts are not safe to repeat blindly. `connector_test.py
install` installs over whatever is there, `build_site_module.py build` publishes again (GUI users
are logged out again), and `build_provision_playbook.py` does not look for a playbook that is
already on the box: built twice, every new site record would start two runs on the same gate.
Run this first, and again after every step.
"""
import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FOLDER = HERE.parent / "connector" / "dhoward-sdwan-provision"
INFO = json.loads((FOLDER / "info.json").read_text(encoding="utf-8"))
NAME, VER = INFO["name"], INFO["version"]
MODULE = "dhoward_sdwan_sites"
ROLE = "Full App Permissions"
PICKLISTS = ("DHOWARD SD-WAN Status", "DHOWARD SD-WAN Action", "DHOWARD SD-WAN Addressing")
WORKFLOW = "DHOWARD > SD-WAN > Provision site"
CUSTOMER = "sdwan-lab"
FIXTURE = "golden-fixture"
BUILT = HERE.parent / "built-provision-site.json"
PROVEN_ON = "8.0.1"
# the customer's configuration: field in the form -> its title in the GUI
NEEDED = (("tenant", "Customer values"), ("psk", "Tunnel key"), ("username", "Username"), ("password", "Password"))
FIELDS = ("host", "username", "password", "tenant", "psk", "verify_pings")
RUN = "python scripts/run.py sdwan-bgp-loopback/scripts/"
CONN = "on the connector `DHOWARD SD-WAN Provision`, "


class Unreadable(Exception):
    """A read the check needs did not come back. Nothing is concluded from it."""
    def __init__(self, what, status):
        super().__init__(f"{what}: the box answered {status}")
        self.status = status


def failed(answer):
    """True when fsr.api(quiet=True) returned its error shape. (A health check answer has a `_status` of its own.)"""
    return isinstance(answer, dict) and "_text" in answer


def must(answer, what, absent=()):
    """The answer of a read, or Unreadable. `absent` lists the status codes that are an answer in
    themselves (a module that is not on the box answers 404); for those the result is None."""
    if failed(answer):
        if answer.get("_status") in absent:
            return None
        raise Unreadable(what, answer.get("_status"))
    if not isinstance(answer, dict):
        raise Unreadable(what, "nothing a FortiSOAR would answer")
    return answer


def members(answer, what):
    got = must(answer, what).get("hydra:member")
    if not isinstance(got, list):
        raise Unreadable(what, "an answer without a list")
    return got


def find_connector(api):
    """The connector's entry in the box's own list, or None. The list comes in pages."""
    for page in range(1, 60):
        d = must(api("GET", f"/api/integration/connectors/?page={page}", quiet=True), "the list of connectors")
        if not isinstance(d.get("data"), list):
            raise Unreadable("the list of connectors", "an answer without a list")
        for c in d["data"]:
            if c.get("name") == NAME:
                return c
        if not (d.get("nextPage") or d.get("next")):
            return None
    raise Unreadable("the list of connectors", "more pages than a FortiSOAR has connectors")


def same_box(a, b):
    """Do two URLs name the same FortiSOAR? The host without regard to case, and the port (443 when none is given)."""
    def key(url):
        u = urlparse(url if "://" in url else "https://" + url)
        return (u.hostname or "").lower(), u.port or (80 if u.scheme == "http" else 443)
    return key(a) == key(b)


def gather(api, gates=(), expect=(None, None), built_file=None):
    """Every read, in one place. Returns the facts `assess` judges; no judgement is made here.
    Raises Unreadable when a read fails: a failed read is not a missing object."""
    f = {"folder_version": VER, "gates_wanted": list(gates), "expect": tuple(expect),
         "built_file": BUILT.exists() if built_file is None else built_file}
    f["version"] = str(must(api("GET", "/api/version", quiet=True), "the version of the box").get("version") or "")

    c = find_connector(api)
    f["connector"] = None if not c else {"version": str(c.get("version")), "active": bool(c.get("active")),
                                         "status": str(c.get("status"))}
    f["configs"], f["customer_health"] = [], None
    if c:
        ver = c.get("version") or VER
        d = must(api("POST", f"/api/integration/connectors/{NAME}/{ver}/", {}, quiet=True), "the connector's configurations")
        listed = d.get("configuration")
        if not isinstance(listed, list):
            if str(c.get("config_count") or "0") not in ("0", "None"):
                raise Unreadable("the connector's configurations", "an answer without them, though the box counts some")
            listed = []
        for cfg in listed:
            values = cfg.get("config") or {}
            f["configs"].append({"name": cfg.get("name"), "config_id": cfg.get("config_id"),
                                 "filled": sorted(k for k in FIELDS if str(values.get(k) or "").strip())})
        cust = next((x for x in f["configs"] if x["name"] == CUSTOMER), None)
        if cust and "tenant" in cust["filled"]:
            if "host" in cust["filled"]:
                f["customer_health"] = "not asked"      # it would make an SSH handshake with that address
            else:
                h = api("GET", f"/api/integration/connectors/healthcheck/{NAME}/{ver}/?config={cust['config_id']}",
                        quiet=True, timeout=90, retries=0)
                # A key problem or a busy box is not a verdict on the customer values. Any other error is
                # taken as one: a box may refuse values with an HTTP error instead of an answer.
                if not isinstance(h, dict) or (failed(h) and h.get("_status") in (401, 403, 429, 502, 503, 504)):
                    must(h, f"the health check of `{CUSTOMER}`")
                # only the one word is kept: the box's sentence can quote a customer value
                f["customer_health"] = "Available" if not failed(h) and str(h.get("status")) == "Available" else "refused"

    f["picklists"] = {}
    for name in PICKLISTS:
        got = members(api("GET", f"/api/3/picklist_names?name={name.replace(' ', '%20')}", quiet=True), f"the picklist `{name}`")
        f["picklists"][name] = any(g.get("name") == name for g in got)
    f["staged"] = any(m.get("type") == MODULE for m in
                      members(api("GET", f"/api/3/staging_model_metadatas?type={MODULE}", quiet=True), "the staged modules"))
    f["live"] = bool(members(api("GET", f"/api/3/modules?type={MODULE}", quiet=True), "the modules"))

    f["grant"] = None                      # None: this key may not read the role (403). Any other failure is Unreadable
    roles = must(api("GET", "/api/3/roles?$limit=100", quiet=True), "the roles", absent=(403,))
    listed = [] if roles is None else members(roles, "the roles")
    role = next((x for x in listed if x.get("name") == ROLE), None)
    if role:
        full = must(api("GET", f"/api/3/roles/{role['uuid']}?$relationships=true", quiet=True), f"the role `{ROLE}`", absent=(403,))
        if full is not None:
            f["grant"] = any((p.get("module") or {}).get("type") == MODULE
                             and all(p.get(k) for k in ("canCreate", "canRead", "canUpdate", "canDelete", "canExecute"))
                             for p in full.get("modulePermissions") or [])

    f["playbooks"] = []
    hits = members(api("GET", "/api/3/workflows?name=" + WORKFLOW.replace(" ", "%20").replace(">", "%3E"), quiet=True), "the playbooks")
    for w in [w for w in hits if w.get("name") == WORKFLOW]:
        back = must(api("GET", f"{w['@id']}?$relationships=true", quiet=True), "the playbook")
        steps = back.get("steps") or []
        used = sorted({str((s.get("arguments") or {}).get("config")) for s in steps
                       if isinstance(s, dict) and (s.get("arguments") or {}).get("connector") == NAME})
        f["playbooks"].append({"active": bool(back.get("isActive")), "steps": len(steps), "routes": len(back.get("routes") or []),
                               "trigger": bool(back.get("triggerStep")),
                               "configs_used": used if all(isinstance(s, dict) for s in steps) else None})

    # 404: the module is not on the box. 403: it is, and this key may not read it. A new module has no
    # role grant at all, so until the grant every caller gets 403. Both are answers, not failed reads.
    recs = api("GET", f"/api/3/{MODULE}?$limit=1", quiet=True)
    f["records_denied"] = failed(recs) and recs.get("_status") == 403
    recs = must(recs, "the site records", absent=(403, 404))
    f["records"] = None if recs is None else recs.get("hydra:totalItems")
    return f


def assess(f):
    """(rows, result, next lines, exit code) from the facts. Pure: no box is asked here."""
    rows, nxt = [], []
    stop = []                               # states the install does not cover

    def row(n, what, state, text):
        rows.append((n, what, state, text))

    # --- 1 the connector
    c = f["connector"]
    wait = False
    if not c:
        row(1, "connector", "missing", f"{NAME} is not on the box")
    elif c["version"] != f["folder_version"]:
        row(1, "connector", "STOP", f"the box has version {c['version']}, this repository holds {f['folder_version']}")
        stop.append(f"The box runs another version of the connector ({c['version']}) than this repository ({f['folder_version']}). "
                    "An upgrade or a downgrade under a built playbook is not part of the install: the owner decides.")
    elif not c["active"] or c["status"] != "Completed":
        wait = True
        row(1, "connector", "wait", f"{NAME} {c['version']} is listed, but active={c['active']} status={c['status']}")
    else:
        row(1, "connector", "ok", f"{NAME} {c['version']} installed and active")
    connector_ok = bool(c) and not stop and not wait

    # --- 2 the configurations
    by_name = {x["name"]: x for x in f["configs"]}
    cust = by_name.get(CUSTOMER)
    owner = []                              # what only a person can do, in the GUI
    gates = sorted(n for n, x in by_name.items() if n not in (CUSTOMER, FIXTURE) and "host" in x["filled"])
    if not connector_ok:
        row(2, "configurations", "-", "not looked at: the connector comes first")
    else:
        if not cust:
            owner.append(CONN + f"create the configuration `{CUSTOMER}` with {', '.join(t for _k, t in NEEDED)} (install step 2)")
        else:
            lacking = [title for key, title in NEEDED if key not in cust["filled"]]
            if lacking:
                owner.append(CONN + f"fill in on the configuration `{CUSTOMER}`: {', '.join(lacking)} (install step 2)")
            elif f["customer_health"] == "not asked":
                owner.append(CONN + f"empty the field FortiGate address of the configuration `{CUSTOMER}`. With an address in it "
                             "the health check would contact that gate, so the customer values were not validated")
            elif f["customer_health"] != "Available":
                owner.append(CONN + f"correct the Customer values of `{CUSTOMER}`: the box does not accept them. The health check "
                             "of that configuration, in the GUI, shows the sentence that names the value")
        for g in f["gates_wanted"]:
            if g not in by_name:
                owner.append(CONN + f"create the configuration `{g}` with the FortiGate address, and nothing else")
            elif "host" not in by_name[g]["filled"]:
                owner.append(CONN + f"fill in the FortiGate address on the configuration `{g}`")
        said = []
        if cust:
            said.append(f"`{CUSTOMER}` has " + (", ".join(t for k, t in NEEDED if k in cust["filled"]) or "nothing filled in")
                        + (", Ping targets" if "verify_pings" in cust["filled"] else "; no Ping targets, so a run proves no pings"))
            if f["customer_health"] == "Available":
                said.append("the box accepts the customer values")
        said.append("gates with an address: " + (", ".join(f"`{g}`" for g in gates) if gates
                                                  else "none (a site file must then state mgmt_address)"))
        if FIXTURE in by_name:
            said.append(f"note: `{FIXTURE}` is left over from an interrupted connector check; the owner deletes it in the GUI "
                        "before `connector_test.py lab` runs again")
        row(2, "configurations", "owner" if owner else "ok", "; ".join(said))

    # --- 4 the module (3 is the connector check `lab`, which leaves nothing to read)
    lists = sum(1 for ok in f["picklists"].values() if ok)
    grant = {True: "role grant in place", False: "NO role grant", None: "role grant not readable with this key"}[f["grant"]]
    if f["live"]:
        denied = f["grant"] is False or bool(f.get("records_denied"))
        state = "STOP" if lists != len(PICKLISTS) else ("owner" if denied else "ok")
        row(4, "module", state, f"{MODULE} is live, picklists {lists} of {len(PICKLISTS)}, {grant}"
            + ("; this key may not read its records" if f.get("records_denied") else ""))
        if lists != len(PICKLISTS):
            stop.append("The module is live but a picklist of it is missing. That is not a state the build leaves: the owner decides "
                        "whether to remove the module (`build_site_module.py remove`) and build again.")
        elif f["grant"] is False:
            owner.append(f"grant create, read, update, delete and execute on `DHOWARD SD-WAN Sites` to the role `{ROLE}` "
                         "(Settings > Roles)")
        elif f.get("records_denied"):
            owner.append("grant create, read, update, delete and execute on `DHOWARD SD-WAN Sites` to the role of the operator's "
                         "key (Settings > Roles): the box refuses this key the site records")
    elif f["staged"]:
        row(4, "module", "missing", f"{MODULE} is staged but not live (a publish did not finish); picklists {lists} of {len(PICKLISTS)}")
    else:
        row(4, "module", "missing", f"{MODULE} is not on the box; picklists {lists} of {len(PICKLISTS)}")

    # --- 5 the playbook
    books = f["playbooks"]
    want_steps, want_routes = f["expect"]
    if len(books) > 1:
        row(5, "playbook", "STOP", f"{len(books)} playbooks are named `{WORKFLOW}`")
        stop.append(f"{len(books)} playbooks carry the name `{WORKFLOW}`. Every new site record starts each of them, so a deployment "
                    "would run more than once on the same gate. Create no site record. On the owner's word: "
                    f"`{RUN}build_provision_playbook.py --remove` removes all of them, then build once.")
    elif len(books) == 1:
        b = books[0]
        faults = []
        if not b["active"]:
            faults.append("it is not active")
        if not b["trigger"]:
            faults.append("it has no trigger step")
        if want_steps and (b["steps"], b["routes"]) != (want_steps, want_routes):
            faults.append(f"it has {b['steps']} steps and {b['routes']} routes, the build makes {want_steps} and {want_routes}")
        if not c:
            faults.append("the connector it calls is not on the box")
        elif connector_ok and not cust:
            faults.append(f"the configuration `{CUSTOMER}` it was built on is not on the box")
        elif cust and b["configs_used"] is not None and b["configs_used"] != [str(cust["config_id"])]:
            faults.append(f"its connector steps do not use the configuration `{CUSTOMER}` that is on the box now")
        if not f["live"]:
            faults.append("its module is not live")
        if faults:
            row(5, "playbook", "STOP", f"`{WORKFLOW}` is on the box, but " + "; ".join(faults))
            stop.append("The playbook on the box is not the one the build leaves: " + "; ".join(faults) + ". Do not build a second one, "
                        "and create no site record: it would start this playbook. "
                        f"On the owner's word: `{RUN}build_provision_playbook.py --remove`, then run this check again. "
                        "It leads through what is missing and names the build when the box is ready for it.")
        else:
            row(5, "playbook", "ok", f"`{WORKFLOW}` is active, {b['steps']} steps, {b['routes']} routes"
                + (", on the customer's configuration" if b["configs_used"] is not None and cust else ""))
    else:
        row(5, "playbook", "missing", f"`{WORKFLOW}` is not on the box"
            + (f"; the file {BUILT.name} of an earlier build is in this clone" if f["built_file"] else ""))

    # --- the verdict
    notes = []
    if f["version"] and not f["version"].startswith(PROVEN_ON):
        notes.append(f"note: this box runs FortiSOAR {f['version']}; the solution is proven on {PROVEN_ON} only. "
                     "Tell the owner before the first write.")
    if stop:
        return rows, "STOP", ["STOP: " + s for s in stop] + notes, 3
    if wait:
        nxt.append("NEXT (agent): wait one minute and run this check again: the box may still be installing the connector.")
        nxt.append("             If it says this a second time, stop, change nothing, and show the owner this output.")
        return rows, "not installed yet", nxt + notes, 2
    if all(state == "ok" for _n, _w, state, _t in rows):
        nxt.append(f"NEXT: nothing to install. `{RUN}site_deploy.py list` answers; a site is deployed with the skill's deploy job (references/deploy.md).")
        return rows, "installed", nxt + notes, 0
    if not c:
        nxt.append(f"NEXT (agent): install step 1, the connector:  {RUN}connector_test.py install")
        nxt.append("             On a box with no configuration yet it ends at `4 config` with exit code 1. That is expected.")
        nxt.append("             Then run this check again before anything else: it says whether the box has taken the connector.")
        return rows, "not installed yet", nxt + notes, 2
    states = {what: state for _n, what, state, _t in rows}
    if owner and states["playbook"] == "ok":
        nxt.append("NEXT (owner): in the FortiSOAR GUI. Only a person can do these; stop and hand them over:")
        nxt += [f"             - {o}" for o in owner]
        return rows, "installed, with something left for the owner", nxt + notes, 2
    if not f["live"]:
        # `lab` leaves nothing on the box to read, so it is named for as long as the module is not built
        nxt.append("NEXT (agent): install step 3, the connector's own check, no device. Skip it only if it passed on this box")
        nxt.append(f"             in this sitting. If it does not pass, stop:  {RUN}connector_test.py lab")
    if owner:
        nxt.append("NEXT (owner): in the FortiSOAR GUI. Only a person can do these; stop and hand them over:")
        nxt += [f"             - {o}" for o in owner]
    elif not f["live"]:
        nxt.append("NEXT (agent): install step 4, the module. Say first that GUI users are logged out for about a minute.")
        nxt.append(f"             {RUN}build_site_module.py plan" + ("" if not f["staged"] else "    (optional: it writes nothing)"))
        nxt.append(f"             {RUN}build_site_module.py build" + ("" if not f["staged"] else "    (it finds the staging entry and publishes)"))
        nxt.append("             Then run this check again.")
    else:
        if f["built_file"]:
            nxt.append(f"NEXT (agent): {BUILT.name} is left from an earlier build and no playbook is on the box. Clear it first:")
            nxt.append(f"             {RUN}build_provision_playbook.py --remove")
        nxt.append("NEXT (agent): install step 5, the playbook. The module's test comes first, and it has to end with exit code 0.")
        nxt.append("             If it does not, stop and build no playbook:")
        nxt.append(f"             {RUN}build_site_module.py smoke")
        nxt.append(f"             {RUN}build_provision_playbook.py --dry-run")
        nxt.append(f"             {RUN}build_provision_playbook.py")
    return rows, "not installed yet", nxt + notes, 2


def main():
    ap = argparse.ArgumentParser(description="Where the installation of sdwan-bgp-loopback stands on the box. Reads only.")
    ap.add_argument("--gate", action="append", default=[], help="a FortiGate that must have a connector configuration with an address")
    a = ap.parse_args()

    import fsr
    if not fsr.REGISTRY or not fsr.BOX:
        sys.exit("no FortiSOAR is registered in box/ of this clone, so nothing guards against the wrong box. Nothing was read.\n"
                 "Register the box first: FRAMEWORK.md, \"Register your box\". Then run this check again.")
    shell = os.environ.get("FSR_URL") or ""
    if shell and not same_box(shell, fsr.BASE):
        sys.exit("FSR_URL is set in this shell and names another address than the credential file of the registered box.\n"
                 "Some scripts of the install would follow the one and some the other. Nothing was read.\n"
                 "Remove FSR_URL and FSR_API_KEY from the shell, then run this check again.")
    spec = importlib.util.spec_from_file_location("build_provision_playbook", HERE / "build_provision_playbook.py")
    book = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(book)
    d = book.definition(True)               # the dry-run definition: asks the box nothing

    try:
        f = gather(fsr.api, gates=a.gate, expect=(len(d.steps), len(d.routes)))
    except Unreadable as e:
        why = {401: "The box refuses the key: it is wrong, expired or revoked. The operator gets a new one.",
               403: "The key may not read that. The install was built with a key whose role is Full App Permissions: "
                    "the owner looks at the role of the operator's key.",
               }.get(e.status, "The box may be busy: while it publishes it answers like this for about a minute. "
                               "Wait, then run this check again.")
        sys.exit(f"the check could not read {e}.\n{why}\n"
                 "Nothing was concluded, and there is no next step from this run. Do not run an install command now.")
    rows, result, nxt, code = assess(f)
    print(f"sdwan-bgp-loopback install check: box `{fsr.BOX}`, FortiSOAR {f['version'] or 'version not read'}. Nothing was written.\n")
    for n, what, state, text in rows:
        print(f"  {n} {what:<15} {state:<8} {text}")
    print(f"  - {'site records':<15} {'':<8} " + ("this key may not read them" if f["records_denied"] else
                                                "the module does not answer" if f["records"] is None else str(f["records"])))
    print(f"\nRESULT: {result}")
    for line in nxt:
        print(line)
    sys.exit(code)


if __name__ == "__main__":
    main()
