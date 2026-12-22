#!/usr/bin/env python3
"""Design rung 7: the playbook `DHOWARD > SD-WAN > Provision site`. One record, the whole run.

    python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py --dry-run
    python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py
    python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py --remove

It starts when a record of the module `dhoward_sdwan_sites` is created. Saving the form is the
approval, so everything that can refuse runs before the first write:

    render (the lab's schema and templates, no device)      -> Refused, or the configuration on the record
    action is `Render only`                                 -> Rendered, no device touched
    check the device (one login, reads only)                -> Refused
    push (checks again, snapshot, then line by line)        -> Refused, or stopped: restore, wait, compare -> Rolled Back / Failed
    wait, verify; wait, verify; wait, verify                -> Proven, or Failed with what was read

Every step that contacts the gate is one connector operation and one login. The playbook holds no
logic of its own: each operation returns the sentence (`verdict`), the log line and the texts the
record shows. The connector configuration is the customer `sdwan-lab` (sdwan-bgp-loopback/README.md, Install step 2).

The built workflow is written to ../built-provision-site.json; `build` refuses to run twice.
"""
import json
import sys
from pathlib import Path

import requests

import build_lib as B
from fsr import api

HERE = Path(__file__).resolve().parent
FOLDER = HERE.parent / "connector" / "dhoward-sdwan-provision"
INFO = json.loads((FOLDER / "info.json").read_text(encoding="utf-8"))
NAME, VER = INFO["name"], INFO["version"]
MODULE = "dhoward_sdwan_sites"
COLLECTION = "DHOWARD - SD-WAN Provisioning"
WORKFLOW = "DHOWARD > SD-WAN > Provision site"
CUSTOMER = "sdwan-lab"
OUT = HERE.parent / "built-provision-site.json"
REC = "{{vars.input.records[0]}}"
REC_IRI = "{{vars.input.records[0]['@id']}}"


def status_iris():
    got = [g for g in (api("GET", "/api/3/picklist_names?$relationships=true&name=DHOWARD%20SD-WAN%20Status", quiet=True) or {})
           .get("hydra:member", []) if g.get("name") == "DHOWARD SD-WAN Status"]
    if not got:
        sys.exit("the picklist `DHOWARD SD-WAN Status` is not on the box: build the module first (build_site_module.py build)")
    return {p["itemValue"]: p["@id"] for p in got[0]["picklists"]}


def customer_config():
    d = api("POST", f"/api/integration/connectors/{NAME}/{VER}/", {}, quiet=True) or {}
    hits = [c for c in d.get("configuration") or [] if c.get("name") == CUSTOMER]
    if not hits:
        sys.exit(f"the connector has no configuration named {CUSTOMER}: create it first (sdwan-bgp-loopback/README.md, Install step 2)")
    return hits[0]["config_id"]


def trigger():
    return {"resource": MODULE, "resources": [MODULE], "__triggerLimit": True, "triggerOnSource": True,
            "triggerOnReplicate": False,
            "step_variables": {"input": {"params": [], "records": [REC]}},
            "fieldbasedtrigger": {"sort": [], "limit": 30, "logic": "AND", "filters": []}}


def update(fields):
    return {"resource": dict(fields), "_showJson": False, "operation": "Overwrite", "collection": REC_IRI, "__recommend": [],
            "collectionType": f"/api/3/{MODULE}", "fieldOperation": {"recordTags": "Overwrite"}, "step_variables": []}


def wait(seconds):
    return {"delay": {"days": 0, "hours": 0, "weeks": 0, "minutes": "0", "seconds": str(seconds)}}


def data(step, field):
    return "{{vars.steps." + step + ".data." + field + "}}"


def log(*steps):
    return "\n".join(data(s, "log_line") for s in steps)


