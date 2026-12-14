#!/usr/bin/env python3
"""Build a FortiSOAR workflow by API from a definition: the boilerplate the lab wrote four times, once.

Copy beside fsr.py (`scripts/build_lib.py`) and write your build script as a definition only:

    from build_lib import *
    FGT = conn("fortigate-firewall", "5.4.0", "<config id you read>", "Fortinet FortiGate")   # read on the box, never typed from memory
    d = Definition(
        collection=("LAB - C2 Response", "what this collection is for", ["lab", "api-built"]),
        workflow=("LAB > Unblock destination", "what it does, undo named", ["lab", "api-built", "undo"]),
        active=True,
        steps=[
            ("Start", "Manual", "one alert", manual_trigger("LAB > Unblock destination", "Unblock")),
            ("Resolve_Record", "SetVariable", "IRI from MCP string / GUI object / record event", resolve_record_args()),
            ("Read_Before", "Connectors", "read first", connector_step(FGT, "get_address_groups", "Get Address Groups", {...})),
            ("Is_Member", "Decision", "", decision("vars.ip in (...)", "Act", "Nothing_To_Do")),
            ("Act", "Connectors", "", connector_step(FGT, "unblock_ip", "Unblock IP Address", {...})),
            ("Nothing_To_Do", "InsertData", "", comment_step("<p>...</p>")),
        ],
        routes=[("Start", "Resolve_Record"), ("Resolve_Record", "Read_Before"), ("Read_Before", "Is_Member"),
                ("Is_Member", "Act", "Yes"), ("Is_Member", "Nothing_To_Do", "No")],
        out_file="workflows/<area>/<case>/built-undo.json")
    build(d, dry_run="--dry-run" in sys.argv)

What `build` does, in order: find-or-create the collection; POST the
workflow with `steps: []`; POST every step (uuid chosen here, coordinates as strings); POST every route (label = the
Decision option text); PUT `steps`, `routes`, `triggerStep`, `isActive` on the workflow; GET it back with
`$relationships=true` and compare counts; write the built json; exit 2 on a mismatch. `--dry-run` prints every write.
Step kinds are resolved by NAME against `/api/3/workflow_step_types` on the box at build time (aliases: Manual,
OnCreate, OnUpdate, SetVariable, Decision, Connectors, UpdateRecord, InsertData, FindRecords, Approval, ManualInput,
CodeSnippet, Utilities, ReferencePlaybook, Wait; see STEP_TYPE_ALIASES, or pass the box's own name); nothing here is
specific to one box. The `oncreate_trigger` shape is a skeleton: copy `fieldbasedtrigger` from a live On-Create
workflow on the box.
Picklist IRIs come from `fsr.picklist("<List Name>", "<Item>")`, read live, never typed.
"""
import json, sys, uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import requests
from fsr import api, picklist  # noqa: F401  (re-exported for build scripts)

__all__ = ["Definition", "conn", "manual_trigger", "oncreate_trigger", "cond", "group", "prove_filter", "resolve_record_args", "set_variable",
           "connector_step", "comment_step", "update_record", "decision", "build", "set_active", "read_back", "picklist", "api"]

# step type names on the box -> the names you use in a definition (both accepted)
STEP_TYPE_ALIASES = {   # alias you write -> `name` in /api/3/workflow_step_types (read on 8.0.0; the box's list wins)
    "Manual": "cybersponse.action", "OnCreate": "cybersponse.post_create", "OnUpdate": "cybersponse.post_update",
    "Referenced": "action.reference.block", "APITrigger": "cybersponse.api_call",
    "SetVariable": "SetVariable", "Decision": "Decision", "Connectors": "Connectors", "UpdateRecord": "UpdateRecord",
    "InsertData": "InsertData", "FindRecords": "FindRecords", "Approval": "Approval", "ManualInput": "ManualInput",
    "ApprovalManualInput": "ApprovalManualInput", "CodeSnippet": "CodeSnippet", "Utilities": "CyopsUtilites",
    "ReferencePlaybook": "WorkflowReference", "Wait": "Delay", "APICall": "APICall", "SetPlaybookResult": "SetPlaybookResult",
    "ManualTask": "ManualTask", "ManualDecision": "ManualDecision", "SendEmail": "SendEmail",
}
TRIGGER_KINDS = {"Manual", "OnCreate", "OnUpdate", "Referenced", "APITrigger"}

