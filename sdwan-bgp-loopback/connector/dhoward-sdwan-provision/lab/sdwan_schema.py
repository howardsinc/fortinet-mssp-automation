#!/usr/bin/env python3
"""The variable schema (schema/variables.yaml) as code: validate inputs, apply defaults, compute the
derived values, and hand render.py the data it renders from.

One pipeline for every source of values:

    tenant values + site values --load_tenant / load_site--> validated, defaults applied, derived
                                 --check_fleet-------------> cross-site guards
                                 --to_inventory / params---> what render.build_context() consumes

A Terraform inventory (the lab) enters the same pipeline through from_inventory(). A FortiSOAR
record or any other form enters it as plain tenant and site dictionaries. Nothing here knows
FortiOS syntax: that is the templates' job.

Every guard raises InputError with a message a person can act on. Nothing is guessed.
"""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SCHEMA_FILE = HERE / "schema" / "variables.yaml"


class InputError(ValueError):
    """An input the schema refuses. The message names the file or site, the key and the reason."""


def load_schema(path: Path = SCHEMA_FILE) -> dict:
    schema = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    letters = [m["stage"] for m in schema["modules"] + schema.get("actions", [])]
    if len(set(letters)) != len(letters):
        raise InputError("schema: two modules share a stage letter")
    return schema


# ---- single values ------------------------------------------------------------------------------

def _check(kind: str, value, spec: dict, where: str):
    """Validate one value against its schema entry; return it in the form the pipeline uses."""
    def bad(why: str):
        raise InputError(f"{where}: {why} (got {value!r})")

    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            bad("must be a whole number")
        if "min" in spec and value < spec["min"]:
            bad(f"must be at least {spec['min']}")
        if "max" in spec and value > spec["max"]:
            bad(f"must be at most {spec['max']}")
        return value
    if kind in ("string", "secret"):
        if not isinstance(value, str) or not value:
            bad("must be non-empty text")
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            bad(f"must match {spec['pattern']}")
        return value
    if kind == "interface":
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", value):
            bad("must be an interface name of 1 to 15 characters")
        return value
    if kind == "enum":
        if value not in spec["values"]:
            bad(f"must be one of {spec['values']}")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            bad("must be true or false")
        return value
    if kind == "ipv4":
        try:
            return str(ipaddress.IPv4Address(str(value)))
        except ValueError:
            bad("must be an IPv4 address")
    if kind == "netmask":
        try:
            ipaddress.IPv4Network(f"0.0.0.0/{value}")
            return str(value)
        except ValueError:
            bad("must be an IPv4 netmask")
    if kind == "cidr":
        try:
            return str(ipaddress.IPv4Network(str(value), strict=True))
        except ValueError:
            bad("must be a network in CIDR form with no host bits set")
    if kind == "cidr_list":
        if not isinstance(value, list) or not value:
            bad("must be a list of networks")
        if "min_items" in spec and len(value) < spec["min_items"]:
            bad(f"needs at least {spec['min_items']} entries")
        if "max_items" in spec and len(value) > spec["max_items"]:
            bad(f"takes at most {spec['max_items']} entries in schema version {spec.get('_version', '')}".rstrip())
        return [_check("cidr", v, {}, f"{where}[{i}]") for i, v in enumerate(value)]
    raise InputError(f"schema: unknown type {kind!r} at {where}")


