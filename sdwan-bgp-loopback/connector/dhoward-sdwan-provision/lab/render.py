#!/usr/bin/env python3
"""Render hub/spoke FortiOS configs. Every value comes through the variable schema
(schema/variables.yaml, sdwan_schema.py): validated, defaulted, derived, then rendered.

From the lab's Terraform inventory (stages are named, as the lab has always done):

    python render.py --device hub-1   --stages AB
    python render.py --device spoke-1 --stages AB --hubs hub-1        # stage A+B against hub-1 only
    python render.py --device spoke-1 --stages AB --hubs hub-2        # "stage C": layer hub-2 on
    python render.py --device spoke-1 --stages D                      # steering (review first)
    python render.py --device spoke-2 --stages ABDEFG                 # a whole spoke in one file
    python render.py --device hub-1   --stages H                      # optional: health check + rule per spoke
    python render.py --device hub-1   --stages K                      # re-key (PSK rotation)
    python render.py --device hub-1   --stages R                      # read-only login for demos
    python render.py --device hub-1   --stages Y                      # EMS Cloud connector (hub only)
    python render.py --device hub-1   --stages Z                      # ZTNA application gateway (hub only, push once)
    python render.py --device hub-1   --stages X                      # ZTNA destinations (hub only, re-pushable)

From tenant and site files (what a form or a FortiSOAR record produces; the stages follow from the
role and the site's module switches unless --stages names them):

    python render.py --tenant golden/tenant.yaml --sites golden/sites --device spoke-2

Inputs:  ../terraform/inventory.local.json  (terraform output -json inventory > that file)
         ./secrets.local.yaml               (psk: ...; admin_password: ...; readonly_password: ...; ztna_password: ...;
                                             optional ems_connector_name: ...)  — gitignored
Output:  ./rendered/<device>.<stages>[.<hubs>].conf                     — gitignored (has the PSK)

Before pushing anything rendered after a change here, in the schema or in a template:
    python check_golden.py
"""
from __future__ import annotations

import argparse
import ipaddress
import json
from pathlib import Path

import jinja2
import yaml

import sdwan_schema as S

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
INVENTORY = REPO / "terraform" / "inventory.local.json"
SECRETS = HERE / "secrets.local.yaml"
TEMPLATES = HERE / "templates"
RENDERED = HERE / "rendered"


def net(cidr: str) -> dict:
    n = ipaddress.ip_network(cidr, strict=False)
    return {"cidr": str(n), "net": str(n.network_address), "mask": str(n.netmask), "prefixlen": n.prefixlen}


def ztna_destinations(inv: dict, params: dict, device: str, hub: dict, spokes: list[dict]) -> dict:
    """Stage X: what this hub publishes. `local` = the web server on the hub's own LAN (no IP pool);
    `remote` = per spoke, the FortiGate's LAN address and the web server behind it (IP pool).
    Real-server ids are fixed per site (hub 1; spoke site_id*10 + 1 / + 2), so adding a spoke never
    renumbers the others. Also used by skills/ztna-access-proxy/tools/ems_ztna_csv.py."""
    clients = inv.get("test_clients", {})
    site_port, admin_sport = params["ztna_site_port"], params["admin_sport"]

    def client_ip(site: str) -> str:
        return next((c["ip"] for c in clients.values() if c.get("site") == site), "")

    def tag(key: str) -> str:
        return key.upper().replace("-", "")

    local = None
    if client_ip(device):
        local = {"id": 1, "name": "ZTNA-HUB-SITE", "ip": client_ip(device), "ports": str(site_port),
                 "site": device, "kind": "site",
                 "comment": f"Web server on the {device} LAN (HTTPS {site_port})"}
    remote = []
    for sp in spokes:
        remote.append({"id": sp["site_id"] * 10 + 1, "name": f"ZTNA-{tag(sp['key'])}-LAN-IP", "ip": sp["lan"]["ip"],
                       "ports": f"22 {admin_sport}", "site": sp["key"], "kind": "fgt",
                       "comment": f"{sp['key']} FortiGate LAN address (SSH, GUI) across SD-WAN"})
        if client_ip(sp["key"]):
            remote.append({"id": sp["site_id"] * 10 + 2, "name": f"ZTNA-{tag(sp['key'])}-SITE",
                           "ip": client_ip(sp["key"]), "ports": str(site_port), "site": sp["key"], "kind": "site",
                           "comment": f"Web server behind {sp['key']} (HTTPS {site_port}) across SD-WAN"})
    lan = ipaddress.ip_network(hub["lan"]["cidr"], strict=False)
    return {"local": local, "remote": remote,
            "remote_names": " ".join(f'"{d["name"]}"' for d in remote),
            "pool_name": f"ZTNA-SRC-{tag(device)}", "pool_ip": str(lan.network_address + params["ztna_pool_host"])}