# The record arrives three ways: an IRI string from the MCP door, an object from the GUI,
# recordMetaData from a record trigger. This expression resolves all three to the IRI.
IRI_EXPR = ("(vars.input.params.recordMetaData['@id'] if (vars.input.params.recordMetaData is defined and vars.input.params.recordMetaData) "
            "else (vars.input.records[0] if (vars.input.records[0] is string) else vars.input.records[0]['@id']))")
# sourcedata is a dict on some records and a JSON string on others
SD_EXPR = "(vars.record_sourcedata if (vars.record_sourcedata is mapping) else (vars.record_sourcedata | from_json))"


def conn(connector, version, config_id, name):
    """One connector configuration you READ on the box: `connector` and `version` from the connector list,
    `config_id` from its detail, `name` is the label shown on the step."""
    return {"connector": connector, "version": version, "config": config_id, "name": name}


def manual_trigger(title, button_text, resources=("alerts",)):
    """Start step for a manual workflow on one record. The `route` uuid is required."""
    return {"route": str(uuid.uuid4()), "title": title, "resources": list(resources), "inputVariables": [],
            "step_variables": {"input": {"records": "{{vars.input.records}}"}},
            "executeButtonText": button_text, "noRecordExecution": False, "singleRecordExecution": True}


DISPLAY_TEXT_FIELDS = {"name", "description", "subject", "title"}


def cond(field, operator, value):
    """One filter clause. Operators seen on this build: eq, neq, like, gte, lte, in. Match structured fields
    (`source`, `sourcedata like %token%`), not display text. Dotted JSON paths return nothing."""
    return {"type": "primitive", "field": field, "operator": operator, "_operator": operator, "value": value}


def group(logic, *clauses):
    """A nested filter group: `group("OR", cond("sourcedata", "like", "%cnc_detected%"), cond("name", "like", "%C&C%"))`.
    Groups nest inside `fieldbasedtrigger["filters"]`, replay through the query API the same way, and the engine fires
    on them (proven live 2026-11-02 on a trigger patched to exactly this shape). A primitive carries `type: primitive`
    and `_operator` beside `operator`; copy the surrounding trigger arguments (`__triggerLimit`, `triggerOnReplicate`,
    `triggerOnSource`, `resources`) from a live On-Create workflow."""
    return {"logic": logic, "filters": list(clauses)}


def _filter_fields(f, out=None):
    out = set() if out is None else out
    if isinstance(f, dict):
        if "field" in f:
            out.add(f["field"])
        for x in f.get("filters", []):
            _filter_fields(x, out)
    elif isinstance(f, list):
        for x in f:
            _filter_fields(x, out)
    return out