def _check_list(spec: dict, value, where: str) -> list[dict]:
    if not isinstance(value, list):
        raise InputError(f"{where}: must be a list")
    if len(value) < spec.get("min_items", 0):
        raise InputError(f"{where}: needs at least {spec['min_items']} entries")
    if len(value) > spec.get("max_items", 10 ** 6):
        raise InputError(f"{where}: takes at most {spec['max_items']} entries")
    out = []
    for i, item in enumerate(value):
        if not isinstance(item, dict):
            raise InputError(f"{where}[{i}]: must be a mapping")
        unknown = sorted(set(item) - set(spec["item"]))
        if unknown:
            raise InputError(f"{where}[{i}]: unknown key {unknown[0]!r}; allowed: {sorted(spec['item'])}")
        row = {}
        for key, field in spec["item"].items():
            if item.get(key) is None:
                if field.get("required"):
                    raise InputError(f"{where}[{i}]: {key} is required")
                continue
            row[key] = _check(field["type"], item[key], field, f"{where}[{i}].{key}")
        out.append(row)
    for key in spec.get("unique", []):
        seen = [r[key] for r in out if key in r]
        if len(set(seen)) != len(seen):
            raise InputError(f"{where}: {key} must be unique, got {seen}")
    return out


def _check_version(schema: dict, data: dict, where: str) -> None:
    want = str(schema["meta"]["version"])
    got = data.get("schema_version")
    if got is None:
        raise InputError(f"{where}: schema_version is required (this schema is {want})")
    if str(got).split(".")[0] != want.split(".")[0]:
        raise InputError(f"{where}: written for schema {got}, this schema is {want}: the major version differs")


def _variables(schema: dict, scope: str, role: str | None = None) -> list[dict]:
    return [v for v in schema["variables"]
            if v["scope"] == scope and (role is None or not v.get("roles") or role in v["roles"])]


# ---- tenant -------------------------------------------------------------------------------------