def build_context(inv: dict, params: dict, secrets: dict, device: str, stages: str,
                  hub_keys: list[str] | None) -> tuple[str, dict]:
    """The template name and the dictionary the template sees. `inv` and `params` come from
    sdwan_schema.to_inventory() and sdwan_schema.params(): nothing here has a value of its own."""
    hubs_all = []
    for key, h in sorted(inv["hubs"].items(), key=lambda kv: kv[1]["hub_id"]):
        hh = dict(h)
        hh["key"] = key
        if "lan" in h:                      # a hub known only from the tenant's list has no site data
            hh["lan"] = {**h["lan"], **net(h["lan"]["cidr"])}
        hubs_all.append(hh)

    def with_priority(t: dict) -> dict:
        # `index` is the region-wide transport index (the tenant's catalog). It drives the IPsec
        # network-id and SD-WAN member id (hub_id*10 + index) and the route priority the hubs use
        # toward a spoke over this transport (lower wins; +100 while the overlay is out of SLA).
        return {**t, "prio_in": t["index"] * 10, "prio_out": 100 + t["index"] * 10}

    ctx = {
        "stages": list(stages),
        "as_number": inv["as_number"],
        "loopback_summary": net(inv["loopback_summary"]),
        "spoke_loopback_range": net(inv["spoke_loopback_range"]),
        "hub_hc_loopback": inv["hub_hc_loopback"],
        "proposal": params["proposal"],
        "dhgrp": params["dhgrp"],
        "remote_probe_timeout": params["remote_probe_timeout"],
        "hub_hc_failtime": params["hub_hc_failtime"],
        "hub_hc_recoverytime": params["hub_hc_recoverytime"],
        "hub_priority_out_sla": params["hub_priority_out_sla"],
        "spoke_hc_failtime": params["spoke_hc_failtime"],
        "spoke_hc_recoverytime": params["spoke_hc_recoverytime"],
        "hub_dpd_retryinterval": params["hub_dpd_retryinterval"],
        "hub_dpd_retrycount": params["hub_dpd_retrycount"],
        "psk": secrets["psk"],
        "readonly_user": params["readonly_user"],
        "readonly_password": secrets.get("readonly_password", ""),
        "ztna_user": params["ztna_user"],
        "ztna_password": secrets.get("ztna_password", ""),
        "ztna_port": params["ztna_port"],
        "admin_sport": params["admin_sport"],
        # the lab keeps a local override for the connector name beside its secrets (it is not one)
        "ems_connector_name": secrets.get("ems_connector_name") or params["ems_connector_name"],
        "all_hubs": hubs_all,
        "spoke_lan_summaries": [net(c) for c in inv["spoke_lan_summaries"]],
    }

    if device in inv["hubs"]:
        ctx["hub"] = next(h for h in hubs_all if h["key"] == device)
        if "lan" not in ctx["hub"]:
            raise S.InputError(f"hub {device} has no site values (hostname, WAN, LAN): give its site file")
        ctx["transports"] = [with_priority(t) for t in inv["transports"]]  # a hub terminates every transport
        # stage H: one health check + rule per spoke, over the transports that spoke really has
        ctx["spokes"] = []
        for key, sp in sorted(inv["spokes"].items(), key=lambda kv: kv[1]["site_id"]):
            vlans = [{**v, **net(v["cidr"])} for v in sp.get("vlans", [])]
            # every subnet of the spoke, as the address objects the hub's rule for that spoke names
            dst = " ".join(f'"SPOKE{sp["site_id"]}_{n}"' for n in ["LAN"] + [v["name"] for v in vlans])
            ctx["spokes"].append({**sp, "key": key, "lan": {**sp["lan"], **net(sp["lan"]["cidr"])},
                                  "vlans": vlans, "dst_addresses": dst})
        ctx["ztna"] = ztna_destinations(inv, params, device, ctx["hub"], ctx["spokes"])
        return "hub.conf.j2", ctx
    if device in inv["spokes"]:
        sp = dict(inv["spokes"][device])
        sp["key"] = device
        sp["lan"] = {**sp["lan"], **net(sp["lan"]["cidr"])}
        sp["vlans"] = [{**v, **net(v["cidr"])} for v in sp.get("vlans", [])]
        # the LAN side: the interfaces of the zone and the members of the site's address group
        ctx["lan_zone_interfaces"] = " ".join(f'"{n}"' for n in [sp["lan"]["port"]] + [v["name"] for v in sp["vlans"]])
        ctx["site_lan_addresses"] = " ".join(f'"{sp["hostname"]}-{n}"' for n in ["LAN"] + [v["name"] for v in sp["vlans"]])
        transports = [with_priority(t) for t in sp["transports"]]  # this spoke's transports, in port order
        ctx["spoke"] = sp
        ctx["transports"] = transports
        selected = hub_keys or [h["key"] for h in hubs_all]
        ctx["hubs"] = [h for h in hubs_all if h["key"] in selected]
        if len(ctx["hubs"]) != len(selected):
            raise S.InputError(f"unknown hub in --hubs {selected}")
        # SD-WAN member ids: overlay = hub_id*10 + transport index, underlay = transport index
        ctx["overlay_members_by_hub"] = " ".join(
            str(h["hub_id"] * 10 + t["index"]) for h in ctx["hubs"] for t in transports)
        # preference order for the private rule: best transport first (both hubs), then the next transport
        ctx["overlay_members_by_transport"] = " ".join(
            str(h["hub_id"] * 10 + t["index"]) for t in transports for h in ctx["hubs"])
        ctx["underlay_members"] = " ".join(str(t["index"]) for t in transports)
        return "spoke.conf.j2", ctx
    raise S.InputError(f"unknown device {device}; the inputs have {list(inv['hubs'])} + {list(inv['spokes'])}")


