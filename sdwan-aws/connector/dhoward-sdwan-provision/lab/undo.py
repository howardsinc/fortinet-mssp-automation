#!/usr/bin/env python3
"""Snapshot and restore of a lab FortiGate's configuration: the undo of provisioning.

    python undo.py --device spoke-2 list
    python undo.py --device spoke-2 snapshot --comment before-provisioning
    python undo.py --device spoke-2 restore --revision 1        # the device REBOOTS
    python undo.py --device spoke-2 selftest                    # snapshot, one harmless change, restore, compare

Why it exists. A push sends line by line and FortiOS has no transaction, so a failed push leaves a
partial configuration. The undo is therefore never a list of `unset` lines: it is the configuration
that was saved before the push, loaded back. The snapshot is taken before any change, and this pair
is proven on a device before a push is armed (`selftest`).

How it works. `execute backup config flash <comment>` saves the running configuration as a revision
on the device's own disk. `execute restore config flash <id>` loads that revision and reboots the
device. Both are one SSH login. After a restore the tool waits for the device to come back (it
watches the SSH port, without logging in), waits a little longer, and logs in ONCE to read the
result. It never retries a login: three failures in 60 seconds lock the account.

A revision lives on the device. If the instance is replaced, the revision is gone with it.

Nothing secret is printed, and neither is the device's address.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

import fgt_ssh
from fgt_ssh import ERROR_RE, FgtSession, device_host, mask

REVISION_ROW = re.compile(r"^\s*(\d+)\s+(.*\S)\s*$")
SELFTEST_OBJECT = "UNDO-SELFTEST"


def list_revisions(s: FgtSession) -> list[tuple[int, str]]:
    """[(id, the rest of the row)] from `execute revision list config`."""
    out = s.run("execute revision list config", timeout=30)
    rows = []
    for line in out.splitlines():
        m = REVISION_ROW.match(line)
        if m:
            rows.append((int(m.group(1)), m.group(2)))
    return rows


def snapshot(s: FgtSession, comment: str) -> int:
    """Save the running configuration as a revision; return its id."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", comment):
        raise SystemExit("comment: letters, digits, dot, hyphen and underscore only, at most 60 characters")
    before = {i for i, _ in list_revisions(s)}
    out = s.run(f"execute backup config flash {comment}", timeout=120)
    if ERROR_RE.search(out):
        raise SystemExit(f"snapshot refused by the device: {mask(out).strip()[:200]}")
    new = sorted({i for i, _ in list_revisions(s)} - before)
    if len(new) != 1:
        raise SystemExit(f"snapshot: expected one new revision, found {new}; device said: {mask(out).strip()[:200]}")
    return new[0]


def restore(s: FgtSession, revision: int) -> str:
    """Load a revision. The device reboots, so the session ends here. Returns what the device said."""
    if revision not in {i for i, _ in list_revisions(s)}:
        raise SystemExit(f"restore: revision {revision} is not on the device")
    try:
        # FgtSession answers the (y/n) question itself. After that the device reboots and no prompt
        # comes back: the timeout is the normal end.
        out = s.run(f"execute restore config flash {revision}", timeout=45)
    except Exception as e:  # the connection ends with the reboot
        return f"session ended ({type(e).__name__})"
    if ERROR_RE.search(out):
        raise SystemExit(f"restore refused by the device: {mask(out).strip()[:200]}")
    # On 7.6.8 the device answers "File check OK.", returns to the prompt and reboots a few seconds later.
    said = [line.strip() for line in mask(out).splitlines() if line.strip() and "(y/n)" not in line]
    return "; ".join(said[-3:])[:200]


