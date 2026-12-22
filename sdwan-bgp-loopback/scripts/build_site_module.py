#!/usr/bin/env python3
"""Design rung 6: the module `dhoward_sdwan_sites` and its form. One record is one site.

    python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py plan
    python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py build
    python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py smoke
    python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py remove

plan     prints what build would write. Writes nothing.
build    three picklists, the module staged, PUBLISH, then the role grant. Publishing reloads the
         application layer: people in the GUI are logged out for about a minute. Announce it first.
         A new module has no role permission at all: until the grant, every caller gets 403.
smoke    creates one record through the API, reads it back, checks that a second record with the
         same site key is refused, and deletes it.
remove   deletes the module (staging entry, then publish) and the three picklists.

Each of these calls was first proven on another module of the same kind.
The entry fields are what the engineer types, the exit fields what the run writes back. The connector turns a
record into the lab's site values (`site_from_record` in connector.py): field names here and there
must stay the same.
"""
import argparse
import json
import sys
import time

from fsr import api

TYPE = "dhoward_sdwan_sites"
SINGULAR, PLURAL = "DHOWARD SD-WAN Site", "DHOWARD SD-WAN Sites"
ROLE = "Full App Permissions"
PICKLISTS = {
    "DHOWARD SD-WAN Status": ["Submitted", "Validating", "Refused", "Rendered", "Snapshot Taken", "Pushing", "Verifying",
                              "Proven", "Rolled Back", "Failed"],
    "DHOWARD SD-WAN Action": ["Render only", "Provision"],
    "DHOWARD SD-WAN Addressing": ["DHCP", "Static"],
}


def ensure_picklist(name, items, write=True):
    got = (api("GET", f"/api/3/picklist_names?$relationships=true&name={name.replace(' ', '%20')}", quiet=True) or {}).get("hydra:member", [])
    got = [g for g in got if g.get("name") == name]
    if got:
        print(f"  picklist '{name}' exists")
        return {p["itemValue"]: p["@id"] for p in got[0]["picklists"]}
    if not write:
        print(f"  picklist '{name}' would be created: {items}")
        return {v: f"<{name}/{v}>" for v in items}
    made = api("POST", "/api/3/picklist_names?$relationships=true",
               {"name": name, "picklists": [{"itemValue": v, "orderIndex": i} for i, v in enumerate(items)]})
    print(f"  picklist '{name}' created ({len(items)} items)")
    return {p["itemValue"]: p["@id"] for p in made["picklists"]}


def attr(name, label, ftype="string", form="text", order=0, required=False, grid=False, **extra):
    a = {"type": ftype, "name": name, "formType": form, "orderIndex": order,
         "validation": {"required": required, "minlength": 0, "maxlength": 10485761},
         "defaultValue": extra.pop("default", ""), "tooltip": extra.pop("tooltip", None),
         "visibility": True, "gridColumn": grid, "searchable": False, "encrypted": False,
         "unique": False, "collection": False, "peerReplicable": True, "system": False,
         "inversedField": None, "ownsRelationship": False, "readable": True, "writeable": True,
         "descriptions": {"singular": label}, "displayName": "{{ %s }}" % name}
    a.update(extra)
    return a


def pick(name, label, listname, order, default_iri=None, required=False, grid=False, tooltip=None):
    return attr(name, label, ftype="picklists", form="picklist", order=order, required=required, grid=grid,
                default=default_iri, tooltip=tooltip,
                dataSource={"model": "picklists",
                            "query": {"logic": "AND",
                                      "filters": [{"field": "listName__name", "operator": "eq", "value": listname}],
                                      "sort": [{"field": "orderIndex", "direction": "ASC"}]}})


