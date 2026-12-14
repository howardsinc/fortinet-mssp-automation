#!/usr/bin/env python3
"""FortiSOAR access for every script in this repository: `from fsr import api, paginate, execute, run_manual`.

Reads the credential file (never printed, never copied), sets the API-KEY header, pauses between calls,
times out every call, retries transient failures with backoff, repairs the /api/wf/api next-page links, and talks
to the Playbook MCP door for manual runs. Sets its own UTF-8 stdout and silences warnings, so no PYTHONIOENCODING /
PYTHONWARNINGS environment variables are needed on the command line (plain `python scripts/x.py` works in any harness).

First-time setup:               python fsr.py --setup   (asks for URL and key; the key is never echoed)
Is the credential file sane?    python fsr.py --check   (prints file, box, url, owner, "key: present"; never the key. Never `cat` the yaml.)
Landing test:                   python fsr.py           (version, key check, appliance user)

Which credential file (2026-11-24). Inside a repository that registers its boxes (a `box/<box-id>.md` with an
`Applies to: <host>` line, next to FRAMEWORK.md) there is ONE FILE PER BOX: ~/.fortisoar/<box-id>.yaml. A machine
that also works on another FortiSOAR keeps both files. The older single file ~/.fortisoar/target.yaml is still read,
but a file that points at a host the repository does not register is REFUSED before anything is sent: a laptop set
up for one box must never run this repository's scripts against it. Outside such a repository (a copied skill
folder, FortiAgent) nothing changed: ~/.fortisoar/target.yaml.

Timing: a connector execute can take 10-120 s; an MCP run_manual blocks 1-4 minutes. Give the Bash tool
timeout=300000 or run the script in the background and read the result back by API.
"""
import getpass, json, os, re, sys, time, warnings
from pathlib import Path
from urllib.parse import urlparse
import requests, urllib3, yaml
urllib3.disable_warnings()
warnings.filterwarnings("ignore")
for _s in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; the first em dash in an alert name would crash a print
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

CFG_DIR = Path.home() / ".fortisoar"
LEGACY_FILE = CFG_DIR / "target.yaml"
TRANSIENT = (429, 500, 502, 503, 504)


def _registry():
    """Boxes registered by the repository this file sits in: {box_id: {"hosts": [...], "owner": str}}, read from
    box/<box-id>.md. Empty when this file runs outside such a repository."""
    for parent in Path(__file__).resolve().parents:
        box = parent / "box"
        if not ((parent / "FRAMEWORK.md").exists() and box.is_dir()):
            continue
        out = {}
        for f in sorted(box.glob("*.md")):
            if f.stem.lower() == "readme" or f.stem.startswith("discovery-"):
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            hosts = [h.strip().lower() for ln in text.splitlines() if ln.strip().lower().startswith("applies to:")
                     for h in ln.split(":", 1)[1].split(",") if h.strip()]
            owner = re.search(r"\|\s*Owner\s*\|\s*`([^`]+)`", text)
            no_probe = [c.strip(" `") for ln in text.splitlines() if ln.strip().lower().startswith("do not probe:")
                        for c in ln.split(":", 1)[1].split(",") if c.strip(" `")]
            if hosts:
                out[f.stem] = {"hosts": hosts, "owner": owner.group(1) if owner else "", "no_probe": no_probe}
        return out
    return {}


REGISTRY = _registry()
_KNOWN_HOSTS = {h for b in REGISTRY.values() for h in b["hosts"]}


def _resolve():
    """(credential file, box id). The box's own file wins; then the older single file; else where --setup will write."""
    for box in REGISTRY:
        f = CFG_DIR / f"{box}.yaml"
        if f.exists():
            return f, box
    if LEGACY_FILE.exists() or not REGISTRY:
        return LEGACY_FILE, None
    first = next(iter(REGISTRY))
    return CFG_DIR / f"{first}.yaml", first