def definition(dry_run):
    S = status_iris() if not dry_run else {k: f"<status {k}>" for k in (
        "Validating", "Refused", "Rendered", "Pushing", "Verifying", "Proven", "Rolled Back", "Failed")}
    c = B.conn(NAME, VER, customer_config() if not dry_run else "<config id of sdwan-lab>", INFO["label"])

    def op(operation, title, params):
        return B.connector_step(c, operation, title, params)

    site = {"record": REC}
    steps = [
        ("Start", "OnCreate", "a new SD-WAN site record", trigger()),
        ("Validating", "UpdateRecord", "the record shows that the run started", update({"status": S["Validating"]})),
        ("Render", "Connectors", "the lab's schema and templates; no device", op("render_site", "Render Site", site)),
        ("Values_Pass", "Decision", "", B.decision("vars.steps.Render.data.ok", "Save_Render", "Refused_Values")),
        ("Refused_Values", "UpdateRecord", "nothing was touched", update({
            "status": S["Refused"], "verdict": data("Render", "verdict"), "runLog": log("Render")})),
        ("Save_Render", "UpdateRecord", "the configuration and what was derived, on the record", update({
            "renderedConfig": data("Render", "config"), "configSha256": data("Render", "sha256"),
            "derivedValues": data("Render", "derived_text"), "runLog": log("Render")})),
        ("Provision_Asked", "Decision", "", B.decision("vars.input.records[0].action.itemValue == 'Provision'", "Check", "Rendered")),
        ("Rendered", "UpdateRecord", "render only: no device was touched", update({
            "status": S["Rendered"], "verdict": data("Render", "verdict")})),
        ("Check", "Connectors", "one login, reads only", op("check_device", "Check Device", site)),
        ("Device_Fits", "Decision", "", B.decision("vars.steps.Check.data.ok", "Pushing", "Refused_Device")),
        ("Refused_Device", "UpdateRecord", "nothing was changed", update({
            "status": S["Refused"], "verdict": data("Check", "verdict"), "evidence": data("Check", "checks_text"),
            "deviceInfo": data("Check", "device_text"), "runLog": log("Render", "Check")})),
        ("Pushing", "UpdateRecord", "", update({
            "status": S["Pushing"], "deviceInfo": data("Check", "device_text"), "runLog": log("Render", "Check")})),
        ("Push", "Connectors", "checks again, snapshot, then the configuration line by line", op("push", "Push", site)),
        ("Push_Done", "Decision", "", B.decision("vars.steps.Push.data.ok", "Verifying", "Push_Changed")),
        ("Push_Changed", "Decision", "", B.decision("vars.steps.Push.data.changed", "Restore", "Refused_Push")),
        ("Refused_Push", "UpdateRecord", "the push refused before it changed anything", update({
            "status": S["Refused"], "verdict": data("Push", "verdict"), "evidence": data("Push", "checks_text"),
            "runLog": log("Render", "Check", "Push")})),
        ("Restore", "Connectors", "the undo: the snapshot is loaded and the device reboots",
         op("restore", "Restore", {"record": REC, "revision": data("Push", "snapshot_revision")})),
        ("Wait_For_Reboot", "Wait", "the device is away for about a minute", wait(150)),
        ("Hash_After", "Connectors", "one login, reads only", op("config_hash", "Configuration Hash", {"record": REC})),
        ("Is_Rolled_Back", "Decision", "",
         B.decision("vars.steps.Hash_After.data.sha256 == vars.steps.Push.data.sha256_before", "Rolled_Back", "Failed_Rollback")),
        ("Rolled_Back", "UpdateRecord", "the configuration is the one before the push", update({
            "status": S["Rolled Back"], "snapshotRevision": data("Push", "snapshot_revision"),
            "verdict": data("Push", "verdict") + " The snapshot was restored and the configuration is the one before the push.",
            "pushSummary": data("Push", "push_text"), "runLog": log("Render", "Check", "Push", "Restore", "Hash_After")})),
        ("Failed_Rollback", "UpdateRecord", "a person must look", update({
            "status": S["Failed"], "snapshotRevision": data("Push", "snapshot_revision"),
            "verdict": data("Push", "verdict") + " The snapshot was restored, but the configuration read back differs from the one before the push.",
            "pushSummary": data("Push", "push_text"), "runLog": log("Render", "Check", "Push", "Restore", "Hash_After")})),
        ("Verifying", "UpdateRecord", "", update({
            "status": S["Verifying"], "snapshotRevision": data("Push", "snapshot_revision"), "pushSummary": data("Push", "push_text"),
            "runLog": log("Render", "Check", "Push")})),
    ]
    routes = [("Start", "Validating"), ("Validating", "Render"), ("Render", "Values_Pass"),
              ("Values_Pass", "Save_Render", "Yes"), ("Values_Pass", "Refused_Values", "No"),
              ("Save_Render", "Provision_Asked"), ("Provision_Asked", "Check", "Yes"), ("Provision_Asked", "Rendered", "No"),
              ("Check", "Device_Fits"), ("Device_Fits", "Pushing", "Yes"), ("Device_Fits", "Refused_Device", "No"),
              ("Pushing", "Push"), ("Push", "Push_Done"), ("Push_Done", "Verifying", "Yes"), ("Push_Done", "Push_Changed", "No"),
              ("Push_Changed", "Restore", "Yes"), ("Push_Changed", "Refused_Push", "No"),
              ("Restore", "Wait_For_Reboot"), ("Wait_For_Reboot", "Hash_After"), ("Hash_After", "Is_Rolled_Back"),
              ("Is_Rolled_Back", "Rolled_Back", "Yes"), ("Is_Rolled_Back", "Failed_Rollback", "No")]

    # wait, verify, three times at most: the overlay needs up to a few minutes after a push
    waits = (75, 60, 90)
    routes.append(("Verifying", "Wait_1"))
    for n, seconds in enumerate(waits, 1):
        last = n == len(waits)
        not_yet = "Failed_Verify" if last else f"Wait_{n + 1}"
        steps += [
            (f"Wait_{n}", "Wait", "the overlay comes up", wait(seconds)),
            (f"Verify_{n}", "Connectors", "one login, reads only", op("verify", "Verify", site)),
            (f"Proven_{n}_Check", "Decision", "", B.decision(f"vars.steps.Verify_{n}.data.proven", f"Proven_{n}", not_yet)),
            (f"Proven_{n}", "UpdateRecord", "every mark read back from the device", update({
                "status": S["Proven"], "verdict": data(f"Verify_{n}", "verdict"), "evidence": data(f"Verify_{n}", "evidence_text"),
                "runLog": log("Render", "Check", "Push", *[f"Verify_{i}" for i in range(1, n + 1)])})),
        ]
        routes += [(f"Wait_{n}", f"Verify_{n}"), (f"Verify_{n}", f"Proven_{n}_Check"),
                   (f"Proven_{n}_Check", f"Proven_{n}", "Yes"), (f"Proven_{n}_Check", not_yet, "No")]
    steps.append(("Failed_Verify", "UpdateRecord", "pushed, but not proven within the time: a person must look", update({
        "status": S["Failed"], "verdict": data(f"Verify_{len(waits)}", "verdict") + " The push is on the device; restoring snapshot revision "
                                         + data("Push", "snapshot_revision") + " undoes it.",
        "evidence": data(f"Verify_{len(waits)}", "evidence_text"),
        "runLog": log("Render", "Check", "Push", *[f"Verify_{i}" for i in range(1, len(waits) + 1)])})))
    return B.Definition(
        collection=(COLLECTION, "SD-WAN 7.6.8 provisioning: one site record, the whole run. Built from fortinet-mssp-automation.",
                    ["fortinet-mssp-automation", "sdwan-7-6-8"]),
        workflow=(WORKFLOW, "Starts when an SD-WAN site record is created. Renders the site with the lab's templates; for "
                            "action Provision it checks the device, pushes with a snapshot, verifies by reading back, and "
                            "restores the snapshot when the push stops. Undo: restore the record's snapshot revision.",
                  ["fortinet-mssp-automation", "sdwan-7-6-8", "api-built"]),
        active=True, steps=steps, routes=routes, out_file=str(OUT))


def remove():
    hits = [w for w in (api("GET", f"/api/3/workflows?name={requests.utils.quote(WORKFLOW)}", quiet=True) or {})
            .get("hydra:member", []) if w.get("name") == WORKFLOW]
    for w in hits:
        r = api("DELETE", w["@id"], quiet=True)
        print(f"playbook '{WORKFLOW}' removed: {r if r else 'ok'}")
    if not hits:
        print("playbook: not on the box")
    if OUT.exists():
        OUT.unlink()
        print(f"{OUT.name} removed")


if __name__ == "__main__":
    if "--remove" in sys.argv:
        remove()
    else:
        dry = "--dry-run" in sys.argv
        d = definition(dry)
        B._check(d)
        if dry:
            print(f"{len(d.steps)} steps, {len(d.routes)} routes")
            for a, b, *label in d.routes:
                print(f"  {a} -> {b}" + (f"  [{label[0]}]" if label else ""))
        else:
            B.build(d)