def module_body(iris):
    status, action, addressing = (iris[n] for n in PICKLISTS)
    o = iter(range(1, 200))
    fields = [
        # ---- entry: what the engineer types
        attr("name", "Site key", order=next(o), required=True, grid=True,
             tooltip="The short name of the site, for example spoke-3. Unique."),
        attr("hostname", "Hostname", order=next(o), required=True, grid=True, tooltip="The FortiGate's host name."),
        attr("siteId", "Site ID", ftype="integer", form="integer", order=next(o), required=True, grid=True, default=None,
             tooltip="A whole number, unique per customer. It decides the site's loopback address."),
        attr("customer", "Customer", order=next(o), default="sdwan-lab",
             tooltip="The customer whose values, tunnel key and login the run uses (a configuration of the connector)."),
        attr("mgmtAddress", "Management address", order=next(o), required=True,
             tooltip="Where FortiSOAR reaches the FortiGate by SSH. It must lead to the port of the first circuit (WAN1)."),
        pick("action", "Action", "DHOWARD SD-WAN Action", next(o), default_iri=action["Render only"], required=True, grid=True,
             tooltip="Render only touches no device. Provision checks the device, takes a snapshot, pushes and verifies."),
        attr("lanPort", "LAN port", order=next(o), required=True, default="port3"),
        attr("lanIp", "LAN address", form="ipv4", order=next(o), required=True, tooltip="The FortiGate's address on the LAN. Always static."),
        attr("lanMask", "LAN mask", form="ipv4", order=next(o), required=True, default="255.255.255.0"),
    ]
    for label, prefix, port in (("WAN1", "wan1", "port1"), ("WAN2", "wan2", "port2"), ("5G", "fiveG", "")):
        fields += [
            attr(prefix + "Port", f"{label} port", order=next(o), default=port,
                 tooltip=f"Leave empty when the site has no {label} circuit."),
            pick(prefix + "Mode", f"{label} addressing", "DHOWARD SD-WAN Addressing", next(o), default_iri=addressing["DHCP"],
                 tooltip="DHCP needs nothing more. Static needs the address, the mask and the gateway."),
            attr(prefix + "Ip", f"{label} address (static)", form="ipv4", order=next(o)),
            attr(prefix + "Mask", f"{label} mask (static)", form="ipv4", order=next(o)),
            attr(prefix + "Gateway", f"{label} gateway (static)", form="ipv4", order=next(o)),
        ]
    fields += [
        attr("vlans", "VLANs", form="textarea", order=next(o), default=None,
             tooltip="One VLAN per line: the VLAN number, a comma, the FortiGate's address with its prefix length. Example: 11, 192.168.11.1/24"),
        attr("serialNumber", "Serial number", order=next(o),
             tooltip="Optional. When given, the device must have this serial number."),
        # ---- exit: what the run writes back
        pick("status", "Status", "DHOWARD SD-WAN Status", next(o), default_iri=status["Submitted"], grid=True),
        attr("verdict", "Verdict", form="textarea", order=next(o), default=None, grid=True,
             tooltip="One sentence: why it was refused, what was proven, or where the push stopped."),
        attr("runLog", "Log", form="textarea", order=next(o), default=None, tooltip="One line per step of the run."),
        attr("derivedValues", "Derived values", form="textarea", order=next(o), default=None,
             tooltip="Loopback, stages, the addressing of each circuit as the run understood it."),
        attr("configSha256", "Configuration SHA-256", order=next(o)),
        attr("renderedConfig", "Rendered configuration", form="textarea", order=next(o), default=None,
             tooltip="The configuration of the site, with the tunnel key shown as <PSK>."),
        attr("snapshotRevision", "Snapshot revision", ftype="integer", form="integer", order=next(o), default=None,
             tooltip="The revision on the device that holds its state before the push. Restoring it is the undo."),
        attr("pushSummary", "Push", form="textarea", order=next(o), default=None),
        attr("evidence", "Evidence", form="textarea", order=next(o), default=None,
             tooltip="What was read back from the device: settings, tunnels, BGP, SLA, pings."),
        attr("deviceInfo", "Device", order=next(o), tooltip="Version and serial number as read from the device."),
    ]
    return {
        "type": TYPE, "module": TYPE,
        "descriptions": {"singular": SINGULAR, "plural": PLURAL},
        "displayName": "{{ name }}",
        "uniqueConstraint": [{f"{TYPE}_unique": {"columns": ["name"]}}],
        "defaultSort": [{"direction": "ASC", "field": "name"}],
        "ownable": True, "userOwnable": False, "trackable": True, "taggable": True,
        "indexable": True, "writable": True, "queueable": False,
        "peerReplicable": False, "system": False, "softDeleteable": False,
        "archivable": False, "paused": False, "partitionBy": "modifyDate",
        "archivalCriteria": {"keep_primary_data_for": 24, "delete_primary_data_after": 60},
        "archivalFilters": {}, "enableReplication": True,
        "attributes": fields,
    }


def staged():
    got = (api("GET", f"/api/3/staging_model_metadatas?type={TYPE}", quiet=True) or {}).get("hydra:member", [])
    return [m for m in got if m.get("type") == TYPE]


def live():
    return (api("GET", f"/api/3/modules?type={TYPE}", quiet=True) or {}).get("hydra:member", [])


def publish(label):
    r = api("PUT", "/api/publish", {}, quiet=True)
    print(f"  publish ({label}): {r}")