def _setup(path, box):
    """Create the credential file interactively. Never echoes the key; never writes it anywhere else."""
    reg = REGISTRY.get(box) or {}
    default_url = f"https://{reg['hosts'][0]}" if reg else ""
    print(f"First-time setup for {'box ' + box if box else 'this FortiSOAR'}: {path} does not exist yet.")
    url = input(f"FortiSOAR URL [{default_url}]: " if default_url else "FortiSOAR URL (https://host[:port]): ").strip().rstrip("/")
    url = url or default_url
    key = getpass.getpass("API key (Settings -> Appliances -> API Keys; input hidden): ").strip()
    default_owner = reg.get("owner") or "unknown"
    owner = input(f"Box owner's name [{default_owner}]: ").strip() or default_owner
    if not url or not key:
        sys.exit("setup stopped: a URL and a key are both needed; nothing was written")
    CFG_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"fortisoar": {"url": url, "api_key": key, "verify_tls": False, "pause_seconds": 0.3},
                                    "owner": owner}, sort_keys=False), encoding="utf-8")
    print(f"written: {path}  (never copy, print or commit it)")


CFG_FILE, BOX = _resolve()
if "--setup" in sys.argv:
    _box = BOX or (next(iter(REGISTRY)) if REGISTRY else None)
    _path = CFG_DIR / f"{_box}.yaml" if _box else LEGACY_FILE
    if _path.exists():
        print(f"already set up: {_path}  (remove it yourself to start over; --check shows what it holds)")
    else:
        _setup(_path, _box)
    CFG_FILE, BOX = _resolve()
elif not CFG_FILE.exists():
    sys.exit(f"{CFG_FILE} is missing. Run: python scripts/fsr.py --setup  (the key is typed at a hidden prompt)")

_RAW = yaml.safe_load(CFG_FILE.read_text(encoding="utf-8")) or {}
_CFG = _RAW.get("fortisoar") or {}
BASE = (_CFG.get("url") or "").rstrip("/")
OWNER = _RAW.get("owner", "unknown")
VERIFY = bool(_CFG.get("verify_tls", False))
PAUSE = float(_CFG.get("pause_seconds", 0.3))
_KEY_PRESENT = bool(_CFG.get("api_key"))
_H = {"Authorization": f"API-KEY {_CFG.get('api_key', '')}", "Content-Type": "application/json"}
del _CFG, _RAW  # the key lives in the header only

HOST = (urlparse(BASE).hostname or "").lower()
if REGISTRY and HOST and HOST not in _KNOWN_HOSTS:
    del _H  # the wrong box never sees this key again in this process
    sys.exit(f"{CFG_FILE} points at {HOST}, which is not a box this repository registers "
             f"({', '.join(b + ' = ' + v['hosts'][0] for b, v in REGISTRY.items())}).\n"
             "Nothing was sent. That file is left as it is. Create this box's own credential file:\n"
             "    python scripts/fsr.py --setup")
if BOX is None and REGISTRY:
    BOX = next((b for b, v in REGISTRY.items() if HOST in v["hosts"]), None)
# Connectors the box owner has ruled out: a `Do not probe: <connector>, ...` line in box/<box-id>.md.
# They are exposed here as NO_PROBE: a script must not health-check or execute them.
NO_PROBE = set((REGISTRY.get(BOX) or {}).get("no_probe", []))


def check():
    """The only safe way to look at the credential file: prints what is there without the secret."""
    print(f"file:   {CFG_FILE}")
    print(f"box:    {BOX or '(no box registry here)'}")
    print(f"url:    {BASE or '<missing>'}")
    print(f"owner:  {OWNER}")
    print(f"key:    {'present' if _KEY_PRESENT else 'MISSING'}")
    print(f"tls:    verify={VERIFY}  pause={PAUSE}s")
    if not BASE or not _KEY_PRESENT:
        sys.exit(f"{CFG_FILE.name} is incomplete: fix the file by hand, or remove it and run python scripts/fsr.py --setup "
                 "(never paste the key in chat)")


if "--check" in sys.argv and __name__ == "__main__":
    check()
    sys.exit(0)