def load_tenant(schema: dict, data: dict, where: str = "tenant") -> dict:
    """Validated tenant values with every default applied."""
    if not isinstance(data, dict):
        raise InputError(f"{where}: must be a mapping")
    _check_version(schema, data, where)
    variables = _variables(schema, "tenant")
    allowed = {v["key"] for v in variables} | {"schema_version", "transports", "hubs"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise InputError(f"{where}: unknown key {unknown[0]!r}")
    out = {"schema_version": str(data["schema_version"])}
    for v in variables:
        value = data.get(v["key"], v.get("default"))
        if value is None:
            raise InputError(f"{where}: {v['key']} is required")
        spec = dict(v, _version=schema["meta"]["version"])
        out[v["key"]] = _check(v["type"], value, spec, f"{where}.{v['key']}")
    for name in ("transports", "hubs"):
        if data.get(name) is None:
            raise InputError(f"{where}: {name} is required")
        out[name] = _check_list(schema["lists"][name], data[name], f"{where}.{name}")

    # guards
    summary = ipaddress.ip_network(out["loopback_summary"])
    spoke_range = ipaddress.ip_network(out["spoke_loopback_range"])
    if not spoke_range.subnet_of(summary):
        raise InputError(f"{where}: spoke_loopback_range must lie inside loopback_summary")
    hc = ipaddress.ip_address(out["hub_hc_loopback"])
    if hc not in summary or hc in spoke_range:
        raise InputError(f"{where}: hub_hc_loopback must lie inside loopback_summary and outside spoke_loopback_range")
    for h in out["hubs"]:
        lo = ipaddress.ip_address(h["bgp_lo"])
        if lo not in summary or lo in spoke_range or lo == hc:
            raise InputError(f"{where}.hubs: bgp_lo of {h['key']} must lie inside loopback_summary, outside "
                             "spoke_loopback_range, and differ from hub_hc_loopback")
    worst_spoke = 100 + max(t["index"] for t in out["transports"]) * 10
    if out["hub_priority_out_sla"] <= worst_spoke:
        raise InputError(f"{where}: hub_priority_out_sla ({out['hub_priority_out_sla']}) must be higher than the worst "
                         f"priority a spoke embeds ({worst_spoke}), or a dead overlay becomes a hub's best route")
    return out


# ---- site ---------------------------------------------------------------------------------------

def load_site(schema: dict, tenant: dict, data: dict, where: str | None = None) -> dict:
    """Validated site values with the derived ones added (lan_cidr; for a spoke: loopback, transport index)."""
    if not isinstance(data, dict):
        raise InputError(f"{where or 'site'}: must be a mapping")
    where = where or f"site {data.get('key', '?')}"
    _check_version(schema, data, where)
    role_spec = next(v for v in schema["variables"] if v["key"] == "role")
    role = _check("enum", data.get("role"), role_spec, f"{where}.role")
    variables = _variables(schema, "site", role)
    optional_modules = {m["key"] for m in schema["modules"] if role in m["roles"] and not m.get("required")}
    allowed = {v["key"] for v in variables} | {"schema_version", "modules"} | ({"transports", "vlans"} if role == "spoke" else set())
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise InputError(f"{where}: unknown key {unknown[0]!r} for role {role}")
    out = {"schema_version": str(data["schema_version"])}
    for v in variables:
        value = data.get(v["key"], v.get("default"))
        if value is None:
            if v.get("required"):
                raise InputError(f"{where}: {v['key']} is required")
            continue
        out[v["key"]] = _check(v["type"], value, v, f"{where}.{v['key']}")

    modules = data.get("modules") or {}
    if not isinstance(modules, dict):
        raise InputError(f"{where}.modules: must be a mapping of module name to true or false")
    for key, on in modules.items():
        if key not in optional_modules:
            raise InputError(f"{where}.modules: {key!r} is not an optional module of role {role}; "
                             f"optional: {sorted(optional_modules)}")
        _check("bool", on, {}, f"{where}.modules.{key}")
    out["modules"] = dict(modules)

    lan = ipaddress.ip_interface(f"{out['lan_ip']}/{out['lan_mask']}")
    out["lan_cidr"] = str(lan.network)

    if role == "hub":
        if out["key"] not in {h["key"] for h in tenant["hubs"]}:
            raise InputError(f"{where}: a hub's key must name an entry of the tenant's hub list "
                             f"{[h['key'] for h in tenant['hubs']]}")
        if out["lan_port"] == out["wan_port"]:
            raise InputError(f"{where}: lan_port and wan_port are the same port")
        return out

    # spoke
    spoke_range = ipaddress.ip_network(tenant["spoke_loopback_range"])
    if out["site_id"] > spoke_range.num_addresses - 2:
        raise InputError(f"{where}: site_id {out['site_id']} does not fit spoke_loopback_range {spoke_range} "
                         f"(highest usable: {spoke_range.num_addresses - 2})")
    out["loopback"] = str(spoke_range.network_address + out["site_id"])
    if data.get("transports") is None:
        raise InputError(f"{where}: transports is required for a spoke")
    transports = _check_list(schema["lists"]["site_transports"], data["transports"], f"{where}.transports")
    catalog = {t["name"]: t["index"] for t in tenant["transports"]}
    for t in transports:
        if t["name"] not in catalog:
            raise InputError(f"{where}.transports: {t['name']!r} is not in the tenant's transport catalog {sorted(catalog)}")
        t["index"] = catalog[t["name"]]
        # DHCP or static. Left out: a circuit that states a gateway or an address is static (what
        # every input written before 2.1.0 is), one that states neither is DHCP.
        stated = [k for k in ("ip", "mask", "gateway") if k in t]
        t["mode"] = t.get("mode") or ("static" if stated else "dhcp")
        if t["mode"] == "dhcp":
            if stated:
                raise InputError(f"{where}.transports: {t['name']} is DHCP, so it takes no {stated[0]}: the address and "
                                 f"the gateway come from the DHCP server. Remove it, or make the circuit static")
            continue
        if "gateway" not in t:
            raise InputError(f"{where}.transports: {t['name']} is static, so it needs a gateway "
                             f"(a circuit with no address and no gateway is DHCP)")
        if "ip" in t:
            wan = ipaddress.ip_interface(f"{t['ip']}/{t.get('mask', '255.255.255.255')}")
            if "mask" in t and ipaddress.ip_address(t["gateway"]) not in wan.network:
                raise InputError(f"{where}.transports: gateway of {t['name']} lies outside its subnet {wan.network}")
    if out["lan_port"] in {t["port"] for t in transports}:
        raise InputError(f"{where}: lan_port {out['lan_port']} is also a WAN port")
    out["transports"] = transports
    vlans = _check_list(schema["lists"]["site_vlans"], data.get("vlans") or [], f"{where}.vlans")
    subnets = [("LAN", lan.network)]
    for v in vlans:
        vi = ipaddress.ip_interface(f"{v['ip']}/{v['mask']}")
        if vi.network.prefixlen < 31 and vi.ip in (vi.network.network_address, vi.network.broadcast_address):
            raise InputError(f"{where}.vlans: {v['ip']} is the network or broadcast address of {vi.network}, "
                             f"not an address the FortiGate can have")
        v["name"] = f"VLAN_{v['id']}"
        v["cidr"] = str(vi.network)
        subnets.append((v["name"], vi.network))
    for i, (na, a) in enumerate(subnets):
        for nb, b in subnets[i + 1:]:
            if a.overlaps(b):
                raise InputError(f"{where}: the subnets of {na} ({a}) and {nb} ({b}) overlap")
    out["vlans"] = vlans
    summaries = [ipaddress.ip_network(s) for s in tenant["spoke_lan_summaries"]]
    for name, subnet in subnets:
        if not any(subnet.subnet_of(s) for s in summaries):
            raise InputError(f"{where}: {name} {subnet} lies outside every covering route the hubs advertise "
                             f"{tenant['spoke_lan_summaries']}: other spokes would have no route to it")
    return out


def check_fleet(schema: dict, tenant: dict, sites: list[dict]) -> None:
    """Guards across sites. `sites` are load_site() results."""
    keys = [s["key"] for s in sites]
    if len(set(keys)) != len(keys):
        raise InputError(f"sites: a key appears twice: {sorted(k for k in set(keys) if keys.count(k) > 1)}")
    ids = [s["site_id"] for s in sites if s["role"] == "spoke"]
    if len(set(ids)) != len(ids):
        raise InputError(f"sites: a site_id appears twice: {sorted(i for i in set(ids) if ids.count(i) > 1)}")
    lans = [(s["key"], ipaddress.ip_network(s["lan_cidr"])) for s in sites]
    for i, (ka, na) in enumerate(lans):
        for kb, nb in lans[i + 1:]:
            if na.overlaps(nb):
                raise InputError(f"sites: the LANs of {ka} ({na}) and {kb} ({nb}) overlap")
    # every subnet of every site, VLANs included: no two sites may share address space
    subnets = [(s["key"], "LAN", ipaddress.ip_network(s["lan_cidr"])) for s in sites]
    subnets += [(s["key"], v["name"], ipaddress.ip_network(v["cidr"])) for s in sites for v in s.get("vlans", [])]
    for i, (ka, la, na) in enumerate(subnets):
        for kb, lb, nb in subnets[i + 1:]:
            if ka != kb and na.overlaps(nb):
                raise InputError(f"sites: {la} of {ka} ({na}) and {lb} of {kb} ({nb}) overlap")


# ---- modules and stages ---------------------------------------------------------------------------

def stages_for(schema: dict, site: dict) -> str:
    """The stage letters a site renders: its role's required modules plus the optional ones that are on."""
    letters = []
    for m in schema["modules"]:
        if site["role"] not in m["roles"]:
            continue
        if m.get("required") or site["modules"].get(m["key"], m.get("default", False)):
            letters.append(m["stage"])
    return "".join(sorted(letters))


def check_stages(schema: dict, site: dict, stages: str, secrets: dict) -> None:
    """Refuse a stage the schema does not define, the role does not have, or the secrets cannot serve."""
    by_stage = {m["stage"]: m for m in schema["modules"] + schema.get("actions", [])}
    for letter in stages:
        m = by_stage.get(letter)
        if m is None:
            raise InputError(f"stage {letter} is not defined; known stages: {''.join(sorted(by_stage))}")
        if site["role"] not in m["roles"]:
            raise InputError(f"stage {letter} ({m['label']}) exists for role {' and '.join(m['roles'])} only; "
                             f"{site['key']} is a {site['role']}")
        for name in m.get("secrets", []):
            if not secrets.get(name):
                raise InputError(f"stage {letter} ({m['label']}) needs {name} in the secrets")
        if m["key"] == "interfaces":
            # this stage writes the address of every static WAN port, so it must be stated
            for t in site.get("transports", []):
                if t["mode"] == "static" and not ("ip" in t and "mask" in t):
                    raise InputError(f"stage {letter} ({m['label']}) writes the address of {t['name']} on {t['port']}: "
                                     f"a static circuit needs ip and mask (or make it DHCP)")


# ---- what render.build_context() consumes -----------------------------------------------------------

def params(schema: dict, tenant: dict) -> dict:
    """The tenant's single values (timers, crypto, names, ports) under the names the templates use."""
    return {v["key"]: tenant[v["key"]] for v in _variables(schema, "tenant") if v["type"] != "cidr_list"}


def to_inventory(schema: dict, tenant: dict, sites: list[dict]) -> dict:
    """The data render.build_context() renders from. Hubs come from the tenant's list; a hub that has a
    site file also carries its LAN and WAN. Spokes and their order come from the site files."""
    by_key = {s["key"]: s for s in sites}
    inv = {
        "as_number": tenant["as_number"],
        "loopback_summary": tenant["loopback_summary"],
        "spoke_loopback_range": tenant["spoke_loopback_range"],
        "spoke_lan_summaries": list(tenant["spoke_lan_summaries"]),
        "hub_hc_loopback": tenant["hub_hc_loopback"],
        "transports": [{"index": t["index"], "name": t["name"]} for t in tenant["transports"]],
        "hubs": {}, "spokes": {}, "test_clients": {},
    }
    for h in tenant["hubs"]:
        entry = {"hub_id": h["hub_id"], "bgp_lo": h["bgp_lo"], "hc_lo": tenant["hub_hc_loopback"],
                 "public_ip": h["public_ip"]}
        site = by_key.get(h["key"])
        if site is not None and site["role"] == "hub":
            entry["hostname"] = site["hostname"]
            entry["lan"] = {"cidr": site["lan_cidr"], "ip": site["lan_ip"], "mask": site["lan_mask"], "port": site["lan_port"]}
            entry["wan"] = {"gw": site.get("wan_gateway", ""), "ip": site["wan_ip"], "mask": site.get("wan_mask", ""),
                            "port": site["wan_port"]}
        inv["hubs"][h["key"]] = entry
    for site in sites:
        if site.get("site_server_ip"):
            inv["test_clients"][f"{site['key']}-client"] = {"ip": site["site_server_ip"], "site": site["key"]}
        if site["role"] != "spoke":
            continue
        inv["spokes"][site["key"]] = {
            "hostname": site["hostname"], "site_id": site["site_id"], "loopback": site["loopback"],
            "lan": {"cidr": site["lan_cidr"], "ip": site["lan_ip"], "mask": site["lan_mask"], "port": site["lan_port"]},
            "transports": [{"name": t["name"], "index": t["index"], "port": t["port"], "mode": t["mode"],
                            "gw": t.get("gateway", ""), "ip": t.get("ip", ""), "mask": t.get("mask", "")}
                           for t in site["transports"]],
            "vlans": [dict(v) for v in site.get("vlans", [])],
        }
    return inv


# ---- the Terraform inventory as a source of values ------------------------------------------------

def from_inventory(schema: dict, inv: dict) -> tuple[dict, list[dict]]:
    """Tenant and site input dictionaries from a Terraform `inventory` output (terraform/outputs.tf).
    The result goes through load_tenant() and load_site() like any other input. Values the schema
    derives (a spoke's loopback, a hub's health-check loopback) are checked against the inventory by
    check_inventory(), so a formula that disagrees with Terraform fails loudly.
    The inventory's `spoke_lan_summary` is not taken over: it says where Terraform places the lab's
    spoke LANs, not what the hubs advertise. The covering routes come from the schema default."""
    version = str(schema["meta"]["version"])
    clients = {c["site"]: c["ip"] for c in inv.get("test_clients", {}).values() if c.get("site")}
    tenant = {
        "schema_version": version,
        "as_number": inv["as_number"],
        "loopback_summary": inv["loopback_summary"],
        "spoke_loopback_range": inv["spoke_loopback_range"],
        "hub_hc_loopback": inv["hub_hc_loopback"],
        "transports": [{"name": t["name"], "index": t["index"]} for t in inv["transports"]],
        "hubs": [{"key": k, "hub_id": h["hub_id"], "bgp_lo": h["bgp_lo"], "public_ip": h["public_ip"]}
                 for k, h in sorted(inv["hubs"].items(), key=lambda kv: kv[1]["hub_id"])],
    }
    sites = []
    for key, h in sorted(inv["hubs"].items(), key=lambda kv: kv[1]["hub_id"]):
        site = {"schema_version": version, "key": key, "role": "hub", "hostname": h["hostname"],
                "wan_port": h["wan"]["port"], "wan_ip": h["wan"]["ip"], "wan_mask": h["wan"]["mask"],
                "wan_gateway": h["wan"]["gw"],
                "lan_port": h["lan"]["port"], "lan_ip": h["lan"]["ip"], "lan_mask": h["lan"]["mask"]}
        if key in clients:
            site["site_server_ip"] = clients[key]
        sites.append(site)
    for key, s in sorted(inv["spokes"].items(), key=lambda kv: kv[1]["site_id"]):
        site = {"schema_version": version, "key": key, "role": "spoke", "hostname": s["hostname"],
                "site_id": s["site_id"],
                "lan_port": s["lan"]["port"], "lan_ip": s["lan"]["ip"], "lan_mask": s["lan"]["mask"],
                "transports": [{"name": t["name"], "port": t["port"], "ip": t["ip"], "mask": t["mask"],
                                "gateway": t["gw"]} for t in s["transports"]]}
        if key in clients:
            site["site_server_ip"] = clients[key]
        sites.append(site)
    return tenant, sites


def check_inventory(inv: dict, tenant: dict, sites: list[dict]) -> None:
    """The values the schema derives must equal what the Terraform inventory states."""
    for key, h in inv["hubs"].items():
        if h.get("hc_lo") and h["hc_lo"] != tenant["hub_hc_loopback"]:
            raise InputError(f"inventory: hub {key} has hc_lo {h['hc_lo']}, the tenant's hub_hc_loopback is "
                             f"{tenant['hub_hc_loopback']}")
    catalog = {t["name"]: t["index"] for t in tenant["transports"]}
    for site in sites:
        if site["role"] != "spoke":
            continue
        src = inv["spokes"][site["key"]]
        if src.get("loopback") and src["loopback"] != site["loopback"]:
            raise InputError(f"inventory: spoke {site['key']} has loopback {src['loopback']}, the schema derives "
                             f"{site['loopback']} from site_id {site['site_id']}")
        if src["lan"].get("cidr") and src["lan"]["cidr"] != site["lan_cidr"]:
            raise InputError(f"inventory: spoke {site['key']} states LAN {src['lan']['cidr']}, its address and mask "
                             f"give {site['lan_cidr']}")
        for t in src["transports"]:
            if catalog.get(t["name"]) != t["index"]:
                raise InputError(f"inventory: spoke {site['key']} transport {t['name']} has index {t['index']}, the "
                                 f"catalog says {catalog.get(t['name'])}")