def normalise_stages(stages: str) -> str:
    return "".join(sorted(set(stages.upper())))


def context_for(tenant_data: dict, sites_data: list[dict], secrets: dict, device: str,
                stages: str | None = None, hub_keys: list[str] | None = None,
                schema: dict | None = None) -> tuple[str, dict, str]:
    """The whole pipeline up to the template: validate, default, derive, guard, build the context.
    Returns (template name, context, stage letters). `stages` None = what the site's role and module
    switches say."""
    schema = schema or S.load_schema()
    tenant = S.load_tenant(schema, tenant_data)
    sites = [S.load_site(schema, tenant, d) for d in sites_data]
    S.check_fleet(schema, tenant, sites)
    site = next((s for s in sites if s["key"] == device), None)
    if site is None:
        raise S.InputError(f"unknown device {device}; the inputs have sites {[s['key'] for s in sites]}")
    stages = normalise_stages(stages) if stages else S.stages_for(schema, site)
    S.check_stages(schema, site, stages, secrets)
    inv = S.to_inventory(schema, tenant, sites)
    tmpl_name, ctx = build_context(inv, S.params(schema, tenant), secrets, device, stages, hub_keys)
    return tmpl_name, ctx, stages


def _render(tmpl_name: str, ctx: dict) -> str:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATES)),
        trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True,
        undefined=jinja2.StrictUndefined,
    )
    return env.get_template(tmpl_name).render(**ctx)


def render_site(tenant_data: dict, sites_data: list[dict], secrets: dict, device: str,
                stages: str | None = None, hub_keys: list[str] | None = None) -> str:
    """The rendered FortiOS text for one device, from tenant and site values. This is the call a form,
    a FortiSOAR connector and the golden check make."""
    tmpl_name, ctx, _ = context_for(tenant_data, sites_data, secrets, device, stages, hub_keys)
    return _render(tmpl_name, ctx)