def port_open(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_reboot(host: str, port: int = 22, down_within: int = 120, up_within: int = 600,
                    stable_for: int = 45) -> dict:
    """Watch a TCP port without logging in: it must close, open again and stay open."""
    t0 = time.time()
    went_down = None
    while time.time() - t0 < down_within:
        if not port_open(host, port):
            went_down = round(time.time() - t0)
            break
        time.sleep(3)
    came_up = None
    open_since = None
    while time.time() - t0 < up_within:
        if port_open(host, port):
            open_since = open_since or time.time()
            if time.time() - open_since >= stable_for:
                came_up = round(open_since - t0)
                break
        else:
            open_since = None
        time.sleep(5)
    return {"down_after_s": went_down, "up_after_s": came_up, "waited_s": round(time.time() - t0)}


def comparable(show: str) -> list[str]:
    """`show` output made comparable: encrypted values are blanked (the device may print them
    differently each time) and the header line `#conf_file_ver=` is dropped. That line is a counter
    of the configuration file, not a setting: it changes at every save, a restore included."""
    out = []
    for line in show.replace("\r", "").splitlines():
        if line.startswith("#conf_file_ver="):
            continue
        out.append(re.sub(r"\bENC\s+\S+", "ENC ***", line.rstrip()))
    return out


def selftest(host: str, password: str, comment: str) -> int:
    """Snapshot, one harmless change, restore, compare. Exit code 0 only if the restore put the
    configuration back exactly."""
    t_start = time.time()
    s = FgtSession(host, "admin", password)
    try:
        before = comparable(s.run("show", timeout=300))
        rev = snapshot(s, comment)
        print(f"1. snapshot taken: revision {rev} ({len(before)} lines of configuration)")
        for line in ("config firewall address", f'edit "{SELFTEST_OBJECT}"', "set subnet 192.0.2.1 255.255.255.255",
                     'set comment "harmless change made by undo.py selftest"', "next", "end"):
            out = s.run(line)
            if ERROR_RE.search(out):
                raise SystemExit(f"selftest: the harmless change was refused at {line!r}: {mask(out).strip()[:200]}")
        changed = comparable(s.run("show", timeout=300))
        present = any(SELFTEST_OBJECT in line for line in changed)
        print(f"2. harmless change made: address {SELFTEST_OBJECT} is {'on' if present else 'NOT on'} the device "
              f"({len(changed) - len(before):+d} lines)")
        if not present:
            raise SystemExit("selftest: the change is not on the device; nothing to undo, stopping before the restore")
        t_restore = time.time()
        said = restore(s, rev)
        print(f"3. restore of revision {rev} sent: {said}")
    finally:
        s.close()

    watch = wait_for_reboot(host)
    print(f"4. reboot watched on the SSH port: closed after {watch['down_after_s']} s, open and stable from "
          f"{watch['up_after_s']} s")
    if watch["up_after_s"] is None:
        print("   the device did not come back within the waiting time; NOT logging in")
        return 2

    s = FgtSession(host, "admin", password)   # one login, never retried
    try:
        after = comparable(s.run("show", timeout=300))
        revisions = list_revisions(s)
    finally:
        s.close()
    gone = not any(SELFTEST_OBJECT in line for line in after)
    same = after == before
    differ = sum(1 for a, b in zip(before, after) if a != b) + abs(len(before) - len(after))
    digest = hashlib.sha256("\n".join(after).encode()).hexdigest()[:12]
    print(f"5. read back after the restore: address {SELFTEST_OBJECT} is {'gone' if gone else 'STILL THERE'}; "
          f"configuration {'identical to' if same else 'DIFFERENT from'} the one before the change "
          f"({len(after)} lines, {differ} differ, sha256 {digest})")
    if not same:
        shown = 0
        for a, b in zip(before, after):
            if a != b and shown < 10:
                shown += 1
                print(f"   before: {mask(a)[:140]}\n   after:  {mask(b)[:140]}")
    print(f"   revisions on the device: {[i for i, _ in revisions]}")
    print(f"   restore to first login: {round(time.time() - t_restore)} s; whole test: {round(time.time() - t_start)} s")
    ok = gone and same
    print("UNDO PROVEN" if ok else "UNDO NOT PROVEN")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--device", required=True)
    ap.add_argument("--via", help="spoke only: reach it through this transport (WAN1 | WAN2 | 5G)")
    ap.add_argument("--inventory", type=Path, default=fgt_ssh.INVENTORY)
    ap.add_argument("--secrets", type=Path, default=fgt_ssh.SECRETS)
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="the revisions on the device")
    p = sub.add_parser("snapshot", help="save the running configuration as a revision")
    p.add_argument("--comment", default=None)
    p = sub.add_parser("restore", help="load a revision; the device reboots")
    p.add_argument("--revision", type=int, required=True)
    p.add_argument("--no-wait", action="store_true", help="do not wait for the device to come back")
    p = sub.add_parser("selftest", help="snapshot, one harmless change, restore, compare")
    p.add_argument("--comment", default=None)
    args = ap.parse_args()

    inv = json.loads(args.inventory.read_text(encoding="utf-8"))
    secrets = yaml.safe_load(args.secrets.read_text(encoding="utf-8")) or {}
    host = device_host(inv, args.device, args.via)
    password = secrets["admin_password"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")

    if args.action == "selftest":
        return selftest(host, password, args.comment or f"undo-selftest-{stamp}")

    s = FgtSession(host, "admin", password)
    try:
        if args.action == "list":
            rows = list_revisions(s)
            print(f"{args.device}: {len(rows)} revision(s)")
            for i, rest in rows:
                print(f"  {i:>3}  {mask(rest)}")
            return 0
        if args.action == "snapshot":
            rev = snapshot(s, args.comment or f"snapshot-{stamp}")
            print(f"{args.device}: snapshot taken, revision {rev}")
            return 0
        said = restore(s, args.revision)
        print(f"{args.device}: restore of revision {args.revision} sent: {said}")
    finally:
        s.close()
    if args.no_wait:
        return 0
    watch = wait_for_reboot(host)
    print(f"{args.device}: SSH port closed after {watch['down_after_s']} s, open and stable from {watch['up_after_s']} s")
    return 0 if watch["up_after_s"] is not None else 2


if __name__ == "__main__":
    sys.exit(main())