def grant():
    mod = live()[0]
    roles = api("GET", "/api/3/roles?$limit=100")["hydra:member"]
    role = next(x for x in roles if x["name"] == ROLE)
    full = api("GET", f"/api/3/roles/{role['uuid']}?$relationships=true")
    if any((p.get("module") or {}).get("type") == TYPE for p in full["modulePermissions"]):
        print(f"  role '{ROLE}': the grant is already there")
        return True
    perms = [p["@id"] for p in full["modulePermissions"]]
    perms.append({"canCreate": True, "canRead": True, "canUpdate": True, "canDelete": True, "canExecute": True,
                  "module": mod["@id"], "fieldPermissions": []})
    r = api("PUT", f"/api/3/roles/{role['uuid']}?$relationships=true",
            {"name": full["name"], "description": full.get("description"), "modulePermissions": perms}, quiet=True) or {}
    if "_status" in r:
        print(f"  role '{ROLE}': the grant was refused with this key ({r['_status']}). A person with a GUI login must grant "
              f"create, read, update, delete and execute on '{PLURAL}' to that role (Settings > Roles).")
        return False
    print(f"  role '{ROLE}': create, read, update, delete and execute granted on {TYPE}")
    return True


def build(a):
    print("1 picklists")
    iris = {n: ensure_picklist(n, items) for n, items in PICKLISTS.items()}
    print("2 stage the module")
    if staged():
        print(f"  a staging entry for {TYPE} exists: left as it is")
    else:
        r = api("POST", "/api/3/staging_model_metadatas?$relationships=true", module_body(iris), quiet=True) or {}
        if "_status" in r:
            sys.exit(f"  staging refused: {r['_status']} {str(r.get('_text'))[:600]}")
        print(f"  staged: {len(r.get('attributes', []))} fields, table {r.get('tableName')}")
    print("3 publish (the GUI logs people out for about a minute)")
    publish("build")
    for i in range(40):
        if live():
            print(f"  the module is registered after about {i * 10} s")
            break
        time.sleep(10)
    else:
        sys.exit("  the module was not registered within 6 minutes")
    print("4 role grant")
    ok = grant()
    print("built" if ok else "built, but the role grant is still to do")


def plan(a):
    iris = {n: ensure_picklist(n, items, write=False) for n, items in PICKLISTS.items()}
    body = module_body(iris)
    print(f"module {TYPE} ('{PLURAL}'), {len(body['attributes'])} fields, unique on the site key; role grant to '{ROLE}'")
    for f in body["attributes"]:
        print(f"  {f['orderIndex']:>3} {f['name']:<18} {f['formType']:<9} {'required ' if f['validation']['required'] else '         '}"
              f"{f['descriptions']['singular']}")
    print(f"already staged: {bool(staged())}; already live: {bool(live())}")


def smoke(a):
    rec = {"name": "smoke-site", "hostname": "smoke-host", "siteId": 4000, "mgmtAddress": "192.0.2.10",
           "lanPort": "port3", "lanIp": "10.99.0.1", "lanMask": "255.255.255.0", "vlans": "11, 192.168.11.1/24"}
    r = api("POST", f"/api/3/{TYPE}", rec, quiet=True) or {}
    if "_status" in r:
        sys.exit(f"create refused: {r['_status']} {str(r.get('_text'))[:300]}")
    iri = r["@id"]
    back = api("GET", iri)
    kept = all(back.get(k) == v for k, v in rec.items())
    defaults = {k: (back.get(k) or {}).get("itemValue") if isinstance(back.get(k), dict) else back.get(k)
                for k in ("action", "status", "wan1Mode", "wan2Mode", "wan1Port", "wan2Port", "customer")}
    dup = api("POST", f"/api/3/{TYPE}", rec, quiet=True) or {}
    api("DELETE", iri, quiet=True)
    print(f"record created and read back: the typed values kept = {kept}; defaults {json.dumps(defaults)}")
    print(f"a second record with the same site key: {'refused (' + str(dup.get('_status')) + ')' if '_status' in dup else 'ACCEPTED'}")
    if "_status" not in dup:
        api("DELETE", dup["@id"], quiet=True)
    print("record deleted")
    sys.exit(0 if kept and "_status" in dup else 1)


def remove(a):
    for m in staged():
        r = api("DELETE", f"/api/3/staging_model_metadatas/{m['uuid']}", quiet=True)
        print(f"staging entry removed: {r if r else 'ok'}")
    publish("remove")
    for i in range(40):
        if not live():
            print(f"the module is gone after about {i * 10} s")
            break
        time.sleep(10)
    for name in PICKLISTS:
        got = [g for g in (api("GET", f"/api/3/picklist_names?name={name.replace(' ', '%20')}", quiet=True) or {}).get("hydra:member", [])
               if g.get("name") == name]
        for g in got:
            r = api("DELETE", g["@id"], quiet=True)
            print(f"picklist '{name}' removed: {r if r else 'ok'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("step", choices=("plan", "build", "smoke", "remove"))
    args = ap.parse_args()
    {"plan": plan, "build": build, "smoke": smoke, "remove": remove}[args.step](args)
