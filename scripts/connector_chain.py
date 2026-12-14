#!/usr/bin/env python3
"""The whole custom-connector chain through the API, no GUI.

  pack (folder at the archive root) -> install -> find (paginated) -> configure
  -> healthcheck -> execute one operation -> uninstall (unless --keep)

Why it exists (2026-11-22): this chain was first proven by hand on 8.0.0; a second box
(8.0.1, Python 3.12 integrations venv) needed the same proof and there was nothing to run.
Every shape here was read on a live box: the install door is the GUI's own
(POST /api/3/solutionpacks/install?$type=connector), the configuration POST needs the NUMERIC
connector id, /api/integration pages with ?page=N, and its errors are HTML, not JSON.

Usage:
  python scripts/run.py scripts/connector_chain.py <connector folder> \
      --config-json '{"timeout": 5}' --op <operation> --params '{}'

  --replace   overwrite an installed connector of the same name/version
  --keep      leave the connector (and the config) installed

SECRETS: --config-json is for offline or keyless rehearsals only. Real backend credentials go
into the connector's configuration form in the GUI (FortiSOAR encrypts them there), never on a
command line.
"""
import argparse, io, json, os, sys, tarfile, time, uuid
from pathlib import Path

import requests, urllib3
urllib3.disable_warnings()

BASE = os.environ.get("FSR_URL", "").rstrip("/")
AUTH = {"Authorization": f"API-KEY {os.environ.get('FSR_API_KEY', '')}"}
JSON = {**AUTH, "Content-Type": "application/json"}


def show(label, r, trim=400):
    body = r.text if "html" not in r.headers.get("content-type", "") else "<html error page>"
    print(f"{label} -> {r.status_code} {body[:trim]}")


def _norm(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    """Normalize modes and owners. Packed on Windows, a folder with the read-only attribute lands
    in the archive as mode 0555; FortiSOAR extracts it verbatim and a later uninstall dies half-way
    with 400 `[Errno 13] Permission denied: .../images` (code files already removed, DB row and the
    folder left behind). Observed 2026-11-22 on 8.0.1; recovery = chmod u+w that directory on the
    node, then DELETE again."""
    ti.mode = 0o755 if ti.isdir() else 0o644
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def pack(folder: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in sorted(folder.rglob("*")):
            if "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            tar.add(p, arcname=str(Path(folder.name) / p.relative_to(folder)).replace("\\", "/"),
                    recursive=False, filter=_norm)
    return buf.getvalue()


def find(name):
    page = 1
    while True:
        d = requests.get(f"{BASE}/api/integration/connectors/", params={"page": page}, headers=JSON, verify=False, timeout=60).json()
        for c in d.get("data", []):
            if c.get("name") == name:
                return c
        if not d.get("nextPage"):
            return None
        page += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder"); ap.add_argument("--config-json"); ap.add_argument("--config-name", default="sdk-rehearsal")
    ap.add_argument("--op"); ap.add_argument("--params", default="{}")
    ap.add_argument("--replace", action="store_true"); ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    if not BASE or not os.environ.get("FSR_API_KEY"):
        sys.exit("no credentials: run this through scripts/run.py")
    folder = Path(a.folder).resolve()
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    name, ver = info["name"], info["version"]
    ok = True

    blob = pack(folder)
    print(f"1 pack     {name}-{ver}.tgz {len(blob)} bytes, folder at archive root")
    r = requests.post(f"{BASE}/api/3/solutionpacks/install", params={"$type": "connector", "$replace": str(a.replace).lower()},
                      headers=AUTH, files={"file": (f"{name}.tgz", blob, "application/gzip")}, verify=False, timeout=300)
    show("2 install ", r, 300)
    if r.status_code not in (200, 201):
        sys.exit(1)
    time.sleep(3)
    c = find(name)
    if not c:
        sys.exit("3 find     NOT in the paginated connector list after install")
    cid = c["id"]
    print(f"3 find     id={cid} version={c.get('version')} active={c.get('active')} status={c.get('status')} "
          f"install_result={c.get('install_result')} requirements_installed={c.get('requirements_installed')}")

    cfg_num = cfg_id = None
    if a.config_json:
        cfg_id = str(uuid.uuid4())
        r = requests.post(f"{BASE}/api/integration/configuration/", headers=JSON, verify=False, timeout=60, json={
            "connector": cid, "connector_name": name, "connector_version": ver, "name": a.config_name,
            "config_id": cfg_id, "default": True, "config": json.loads(a.config_json)})
        show("4 config   ", r, 200)
        if r.status_code in (200, 201):
            j = r.json(); cfg_num = j.get("id"); cfg_id = j.get("config_id", cfg_id)
            print(f"           numeric id={cfg_num} config_id={cfg_id}")
        else:
            ok = False
        r = requests.get(f"{BASE}/api/integration/connectors/healthcheck/{name}/{ver}/", params={"config": cfg_id}, headers=JSON, verify=False, timeout=120)
        show("5 health   ", r, 300)
    if a.op:
        r = requests.post(f"{BASE}/api/integration/execute/", headers=JSON, verify=False, timeout=180, json={
            "connector": name, "connector_version": ver, "config": cfg_id, "operation": a.op, "params": json.loads(a.params)})
        show(f"6 execute  {a.op}", r, 900)
        ok = ok and r.status_code == 200

    if a.keep:
        print("7 keep     connector left installed")
    else:
        if cfg_num is not None:
            show("7 unconfig ", requests.delete(f"{BASE}/api/integration/configuration/{cfg_num}/", headers=JSON, verify=False, timeout=60), 120)
        show("7 uninstall", requests.delete(f"{BASE}/api/integration/connectors/{cid}/", headers=JSON, verify=False, timeout=180), 160)
        time.sleep(3)
        print("           still listed after uninstall:", bool(find(name)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