def prove_filter(module, filters, days=7, show=5):
    """Replay a trigger filter as a record query: how many `module` records of the last `days` days would it have
    fired on? Returns (count, [(id, name), ...]). Zero on a live source means a dead trigger."""
    since = (datetime.now(timezone.utc) - __import__("datetime").timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    inner = filters if isinstance(filters, dict) and "filters" in filters else {"logic": "AND", "filters": list(filters or [])}
    body = {"logic": "AND", "filters": [{k: inner[k] for k in ("logic", "filters")}, cond("createDate", "gte", since)]}
    r = api("POST", f"/api/query/{module}?$limit={show}", body, quiet=True)
    if "_text" in r:
        return None, [str(r.get("_text"))[:200]]
    return r.get("hydra:totalItems", 0), [(m.get("id"), m.get("name")) for m in r.get("hydra:member", [])]


def oncreate_trigger(title, resource="alerts", filters=None):
    """Start step for a record trigger (built INACTIVE, switched on by a human). `filters` is the record-filter
    object: `{"sort": [], "limit": 30, "logic": "AND", "filters": [cond(...), group("OR", ...)]}`, or one copied
    from a live On-Create workflow on the box. Replay it with `prove_filter` before arming."""
    return {"route": str(uuid.uuid4()), "title": title, "resources": resource, "inputVariables": [],
            "step_variables": {"input": {"records": "{{vars.input.records}}"}},
            "resource": resource, "fieldbasedtrigger": filters or {"sort": [], "limit": 30, "logic": "AND", "filters": []},
            "executeButtonText": "", "noRecordExecution": False, "singleRecordExecution": False}


def resolve_record_args(extra=None):
    """SetVariable arguments that resolve the record: `record_iri`, `record_sourcedata`, plus any `{var: '{{ (IRI|fromIRI).field }}'}`."""
    args = {"record_iri": "{{ " + IRI_EXPR + " }}",
            "record_sourcedata": "{{ (" + IRI_EXPR + " | fromIRI).sourcedata }}"}
    args.update(extra or {})
    return args


def set_variable(**vars_):
    """SetVariable step: `set_variable(c2_ip="{{ " + SD_EXPR + ".dstepip }}")`. Keep logic out of Jinja."""
    return dict(vars_)


def connector_step(c, operation, operation_title, params):
    """Connectors step. `operation` is the op name from `operations[]`, `operation_title` its title, `params` the
    parameter NAMES from that op's metadata (selects take the UI label text)."""
    return {"name": c["name"], "connector": c["connector"], "version": c["version"], "config": c["config"],
            "operation": operation, "operationTitle": operation_title, "params": params,
            "pickFromTenant": False, "step_variables": []}


def comment_step(content_html, comment_type_iri, record_var="record_iri", module="alerts", important=True):
    """InsertData step that writes a comment on the record. `comment_type_iri` = picklist("Comment Type", "Comment")."""
    return {"resource": {"type": comment_type_iri, module: "['{{vars." + record_var + "}}']", "people": [],
                         "isImportant": important, "peopleUpdated": False, "content": content_html},
            "_showJson": False, "operation": "Overwrite", "collection": "/api/3/comments", "__recommend": [],
            "fieldOperation": {"recordTags": "Overwrite"}, "step_variables": []}


def update_record(fields, record_var="record_iri", module="alerts"):
    """UpdateRecord step on the record. Picklist fields take IRIs."""
    return {"resource": dict(fields), "_showJson": False, "operation": "Overwrite", "collection": "{{vars." + record_var + "}}",
            "__recommend": [], "collectionType": f"/api/3/{module}", "fieldOperation": {"recordTags": "Overwrite"}, "step_variables": []}


def decision(condition, yes_step, no_step, yes="Yes", no="No"):
    """Decision step. `condition` must RENDER a boolean, so it is wrapped in `True if (...) else False`.
    The routes out of this step must carry labels equal to the option text (`yes` / `no`); `build` checks that."""
    return {"conditions": [{"option": yes, "step_name": yes_step, "condition": "{{ True if (" + condition + ") else False }}"},
                           {"option": no, "default": True, "step_name": no_step}]}


@dataclass
class Definition:
    collection: tuple            # (name, description, tags)
    workflow: tuple              # (name, description, tags)
    steps: list                  # [(name, kind, description, arguments)]
    routes: list                 # [(from, to) or (from, to, label)]
    active: bool = True
    out_file: str = ""
    priority_iri: str = ""       # picklist("WorkflowPriority", "High") if you want one
    extra_workflow: dict = field(default_factory=dict)


def _step_types():
    """name -> IRI for every step type on the box (read once per build)."""
    types = {}
    for t in api("GET", "/api/3/workflow_step_types?$limit=100").get("hydra:member", []):
        types[t["name"]] = t["@id"]
    return types


def _check(d: Definition):
    names = [s[0] for s in d.steps]
    assert len(names) == len(set(names)), f"duplicate step names: {names}"
    assert names[0] == "Start" or d.steps[0][1] in TRIGGER_KINDS, "the first step must be the trigger"
    kinds = {s[0]: s[1] for s in d.steps}
    labelled = {}
    for r in d.routes:
        a, b, label = (r + (None,))[:3]
        assert a in names and b in names, f"route to an unknown step: {a} -> {b}"
        labelled.setdefault(a, set()).add(label)
    t_name, t_kind, _, t_args = d.steps[0]
    if t_kind in ("OnCreate", "OnUpdate"):
        fields = _filter_fields((t_args or {}).get("fieldbasedtrigger"))
        if not fields:
            print(f"WARNING {t_name}: record trigger with no filter fires on every record of the module")
        elif fields <= DISPLAY_TEXT_FIELDS:
            print(f"WARNING {t_name}: trigger matches on display text only {sorted(fields)}; it dies on the next rename. "
                  f"Add a structured clause (sourcedata like %token%) and replay with prove_filter")
    for name, kind, _, args in d.steps:
        if kind == "Decision":
            opts = {c["option"] for c in args["conditions"]}
            assert opts == {x for x in labelled.get(name, set()) if x}, \
                f"Decision {name}: options {sorted(opts)} but route labels {sorted(x or 'None' for x in labelled.get(name, set()))}"
            for c in args["conditions"]:
                assert c["step_name"] in names, f"Decision {name} points at unknown step {c['step_name']}"
    return names


def _bodies(d: Definition, types):
    names = _check(d)
    step_uuid = {n: str(uuid.uuid4()) for n in names}
    step_iri = {n: f"/api/3/workflow_steps/{u}" for n, u in step_uuid.items()}
    wf_uuid = str(uuid.uuid4())
    wf_iri = f"/api/3/workflows/{wf_uuid}"
    col_name, col_desc, col_tags = d.collection
    wf_name, wf_desc, wf_tags = d.workflow
    col_body = {"name": col_name, "description": col_desc, "visible": True, "image": None, "recordTags": list(col_tags)}
    wf_body = {"uuid": wf_uuid, "name": wf_name, "description": wf_desc, "collection": "<collection IRI>",
               "isActive": bool(d.active), "debug": False, "singleRecordExecution": True, "remoteExecutableFlag": False,
               "parameters": [], "synchronous": False, "recordTags": list(wf_tags), "steps": [], "routes": [], "triggerLimit": None}
    if d.priority_iri:
        wf_body["priority"] = d.priority_iri
    wf_body.update(d.extra_workflow)
    step_bodies = []
    for i, (n, kind, desc, args) in enumerate(d.steps):
        tname = STEP_TYPE_ALIASES.get(kind, kind)
        if tname not in types:
            sys.exit(f"step type {kind!r} ({tname}) is not on this box; names seen: {sorted(types)}")
        args = json.loads(json.dumps(args))                       # copy; fill Decision step IRIs
        if kind == "Decision":
            for c in args["conditions"]:
                c["step_iri"] = step_iri[c["step_name"]]
        step_bodies.append({"uuid": step_uuid[n], "name": n, "description": desc, "workflow": wf_iri, "stepType": types[tname],
                            "left": "420" if kind == "InsertData" else "20", "top": str(20 + 110 * i),   # strings
                            "status": None, "arguments": args})
    route_bodies = []
    for r in d.routes:
        a, b, label = (r + (None,))[:3]
        route_bodies.append({"uuid": str(uuid.uuid4()), "name": f"{a} -> {b}", "workflow": wf_iri,
                             "sourceStep": step_iri[a], "targetStep": step_iri[b], "label": label})
    relations = {"steps": [step_iri[n] for n in names], "routes": [f"/api/3/workflow_routes/{r['uuid']}" for r in route_bodies],
                 "triggerStep": step_iri[names[0]], "isActive": bool(d.active)}
    return col_body, wf_body, step_bodies, route_bodies, relations, step_uuid, wf_iri


def _find_collection(name):
    got = api("GET", f"/api/3/workflow_collections?name={requests.utils.quote(name)}")
    m = [c for c in got.get("hydra:member", []) if c.get("name") == name]
    return m[0]["@id"] if m else None


def read_back(wf_iri, want_steps, want_routes, trigger_iri, want_active):
    """GET ?$relationships=true and compare. Returns (ok, summary dict). This is the proof of a build; a 201 is not."""
    back = api("GET", f"{wf_iri}?$relationships=true")
    ts = back.get("triggerStep")
    ts = ts.get("@id") if isinstance(ts, dict) else ts
    got = {"steps": len(back.get("steps", [])), "routes": len(back.get("routes", [])), "trigger_ok": ts == trigger_iri,
           "isActive": back.get("isActive")}
    ok = got["steps"] == want_steps and got["routes"] == want_routes and got["trigger_ok"] and bool(got["isActive"]) == bool(want_active)
    return ok, got


def build(d: Definition, dry_run=False):
    """Final shape in one run. Refuses to run twice (the built json exists). Exits 2 on a read-back mismatch."""
    out = Path(d.out_file) if d.out_file else None
    if out and out.exists() and not dry_run:
        sys.exit(f"{out} exists: already built. Patch in a separate script, or pass a new name and delete the file deliberately.")
    types = _step_types() if not dry_run else {v: f"/api/3/workflow_step_types/<{k}>" for k, v in STEP_TYPE_ALIASES.items()}
    col_body, wf_body, step_bodies, route_bodies, relations, step_uuid, wf_iri = _bodies(d, types)
    col_iri = None if dry_run else _find_collection(col_body["name"])
    writes = ([] if col_iri else [("POST", "/api/3/workflow_collections", col_body)]) + [("POST", "/api/3/workflows", wf_body)] + \
             [("POST", "/api/3/workflow_steps", b) for b in step_bodies] + [("POST", "/api/3/workflow_routes", b) for b in route_bodies] + \
             [("PUT", wf_iri, relations)]
    if dry_run:
        print(f"DRY RUN: {len(writes)} writes; workflow {wf_body['name']!r} in collection {col_body['name']!r}; "
              f"{len(step_bodies)} steps, {len(route_bodies)} routes, isActive={d.active}")
        for m, p, b in writes:
            print(f"\n{m} {p}\n{json.dumps(b, indent=1)[:2500]}")
        return None
    print(f"Building {wf_body['name']!r}: {len(writes)} writes")
    if not col_iri:
        col_iri = api("POST", "/api/3/workflow_collections", col_body)["@id"]
        print("  collection created", col_iri)
    else:
        print("  collection exists", col_iri)
    wf_body["collection"] = col_iri
    w = api("POST", "/api/3/workflows", wf_body)
    assert w.get("uuid") == wf_body["uuid"], w
    print("  workflow", wf_iri)
    for b in step_bodies:
        s = api("POST", "/api/3/workflow_steps", b)
        assert s.get("uuid") == b["uuid"], s
    print(f"  {len(step_bodies)} steps")
    for b in route_bodies:
        r = api("POST", "/api/3/workflow_routes", b)
        assert r.get("uuid") == b["uuid"], r
    print(f"  {len(route_bodies)} routes")
    api("PUT", wf_iri, relations)
    print("  relations PUT")
    ok, got = read_back(wf_iri, len(step_bodies), len(route_bodies), relations["triggerStep"], d.active)
    print(f"  read-back: steps {got['steps']}/{len(step_bodies)} routes {got['routes']}/{len(route_bodies)} "
          f"trigger_ok={got['trigger_ok']} isActive={got['isActive']} -> {'OK' if ok else 'MISMATCH'}")
    built = {"name": wf_body["name"], "workflow_uuid": wf_body["uuid"], "workflow_iri": wf_iri, "collection_iri": col_iri,
             "isActive": d.active, "steps": step_uuid, "routes": {r["name"]: r["uuid"] for r in route_bodies},
             "relations": relations, "read_back": got, "built_utc": datetime.now(timezone.utc).isoformat()}
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(built, indent=1), encoding="utf-8")
        print("  wrote", out)
    if not ok:
        sys.exit(2)
    return built


def set_active(wf_iri, active):
    """Arm or disarm a workflow. A PUT on the workflow REPLACES its steps and routes relations: anything left out is
    DELETED on the box, so this re-sends both lists read from the box and verifies the result.
    One CHANGES row per call."""
    back = api("GET", f"{wf_iri}?$relationships=true")
    steps = [s["@id"] if isinstance(s, dict) else s for s in back.get("steps", [])]
    routes = [r["@id"] if isinstance(r, dict) else r for r in back.get("routes", [])]
    ts = back.get("triggerStep")
    ts = ts.get("@id") if isinstance(ts, dict) else ts
    api("PUT", wf_iri, {"steps": steps, "routes": routes, "triggerStep": ts, "isActive": bool(active)})
    ok, got = read_back(wf_iri, len(steps), len(routes), ts, active)
    print(f"  {wf_iri} isActive={got['isActive']} steps {got['steps']} routes {got['routes']} -> {'OK' if ok else 'MISMATCH'}")
    if not ok:
        sys.exit(2)
    return got