def api(method, path, body=None, ok=(200, 201, 204), timeout=60, quiet=False, retries=2):
    """One call with pause, timeout and backoff on transient failures. `path` may be absolute (/api/...) or a full
    URL the box handed back. Exits on an unexpected status unless quiet=True (then returns {_status, _text})."""
    url = path if path.startswith("http") else BASE + path
    delay = 2.0
    for attempt in range(retries + 1):
        time.sleep(PAUSE)
        try:
            r = requests.request(method, url, headers=_H, json=body, verify=VERIFY, timeout=timeout)
        except requests.exceptions.ConnectTimeout:
            sys.exit(f"!! connect timeout to {BASE}: your source IP is probably not allowlisted on the box (check `curl ifconfig.me`), or the host is wrong")
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError) as e:
            if attempt < retries:
                time.sleep(delay); delay *= 2; continue
            sys.exit(f"!! {method} {path} -> {type(e).__name__} after {retries + 1} attempts")
        if r.status_code in TRANSIENT and attempt < retries:
            time.sleep(delay); delay *= 2; continue
        break
    if r.status_code == 401 and not quiet:
        sys.exit(f"!! 401 on {path}: the API key is wrong, expired or revoked (if /api/version answers, the key is the problem, not the network). Ask for a new key; do not retry.")
    if r.status_code not in ok:
        if quiet:
            return {"_status": r.status_code, "_text": r.text[:400]}
        sys.exit(f"!! {method} {path} -> {r.status_code}: {r.text[:400]}")
    if not r.content:
        return None
    try:
        return r.json()
    except ValueError:
        return {"_status": r.status_code, "_text": r.text[:400]}


def paginate(path, limit=100, max_pages=20):
    """Walk any of the three dialects:
      /api/3/...            hydra: `$limit`/`$page`, stop at `hydra:totalItems`
      /api/integration/...  pages of 30: `?page=N`, key `nextPage` is the next page NUMBER (or null), rows in `data`
      /api/wf/api/...       engine: `hydra:nextPage` is a path without the /api prefix, rows in `hydra:member`
    Capped at max_pages: a loop that waits for nextPage to vanish can spin forever."""
    out, page, sep = [], 1, ("&" if "?" in path else "?")
    if path.startswith("/api/3"):
        nxt = f"{path}{sep}$limit={limit}&$page=1"
    elif path.startswith("/api/integration"):
        nxt = f"{path}{sep}page=1"
    else:
        nxt = path
    while nxt and page <= max_pages:
        d = api("GET", nxt)
        if not isinstance(d, dict):
            break
        members = d.get("hydra:member") or d.get("data") or d.get("results") or []
        out.extend(members)
        if path.startswith("/api/3"):
            total = d.get("hydra:totalItems", 0)
            if len(out) >= total or not members:
                break
            page += 1
            nxt = f"{path}{sep}$limit={limit}&$page={page}"
        elif path.startswith("/api/integration"):
            np = d.get("nextPage") or d.get("next")
            if not np or not members:
                break
            page += 1
            nxt = f"{path}{sep}page={np}" if str(np).isdigit() else (("/api" + np) if str(np).startswith("/integration") else np)
        else:
            nxt = d.get("hydra:nextPage") or d.get("next")
            if nxt and nxt.startswith("/wf/"):
                nxt = "/api" + nxt
            page += 1
    return out


def execute(connector, version, config, operation, params, timeout=120, retries=3, quiet=False):
    """Run one connector operation directly (the truth-test door). Retries transient failures with backoff: the box
    pauses under load. Returns the execute envelope; judge by the read-back, never by its status.
    A 400 here is the connector refusing the params (message names them); quiet=True returns {_status, _text} instead of exiting."""
    return api("POST", "/api/integration/execute/", {"connector": connector, "version": version, "config": config,
                                                     "operation": operation, "params": params}, timeout=timeout, retries=retries, quiet=quiet)


def rows(envelope):
    """The rows inside an execute envelope, whichever connector wrapped them. Every execute answers
    {"status": "Success"|"failed", "data": <connector payload>, "message"?}. Inside `data`:
      FortiAnalyzer   data.result.data  or  data.result[0].data      (JSON-RPC envelope, list or dict result)
      FortiGate       data.results                                     (FortiOS envelope sits directly in data)
      FortiEDR        data is the list                                 (or data.data / data.results on some ops)
      Active Dir.     data.entries                                     (ldap3 search)
      anything else   the first list found under data / result / results / entries / items
    Returns [] when the shape is unknown or the status is not Success; print the envelope yourself then."""
    if not isinstance(envelope, dict) or envelope.get("status") not in ("Success", "success", None):
        return []
    d = envelope.get("data", envelope)
    if isinstance(d, list):
        return d
    if not isinstance(d, dict):
        return []
    res = d.get("result")
    if isinstance(res, list) and res and isinstance(res[0], dict) and isinstance(res[0].get("data"), list):
        return res[0]["data"]
    if isinstance(res, dict) and isinstance(res.get("data"), list):
        return res["data"]
    if isinstance(res, list) and res and isinstance(res[0], dict) and isinstance(res[0].get("results"), list):
        return res[0]["results"]
    for k in ("results", "data", "entries", "items", "hydra:member"):
        if isinstance(d.get(k), list):
            return d[k]
    if isinstance(res, list):
        return res
    return []


