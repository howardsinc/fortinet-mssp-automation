#!/usr/bin/env python3
"""Read a lab FortiGate's running configuration and check that every setting the templates render
for it is on the device with the same value. Read-only: one login, `get system status`, `show`,
and `show full-configuration` for the sections that need it.

    python device_baseline.py --device spoke-2 --stages ABDEFG
    python device_baseline.py --device hub-1 --stages ABEFH --save logs/baseline-2026-11-24
    python device_baseline.py --device spoke-2 --tenant <file> --sites <folder or .csv>   # values from files

Exit 0 when every rendered `set` line is on the device, exit 1 otherwise.

Why it exists. It is how the golden files were proven to be what the lab runs, and it is the verify
step of provisioning: after a push, the device is read back and compared with what was rendered,
instead of trusting that the push returned no error.

How it compares. The render is made from the REAL inventory and secrets (not the golden fixtures:
those carry placeholder addresses). Each rendered `set` line is looked up on the device inside the
same config / edit nesting. `show` hides values that equal a FortiOS default, so a line that is not
shown is looked up again in `show full-configuration` of its section. A value that is a set of object
names (addresses, interfaces, groups) is compared without regard to order: the device keeps its own. Secrets are skipped: the
device shows them encrypted. Lines such as `unset`, `delete` or `rename` are not checked.

--save writes the raw `show` output and the status. Those files hold encrypted secrets and public
addresses: keep them in a gitignored folder such as logs/. Nothing secret is printed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

import render
from fgt_ssh import FgtSession, device_host

SKIP = re.compile(r"psksecret|password|passwd|private-key|\bENC\b", re.I)
PUBLIC_IP = re.compile(r"(?<![\d.])(?!10\.|172\.(?:1[6-9]|2\d|3[01])\.|192\.168\.|255\.|0\.)"
                       r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\d.])")


# Settings whose value is a set of object names: FortiOS stores the members in its own order, so the
# order in a render says nothing. Everything else is compared in order (SD-WAN priority-members, for
# one, is a preference order).
UNORDERED = {"srcaddr", "dstaddr", "srcintf", "dstintf", "groups", "users", "service", "member",
             "allowaccess", "poolname", "access-proxy"}


def normalise(line: str) -> str:
    words = line.replace('"', "").split()
    if len(words) > 3 and words[1] in UNORDERED:
        words = words[:2] + sorted(words[2:])
    return " ".join(words)


def entries(text: str) -> dict:
    """{(config/edit nesting, normalised set line): original line}. When a text sets the same setting
    of the same object more than once (a later stage of a render finishes what an earlier stage
    parked), only the last value is kept: that is what the device ends up with."""
    latest, stack = {}, []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        word = line.split()[0]
        if word in ("config", "edit"):
            stack.append(line.replace('"', ""))
        elif word in ("end", "next"):
            if stack:
                stack.pop()
        elif word == "set":
            words = line.split()
            latest[(" > ".join(stack), words[1] if len(words) > 1 else "")] = line
    return {(where, normalise(line)): line for (where, _), line in latest.items()}


def by_context(found: dict) -> dict:
    ctx = {}
    for (where, line) in found:
        ctx.setdefault(where, set()).add(line)
    return ctx


def missing_from(want: dict, have: dict) -> list[tuple[str, str, str | None]]:
    """(nesting, rendered line, the device's line for the same setting or None) for every miss."""
    have_ctx = by_context(have)
    out = []
    for (where, line) in want:
        if SKIP.search(line) or line in have_ctx.get(where, ()):
            continue
        key = " ".join(line.split()[:2])
        other = next((n for n in have_ctx.get(where, ()) if n == key or n.startswith(key + " ")), None)
        out.append((where, line, other))
    return out


def check_device(s: FgtSession, rendered: str) -> dict:
    """Read the device through an open session and compare it with a rendered configuration.
    Returns the status text, the `show` text, how many rendered `set` lines were checked, the ones
    that are missing or different, and how many were only found in the full configuration."""
    want = entries(rendered)
    status = s.run("get system status", timeout=30)
    show = s.run("show", timeout=300)
    missing = missing_from(want, entries(show))
    # `show` hides defaults: look the leftovers up in the full configuration of their section
    confirmed = 0
    for section in sorted({m[0].split(" > ")[0] for m in missing if m[2] is None}):
        full = s.run("show full-configuration " + section[len("config "):], timeout=300)
        full_ctx = by_context(entries(full))
        for m in list(missing):
            if m[2] is None and m[0].split(" > ")[0] == section and m[1] in full_ctx.get(m[0], ()):
                missing.remove(m)
                confirmed += 1
    checked = sum(1 for (_, line) in want if not SKIP.search(line))
    return {"status": status, "show": show, "checked": checked, "missing": missing, "confirmed": confirmed}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--device", required=True)
    ap.add_argument("--stages", help="the stages the device is expected to run, e.g. ABDEFG. Required with the "
                                     "inventory; with --tenant the default is the site's role and modules")
    ap.add_argument("--tenant", type=Path, help="tenant values file; with --sites it replaces the inventory as the source of values")
    ap.add_argument("--sites", type=Path, help="site values: a folder of *.yaml, one YAML file, or one CSV file")
    ap.add_argument("--via", help="spoke only: reach it through this transport (WAN1 | WAN2 | 5G)")
    ap.add_argument("--inventory", type=Path, default=render.INVENTORY)
    ap.add_argument("--secrets", type=Path, default=render.SECRETS)
    ap.add_argument("--save", type=Path, help="folder for the raw show output and status (keep it out of git)")
    args = ap.parse_args()

    inv = json.loads(args.inventory.read_text(encoding="utf-8"))
    secrets = yaml.safe_load(args.secrets.read_text(encoding="utf-8"))
    try:
        if args.tenant and args.sites:
            tenant_data = yaml.safe_load(args.tenant.read_text(encoding="utf-8"))
            sites_data = render.load_sites(args.sites, tenant_data)
            _, _, stages = render.context_for(tenant_data, sites_data, secrets, args.device, args.stages)
            rendered = render.render_site(tenant_data, sites_data, secrets, args.device, stages)
        elif args.stages:
            stages = render.normalise_stages(args.stages)
            rendered = render.render_config(inv, secrets, args.device, stages)
        else:
            sys.exit("--stages is required with the inventory: it carries no module switches")
    except render.S.InputError as e:
        sys.exit(f"refused: {e}")

    s = FgtSession(device_host(inv, args.device, args.via), "admin", secrets["admin_password"])
    try:
        got = check_device(s, rendered)
    finally:
        s.close()
    status, show, checked, missing, confirmed = (got[k] for k in ("status", "show", "checked", "missing", "confirmed"))

    if args.save:
        args.save.mkdir(parents=True, exist_ok=True)
        (args.save / f"{args.device}.status.txt").write_text(status, encoding="utf-8", newline="\n")
        (args.save / f"{args.device}.show.conf").write_text(show, encoding="utf-8", newline="\n")
    version = next((line.split(":", 1)[1].strip() for line in status.splitlines() if line.startswith("Version:")), "?")
    print(f"{args.device}: {version}")
    print(f"  running configuration: {len(show.splitlines())} lines, sha256 {hashlib.sha256(show.encode()).hexdigest()[:12]}"
          + (f", saved in {args.save}" if args.save else ""))
    print(f"  rendered set lines checked: {checked} (stages {stages}); "
          f"on the device: {checked - len(missing)}, of which {confirmed} are defaults that `show` hides")
    for where, line, other in missing:
        shown = PUBLIC_IP.sub("<public>", f"[{where}]  rendered: {line}")
        print("  " + ("DIFFERENT  " if other else "MISSING    ") + shown
              + (f"  | device: {PUBLIC_IP.sub('<public>', other)}" if other else ""))
    if missing:
        sys.exit(f"{args.device}: {len(missing)} rendered setting(s) are not on the device as rendered")
    print(f"  every rendered setting is on the device")


if __name__ == "__main__":
    main()