def context_from_inventory(inv: dict, secrets: dict, device: str, stages: str,
                           hub_keys: list[str] | None = None) -> tuple[str, dict]:
    """The same pipeline, fed from a Terraform inventory. Stages must be named: an inventory carries
    no module switches."""
    schema = S.load_schema()
    tenant_data, sites_data = S.from_inventory(schema, inv)
    tenant = S.load_tenant(schema, tenant_data)
    S.check_inventory(inv, tenant, [S.load_site(schema, tenant, d) for d in sites_data])
    tmpl_name, ctx, _ = context_for(tenant_data, sites_data, secrets, device, stages, hub_keys, schema)
    return tmpl_name, ctx


def render_config(inv: dict, secrets: dict, device: str, stages: str, hub_keys: list[str] | None = None) -> str:
    """The rendered FortiOS text for one device and stage set, from a Terraform inventory."""
    return _render(*context_from_inventory(inv, secrets, device, stages, hub_keys))


def load_sites(path: Path, tenant_data: dict | None = None) -> list[dict]:
    """Site values: a folder of *.yaml (one site each), one YAML file, or one CSV file with a row
    per site (sites_csv.py; its circuit columns come from the tenant's transport catalog)."""
    if path.suffix.lower() == ".csv":
        import sites_csv
        return sites_csv.read_sites(S.load_schema(), tenant_data, path)
    files = sorted(path.glob("*.yaml")) if path.is_dir() else [path]
    if not files:
        raise S.InputError(f"no site files in {path}")
    return [yaml.safe_load(f.read_text(encoding="utf-8")) for f in files]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", required=True)
    ap.add_argument("--stages", help="letters, e.g. A, AB, D. Required with a Terraform inventory; with "
                                     "--tenant the default is the site's role and module switches")
    ap.add_argument("--hubs", nargs="*", help="spoke only: which hubs to render overlays/neighbors for")
    ap.add_argument("--print", action="store_true", help="print the rendered config (PSK masked)")
    ap.add_argument("--inventory", type=Path, default=INVENTORY, help="inventory file (default: the Terraform output)")
    ap.add_argument("--tenant", type=Path, help="tenant values file; with --sites it replaces the inventory")
    ap.add_argument("--sites", type=Path, help="site values: a folder of *.yaml, one YAML file, or one CSV file")
    ap.add_argument("--secrets", type=Path, default=SECRETS, help="secrets file (default: secrets.local.yaml)")
    ap.add_argument("--out-dir", type=Path, default=RENDERED, help="where to write the rendered file")
    args = ap.parse_args()

    secrets = yaml.safe_load(args.secrets.read_text(encoding="utf-8"))
    try:
        if args.tenant or args.sites:
            if not (args.tenant and args.sites):
                raise S.InputError("--tenant and --sites go together")
            tenant_data = yaml.safe_load(args.tenant.read_text(encoding="utf-8"))
            tmpl_name, ctx, stages = context_for(tenant_data, load_sites(args.sites, tenant_data), secrets, args.device,
                                                 args.stages, args.hubs)
        else:
            if not args.stages:
                raise S.InputError("--stages is required with a Terraform inventory: it carries no module switches")
            stages = normalise_stages(args.stages)
            inv = json.loads(args.inventory.read_text(encoding="utf-8"))
            tmpl_name, ctx = context_from_inventory(inv, secrets, args.device, stages, args.hubs)
        text = _render(tmpl_name, ctx)
    except S.InputError as e:
        raise SystemExit(f"refused: {e}")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    suffix = f".{'-'.join(args.hubs)}" if args.hubs else ""
    out = args.out_dir / f"{args.device}.{stages}{suffix}.conf"
    out.write_text(text, newline="\n", encoding="utf-8")
    try:
        shown_path = out.resolve().relative_to(REPO)
    except ValueError:
        shown_path = out
    print(f"rendered {shown_path}  ({len(text.splitlines())} lines)")
    if args.print:
        shown = text.replace(secrets["psk"], "***")
        if secrets.get("readonly_password"):
            shown = shown.replace(secrets["readonly_password"], "***")
        if secrets.get("ztna_password"):
            shown = shown.replace(secrets["ztna_password"], "***")
        print(shown)


if __name__ == "__main__":
    main()