def picklist(list_name, item):
    pn = api("GET", f"/api/3/picklist_names?name={requests.utils.quote(list_name)}")["hydra:member"]
    if not pn:
        sys.exit(f"picklist list {list_name!r} not found (names are exact, e.g. 'Comment Type' with a space)")
    for p in api("GET", f"/api/3/picklists?listName={pn[0]['uuid']}&$limit=100")["hydra:member"]:
        if p["itemValue"].lower() == item.lower():
            return p["@id"]
    sys.exit(f"picklist {list_name}/{item} not found")


class _Mcp:
    def __init__(self, path="/mcp/playbooks/"):
        self.url, self.n = BASE + path, 0
        self.h = dict(_H, Accept="application/json, text/event-stream")

    def call(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self.n += 1; body["id"] = self.n
        r = requests.post(self.url, headers=self.h, json=body, verify=VERIFY, timeout=600)
        if "mcp-session-id" in r.headers:
            self.h["Mcp-Session-Id"] = r.headers["mcp-session-id"]
        t = r.text
        if t.lstrip().startswith(("event:", "data:")):
            t = "\n".join(l[5:] for l in t.splitlines() if l.startswith("data:"))
        try:
            return json.loads(t) if t.strip() else {}
        except ValueError:
            return {"_status": r.status_code, "_text": r.text[:400]}


def run_manual(workflow_uuid, alert_id, wait=8):
    """Fire a manual-trigger workflow on one alert through the Playbook MCP server, then find and return the run.
    The MCP call is synchronous and streams keep-alive pings for 45-120 s before answering: budget minutes, not seconds."""
    al = api("GET", f"/api/3/alerts?id={int(alert_id)}")["hydra:member"][0]
    m = _Mcp()
    m.call("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "builder", "version": "1"}})
    m.call("notifications/initialized", notify=True)
    t0 = time.time()
    res = m.call("tools/call", {"name": "execute_playbook", "arguments": {
        "uuid": workflow_uuid, "input_param": {"records": [al["@id"]]}, "trigger_type": "MANUAL_TRIGGER"}})
    reply = "\n".join(c.get("text", "") for c in res.get("result", {}).get("content", [])) or json.dumps(res)[:400]
    time.sleep(wait)
    # runs carry `@id` ("/wf/api/workflows/<n>/"), `name` (the workflow name) and `created` as an ISO string
    import datetime as _dt
    since = _dt.datetime.fromtimestamp(t0 - 5, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    wf_name = (api("GET", f"/api/3/workflows/{workflow_uuid}", quiet=True) or {}).get("name")
    runs = api("GET", "/api/wf/api/workflows/?format=json&limit=100").get("hydra:member", [])
    mine = [r for r in runs if (r.get("name") == wf_name or workflow_uuid in json.dumps(r)) and str(r.get("created", "")) >= since]
    mine.sort(key=lambda r: str(r.get("created", "")), reverse=True)
    run = api("GET", "/api" + mine[0]["@id"] if mine[0]["@id"].startswith("/wf/") else mine[0]["@id"]) if mine else None
    return {"elapsed": round(time.time() - t0, 1), "reply": reply[:800], "run": run}


def step_summary(run):
    """[(name, status)] for a run dict from run_manual / GET /api/wf/api/workflows/<id>/."""
    return [(s.get("name") or s.get("step_name"), s.get("status")) for s in (run or {}).get("steps", [])]


if __name__ == "__main__":
    check()
    v = api("GET", "/api/version", quiet=True)
    print("build:", v.get("version", v))
    probe = api("GET", "/api/3/alerts?$limit=1", quiet=True)
    if probe.get("_status") == 401:
        sys.exit("key check: 401 while /api/version answered -> the key is wrong, expired or revoked; ask for a new one")
    print("key ok:", "hydra:member" in probe)
    apps = api("GET", "/api/3/appliances?$limit=50", quiet=True).get("hydra:member", [])
    print("appliance users on the box:", [a.get("name") for a in apps])
