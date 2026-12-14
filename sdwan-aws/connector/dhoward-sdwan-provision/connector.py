"""dhoward-sdwan-provision: FortiGate over SSH from FortiSOAR. Built for the SD-WAN 7.6.8 provisioning
solution; usable by any workflow that has to read from or write to a FortiGate through its CLI.

  runtime_check   does the connector runtime on the box have what the lab code needs
                  (paramiko for SSH, Jinja2 and PyYAML for the render)? Contacts no device.
  ssh_reach       does SSH from the box reach the gate? An SSH handshake with NO login.
  device_status   ONE login, then `get system status`. Read-only.
  run_commands    ONE login, then the CLI lines it is given, one by one. It stops at the first line
                  FortiOS refuses. THIS ONE WRITES: whatever the lines say is done on the gate.
  validate_site   checks a site's values with the lab's own schema code. Contacts no device.
  render_site     the same check, then the FortiOS configuration of that site, rendered by the lab's
                  own templates. Contacts no device. The tunnel key is never in the result.
  check_device    ONE login, reads only: is this the device the site values describe, and is it in
                  its starting (day-0) state? The lab's own checks.
  config_hash     ONE login, reads only: a SHA-256 of the running configuration, made comparable.
  snapshot        ONE login. Saves the running configuration as a revision on the device.
  restore         ONE login. Loads a revision. THE DEVICE REBOOTS.
  push            ONE login. Checks the device again, takes a snapshot, renders with the real tunnel
                  key and sends the configuration line by line. THIS PROVISIONS THE SITE.
  verify          ONE login, reads only: every rendered setting on the device, tunnels, BGP, SLA, pings.

Rules built in:
  * The login lives in the connector configuration, which FortiSOAR encrypts. It is never an
    operation parameter, never logged and never part of a result or an error text.
  * The health check makes NO login. The platform runs a health check whenever the configuration
    page opens; FortiOS locks an administrator for 60 seconds after three failed logins, so a
    wrong password in the form must not turn into a lockout by itself.
  * device_status and run_commands make exactly one login attempt per call. Never call them in a
    loop, and call them with no retry.
  * No result or log line carries the address of the gate. `set psksecret`, `set password` and
    similar lines are masked in everything that is returned.
  * The address of the gate is the operation's `host` parameter, or the configuration's when the
    operation names none. A configuration is either one gate (an address and a login, as since
    0.1.0) or one customer (the values its sites share, its tunnel key, its login): the address of
    a customer's gate then comes with each call.
  * validate_site and render_site answer a refused input with ok=false and the lab's sentence in
    `refused`. They do not fail the step: a refusal is an answer.
  * FortiOS has no transaction. When run_commands stops at a refused line, every line before it
    stays applied. Take a snapshot first when the lines change a configuration.

run_commands sends its lines through fgt_ssh.py, which is the lab repository's own session code,
copied unchanged (FortiGate-SDWAN-BGP-Loopback, fortios-configs/fgt_ssh.py). The loop is the one in
that repository's push.py. See README.md beside this folder.

The schema, the templates and the Python that validates and renders are the lab's too, carried
unchanged into lab/ by scripts/carry_lab.py. lab/PIN.json names the lab commit and holds a SHA-256
per file; nothing is validated or rendered when a file no longer matches its pin.
"""
from __future__ import annotations

import base64
import hashlib
import copy
import importlib
import importlib.util
import json
import os
import platform
import re
import socket
import sys
import threading
import time

try:
    from connectors.core.connector import Connector, ConnectorError, get_logger
    logger = get_logger("dhoward-sdwan-provision")
except Exception:  # running outside FortiSOAR (a workstation test)
    import logging
    logger = logging.getLogger("dhoward-sdwan-provision")

    class Connector:  # type: ignore[no-redef]
        pass

    class ConnectorError(Exception):  # type: ignore[no-redef]
        pass

LIBRARIES = ("paramiko", "cryptography", "bcrypt", "nacl", "jinja2", "yaml")
STATUS_KEYS = {"Version": "version", "Serial-Number": "serial", "Hostname": "hostname",
               "Operation Mode": "operation_mode", "Current HA mode": "ha_mode"}
STATUS_RE = re.compile(r"(?:^|[#$] |\s)(Version|Serial-Number|Hostname|Operation Mode|Current HA mode):\s*(.*)$")
SHAPE_RE = re.compile(r"[A-Za-z0-9]")
# A seat belt against an accident, not a security control: FortiOS accepts abbreviations, and the session
# code answers a (y/n) question with yes. These lines erase a device and are never part of a provisioning run.
ERASE_RE = re.compile(r"^\s*exec\w*\s+(factoryreset\w*|formatlogdisk|erase-disk|disk\s+format)\b", re.IGNORECASE)
MAX_LINES = 5000


def _settings(config, params=None):
    """The gate to talk to. Its address is the operation's `host`, or the configuration's."""
    config = config or {}
    host = str((params or {}).get("host") or _record_value(params, "mgmtAddress") or config.get("host") or "").strip()
    if not host:
        raise ConnectorError("no FortiGate address: the operation names none, the record has no management "
                             "address, and the configuration has none")
    return {
        "host": host,
        "port": int(config.get("port") or 22),
        "username": str(config.get("username") or "").strip(),
        "password": config.get("password") or "",
        "timeout": int(config.get("timeout") or 20),
    }


def _record_value(params, field):
    """One field of the `record` parameter (a site record of the form), or None. A picklist field
    arrives as an object: its text is `itemValue`."""
    record = (params or {}).get("record")
    if isinstance(record, str):
        try:
            record = _structure(record, "record")
        except Exception:  # noqa: BLE001
            return None
    if not isinstance(record, dict):
        return None
    value = record.get(field)
    if isinstance(value, dict):
        value = value.get("itemValue")
    if value is None or str(value).strip() == "":
        return None
    return value


def _need_login(s):
    if not s["username"] or not s["password"]:
        raise ConnectorError("the configuration has no username or no password: type them into the "
                             "configuration form (they are stored encrypted), then run this again")


def _clean(text, s):
    """Take the address and the password out of any text that leaves this connector."""
    out = str(text)
    for secret in (s.get("password"), s.get("host")):
        if secret:
            out = out.replace(str(secret), "***")
    return out


def _truthy(value, default):
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off")
    return bool(value)


def op_runtime_check(config, params):
    found = {}
    for name in LIBRARIES:
        try:
            mod = importlib.import_module(name)
            found[name] = {"importable": True, "version": str(getattr(mod, "__version__", "unknown"))}
        except Exception as e:  # noqa: BLE001
            found[name] = {"importable": False, "error": type(e).__name__}
    return {
        "python": platform.python_version(),
        "executable": sys.executable,
        "libraries": found,
        "ssh_ready": found["paramiko"]["importable"],
        "render_ready": found["jinja2"]["importable"] and found["yaml"]["importable"],
        "lab": lab_pin(),
    }


def _handshake(s):
    """TCP connect and SSH key exchange, then close. No authentication is attempted."""
    try:
        import paramiko
    except Exception as e:  # noqa: BLE001
        raise ConnectorError(f"paramiko is not importable in the connector runtime: {type(e).__name__}")
    started = time.time()
    sock = None
    transport = None
    try:
        sock = socket.create_connection((s["host"], s["port"]), timeout=s["timeout"])
        transport = paramiko.Transport(sock)
        transport.start_client(timeout=s["timeout"])
        key = transport.get_remote_server_key()
        digest = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
        return {
            "reachable": True,
            "port": s["port"],
            "ssh_banner": str(transport.remote_version),
            "host_key_type": key.get_name(),
            "host_key_sha256": "SHA256:" + digest,
            "elapsed_ms": int((time.time() - started) * 1000),
            "login_attempted": False,
        }
    except ConnectorError:
        raise
    except Exception as e:  # noqa: BLE001
        port = s["port"]
        raise ConnectorError(_clean(f"no SSH handshake on port {port}: {type(e).__name__}: {e}", s))
    finally:
        try:
            if transport is not None:
                transport.close()
            elif sock is not None:
                sock.close()
        except Exception:  # noqa: BLE001
            pass


def op_ssh_reach(config, params):
    return _handshake(_settings(config, params))


def parse_status(text):
    """Read `get system status`. Over an SSH exec channel FortiOS may put its prompt (`<hostname> # `) in
    front of the first line, so a key is looked for anywhere after a prompt or a space, not only at the
    start of a line. The first hit for a key wins."""
    lines = [ln.strip() for ln in text.replace("\r", "").split("\n") if ln.strip()]
    out = {"lines": len(lines)}
    for line in lines:
        m = STATUS_RE.search(line)
        if m and STATUS_KEYS[m.group(1)] not in out:
            out[STATUS_KEYS[m.group(1)]] = m.group(2).strip()
    return out


def op_device_status(config, params):
    s = _settings(config, params)
    _need_login(s)
    try:
        import paramiko
    except Exception as e:  # noqa: BLE001
        raise ConnectorError(f"paramiko is not importable in the connector runtime: {type(e).__name__}")
    client = paramiko.SSHClient()
    # The host key it is shown is accepted, and ssh_reach reports its fingerprint. A later version pins it.
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        try:
            client.connect(s["host"], port=s["port"], username=s["username"], password=s["password"],
                           look_for_keys=False, allow_agent=False, timeout=s["timeout"],
                           banner_timeout=s["timeout"], auth_timeout=s["timeout"])
        except paramiko.AuthenticationException:
            raise ConnectorError(REFUSED)
        except Exception as e:  # noqa: BLE001
            raise ConnectorError(_clean(f"SSH connection failed: {type(e).__name__}: {e}", s))
        _stdin, stdout, _stderr = client.exec_command("get system status", timeout=s["timeout"])
        text = stdout.read().decode("utf-8", errors="replace").replace("\r", "")
    finally:
        client.close()
    out = {"logged_in": True, "login_attempts": 1}
    out.update(parse_status(text))
    if "version" not in out:
        count = out["lines"]
        shape = " / ".join(SHAPE_RE.sub("x", ln.strip())[:40] for ln in text.split("\n") if ln.strip())[:160]
        raise ConnectorError(f"logged in, but `get system status` returned no Version line ({count} lines read; "
                             f"shape of the first lines, letters and digits replaced: {shape})")
    return out


REFUSED = ("the gate refused the login. One attempt was made. FortiOS locks an administrator for 60 seconds "
           "after three failures: correct the configuration before running this again")


def _lab():
    """The lab repository's session code, beside this file. Imported late, so that runtime_check still
    answers on a box where paramiko is missing."""
    try:
        from . import fgt_ssh
    except ImportError:  # loaded by path, outside FortiSOAR
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import fgt_ssh
    return fgt_ssh


def prepare(raw):
    """Turn the `commands` parameter into the lines to send: one CLI line per line, blank lines and
    lines that start with # dropped, as the lab's push does. A list is accepted as well as a text."""
    if isinstance(raw, (list, tuple)):
        lines = [str(x) for x in raw]
    else:
        lines = str(raw or "").replace("\r", "").split("\n")
    cmds = [ln.rstrip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    if not cmds:
        raise ConnectorError("no commands were given")
    if len(cmds) > MAX_LINES:
        raise ConnectorError(f"{len(cmds)} lines are more than this operation sends in one call ({MAX_LINES})")
    erasing = [n for n, c in enumerate(cmds, 1) if ERASE_RE.match(c)]
    if erasing:
        raise ConnectorError(f"refused: line {erasing[0]} would erase the device. This operation does not send "
                             "factory resets or disk formats")
    return cmds


def op_run_commands(config, params):
    params = params or {}
    s = _settings(config, params)
    _need_login(s)
    cmds = prepare(params.get("commands"))
    stop = _truthy(params.get("stop_on_error"), True)
    line_timeout = int(params.get("line_timeout") or 20)
    lab = _lab()
    import paramiko
    hide = [s["password"]]
    started = time.time()
    try:
        session = lab.FgtSession(s["host"], s["username"], s["password"], port=s["port"], timeout=s["timeout"])
    except paramiko.AuthenticationException:
        raise ConnectorError(REFUSED)
    except Exception as e:  # noqa: BLE001  network, or no prompt after the login
        raise ConnectorError(_clean(f"no SSH session: {type(e).__name__}: {e}", s))

    results, errors, stopped_at, broke = [], 0, None, None
    try:
        for n, cmd in enumerate(cmds, 1):
            try:
                out = session.run(cmd, timeout=line_timeout)
            except Exception as e:  # noqa: BLE001  the session died or a line got no prompt back
                broke = _clean(f"line {n}: {type(e).__name__}: {e}", s)
                results.append({"n": n, "command": lab.mask(cmd, hide), "output": "", "error": True})
                break
            bad = bool(lab.ERROR_RE.search(out))
            results.append({"n": n, "command": lab.mask(cmd, hide), "output": _clean(lab.mask(out, hide), s),
                            "error": bad})
            if bad:
                errors += 1
                if stop:
                    stopped_at = n
                    for _ in range(4):      # back to the top-level prompt, as the lab's push does
                        try:
                            session.run("end")
                        except Exception:  # noqa: BLE001
                            break
                    break
    finally:
        session.close()
    return {
        "ok": errors == 0 and broke is None,
        "total": len(cmds),
        "sent": len(results),
        "not_sent": len(cmds) - len(results),
        "errors": errors,
        "stopped_at": stopped_at,
        "session_error": broke,
        "login_attempts": 1,
        "elapsed_ms": int((time.time() - started) * 1000),
        "results": results,
    }


# ---- the lab's schema and templates (lab/, carried by scripts/carry_lab.py) ----------------------

LAB_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lab")
# What a rendered configuration shows in place of a secret. These are the lab's own placeholders
# (its golden/values.fixture.yaml), so the text render_site returns for a site is byte for byte what
# the lab's golden file for the same values holds, and its SHA-256 can be compared with the lab's.
PLACEHOLDERS = {"psk": "<PSK>", "readonly_password": "<READONLY_PASSWORD>", "ztna_password": "<ZTNA_PASSWORD>"}
_LABCODE = None
_LAB_LOCK = threading.Lock()


def _load_by_path(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def lab_pin():
    """lab/PIN.json, and whether every carried file still has the SHA-256 it was pinned with."""
    try:
        with open(os.path.join(LAB_FOLDER, "PIN.json"), encoding="utf-8") as f:
            pin = json.load(f)
    except Exception as e:  # noqa: BLE001
        return {"present": False, "intact": False, "error": type(e).__name__}
    root = os.path.dirname(LAB_FOLDER)
    different = []
    for rel, want in sorted(pin.get("files", {}).items()):
        try:
            with open(os.path.join(root, *rel.split("/")), "rb") as f:
                got = hashlib.sha256(f.read()).hexdigest()
        except Exception:  # noqa: BLE001
            got = None
        if got != want:
            different.append(rel)
    return {"present": True, "intact": not different, "different": different,
            "lab_commit": pin.get("lab_commit"), "schema_version": pin.get("schema_version"),
            "files": len(pin.get("files", {}))}


def _labcode():
    """The lab's sdwan_schema and render modules. render.py imports sdwan_schema by its plain name,
    and the connector runtime is shared by every connector on the box, so both files are loaded by
    path under names of their own; the plain name is lent to render.py only while it loads."""
    global _LABCODE
    with _LAB_LOCK:
        if _LABCODE is None:
            pin = lab_pin()
            if not pin["intact"]:
                raise ConnectorError("the lab code inside this connector is not what its pin says"
                                     + (f" (changed: {', '.join(pin['different'])})" if pin.get("different") else
                                        " (lab/PIN.json is missing or unreadable)")
                                     + ": nothing is validated or rendered. Install the connector again")
            schema_mod = _load_by_path("dhoward_sdwan_lab_sdwan_schema", os.path.join(LAB_FOLDER, "sdwan_schema.py"))
            before = sys.modules.get("sdwan_schema")
            sys.modules["sdwan_schema"] = schema_mod
            try:
                render_mod = _load_by_path("dhoward_sdwan_lab_render", os.path.join(LAB_FOLDER, "render.py"))
            finally:
                if before is None:
                    sys.modules.pop("sdwan_schema", None)
                else:
                    sys.modules["sdwan_schema"] = before
            _LABCODE = (schema_mod, render_mod, pin)
    return _LABCODE


def _structure(value, what):
    """A parameter that is a mapping or a list: given as one, or as YAML or JSON text."""
    if value is None or value == "" or value == {} or value == []:
        return None
    if isinstance(value, (dict, list)):
        return copy.deepcopy(value)
    if isinstance(value, str):
        import yaml
        stripped = value.strip()
        if stripped[:1] in "{[":
            try:
                return json.loads(stripped)
            except ValueError:
                pass
            try:
                import ast
                literal = ast.literal_eval(stripped)
                if isinstance(literal, (dict, list)):
                    return literal
            except (ValueError, SyntaxError):
                pass
        try:
            return yaml.safe_load(value)
        except yaml.YAMLError as e:
            where = getattr(e, "problem_mark", None)
            at = f" (line {where.line + 1})" if where is not None else ""
            raise ConnectorError(f"{what} is not readable as YAML or JSON{at}")
    raise ConnectorError(f"{what} must be a mapping, a list, or YAML or JSON text")


def _customer(config, params):
    """The values a customer's sites share (the lab calls them the tenant): the operation's `tenant`
    when one is given, else the configuration's."""
    tenant = _structure((params or {}).get("tenant"), "tenant")
    if tenant is None:
        tenant = _structure((config or {}).get("tenant"), "the customer values in the configuration")
    if not isinstance(tenant, dict):
        raise ConnectorError("no customer values: the configuration holds none (field `Customer values`) "
                             "and the operation names none")
    return tenant


class FormRefused(Exception):
    """A record that cannot be read as a site. The text is the sentence the engineer gets."""


# The circuit groups of the form: the circuit's name in the customer's catalog, and the prefix of its fields.
FORM_CIRCUITS = (("WAN1", "wan1"), ("WAN2", "wan2"), ("5G", "fiveG"))


def site_from_record(record, schema_version):
    """The site values of a record of the module `dhoward_sdwan_sites`, in the lab's site format.
    The form is the one source of the addressing, so the run always writes the ports itself (the
    lab's `interfaces` module). Nothing is guessed: what the form leaves empty stays unstated, and
    the lab's schema says what is missing."""
    params = {"record": record}

    def text(field):
        value = _record_value(params, field)
        return None if value is None else str(value).strip()

    site = {"schema_version": schema_version, "role": "spoke", "modules": {"interfaces": True}}
    for field, key in (("name", "key"), ("hostname", "hostname"), ("lanPort", "lan_port"), ("lanIp", "lan_ip"),
                       ("lanMask", "lan_mask")):
        if text(field) is not None:
            site[key] = text(field)
    if text("siteId") is not None:
        try:
            site["site_id"] = int(text("siteId"))
        except ValueError:
            raise FormRefused(f"Site ID must be a whole number (got {text('siteId')!r})")
    circuits = []
    for name, prefix in FORM_CIRCUITS:
        port = text(prefix + "Port")
        if port is None:
            continue                      # a group with no port: the site has no such circuit
        mode = (text(prefix + "Mode") or "DHCP").lower()
        if mode not in ("dhcp", "static"):
            raise FormRefused(f"{name}: addressing must be DHCP or Static (got {text(prefix + 'Mode')!r})")
        circuit = {"name": name, "port": port, "mode": mode}
        for field, key in (("Ip", "ip"), ("Mask", "mask"), ("Gateway", "gateway")):
            if text(prefix + field) is not None:
                circuit[key] = text(prefix + field)
        circuits.append(circuit)
    site["transports"] = circuits
    vlans = []
    for n, line in enumerate(str(_record_value(params, "vlans") or "").replace("\r", "").split("\n"), 1):
        if not line.strip():
            continue
        m = re.fullmatch(r"\s*(\d+)\s*[, ]\s*(\d+\.\d+\.\d+\.\d+)\s*/\s*(\d+)\s*", line)
        if not m:
            raise FormRefused(f"VLANs, line {n}: write the VLAN number, a comma, and the FortiGate's address with its "
                              f"prefix length, for example `11, 192.168.11.1/24` (got {line.strip()!r})")
        import ipaddress
        try:
            mask = str(ipaddress.IPv4Network(f"0.0.0.0/{m.group(3)}").netmask)
        except ValueError:
            raise FormRefused(f"VLANs, line {n}: /{m.group(3)} is not a prefix length")
        vlans.append({"id": int(m.group(1)), "ip": m.group(2), "mask": mask})
    if vlans:
        site["vlans"] = vlans
    return site


def _site_inputs(params, schema_version="?"):
    site = _structure(params.get("site"), "site")
    if site is None and params.get("record") not in (None, "", {}):
        record = _structure(params.get("record"), "record")
        if not isinstance(record, dict):
            raise ConnectorError("`record` must be one site record, as a mapping")
        site = site_from_record(record, schema_version)
    if not isinstance(site, dict):
        raise ConnectorError("`site` or `record` is required: the values of one site")
    others = _structure(params.get("other_sites"), "other_sites") or []
    if not isinstance(others, list) or not all(isinstance(o, dict) for o in others):
        raise ConnectorError("`other_sites` must be a list of site mappings")
    # by key, as the lab reads a folder of site files: the order decides how two sites are named in a refusal
    sites = sorted([site] + others, key=lambda s: str(s.get("key", "")))
    stages = str(params.get("stages") or "").strip() or None
    return site, sites, stages


def _summary(ctx, stages):
    """The derived values of the site, read from what the lab hands its template."""
    if "spoke" in ctx:
        sp = ctx["spoke"]
        return {"key": sp["key"], "role": "spoke", "hostname": sp["hostname"], "site_id": sp["site_id"],
                "loopback": sp["loopback"], "lan_port": sp["lan"]["port"], "lan_cidr": sp["lan"]["cidr"],
                "circuits": [{"name": t["name"], "index": t["index"], "port": t["port"], "mode": t["mode"]}
                             for t in ctx["transports"]],
                "vlans": [{"name": v["name"], "id": v["id"], "cidr": v["cidr"]} for v in sp["vlans"]],
                "hubs": [h["key"] for h in ctx["hubs"]], "stages": stages}
    hub = ctx["hub"]
    return {"key": hub["key"], "role": "hub", "hostname": hub["hostname"], "hub_id": hub["hub_id"],
            "lan_port": hub["lan"]["port"], "lan_cidr": hub["lan"]["cidr"],
            "spokes": [s["key"] for s in ctx["spokes"]], "stages": stages}


def _checked(config, params):
    """Run the lab's whole pipeline up to the template. Returns (answer, render arguments or None)."""
    params = params or {}
    S, R, pin = _labcode()
    tenant = _customer(config, params)
    answer = {"ok": False, "refused": None, "schema_version": pin["schema_version"], "lab_commit": pin["lab_commit"],
              "site": None, "writes_interfaces": None}
    try:
        site, sites, stages = _site_inputs(params, pin["schema_version"])
    except FormRefused as e:
        answer["refused"] = str(e)
        return answer, None
    try:
        _tmpl, ctx, stages = R.context_for(tenant, sites, PLACEHOLDERS, site.get("key"), stages)
        schema = S.load_schema()
    except S.InputError as e:
        answer["refused"] = str(e)
        return answer, None
    # The values pass. What is still needed are the secrets, and here they live in the configuration.
    # Every site has tunnels, so every site needs the tunnel key (the lab takes it for granted: its
    # schema names a secret only for the stages that need another one).
    if not (config or {}).get("psk"):
        answer["refused"] = ("the configuration holds no tunnel key (field `Tunnel key`): the site's values pass, "
                             "but its configuration cannot be rendered for a device without it")
        return answer, None
    by_stage = {m["stage"]: m for m in schema["modules"] + schema.get("actions", [])}
    for letter in stages:
        for name in by_stage[letter].get("secrets", []):
            if name != "psk":
                answer["refused"] = (f"stage {letter} ({by_stage[letter]['label']}) needs {name}, and a "
                                     f"configuration of this connector holds no such secret")
                return answer, None
    answer.update(ok=True, site=_summary(ctx, stages), writes_interfaces="I" in stages)
    return answer, (R, tenant, sites, site.get("key"), stages)


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _say(answer, step, verdict):
    """Put the one sentence a person reads, and the line of the log, on an answer."""
    answer["verdict"] = verdict
    answer["log_line"] = f"{_now()}  {step}: {verdict}"
    return answer


def _derived_text(site):
    if not site:
        return ""
    lines = [f"site {site['key']} ({site['hostname']}), {site['role']}, stages {site['stages']}"]
    if site["role"] == "spoke":
        lines.append(f"site ID {site['site_id']} -> loopback {site['loopback']}")
        lines.append(f"LAN {site['lan_port']} {site['lan_cidr']}")
        lines += [f"{c['name']} on {c['port']}: {c['mode'].upper() if c['mode'] == 'dhcp' else 'static'}" for c in site["circuits"]]
        lines += [f"{v['name']} {v['cidr']}" for v in site["vlans"]]
        lines.append("hubs: " + ", ".join(site["hubs"]))
    return "\n".join(lines)


def op_validate_site(config, params):
    answer, _ = _checked(config, params)
    answer["derived_text"] = _derived_text(answer.get("site"))
    return _say(answer, "validate", "The site's values pass." if answer["ok"] else f"Refused: {answer['refused']}")


def op_render_site(config, params):
    answer, args = _checked(config, params)
    answer["derived_text"] = _derived_text(answer.get("site"))
    if args is None:
        return _say(answer, "render", f"Refused: {answer['refused']}")
    R, tenant, sites, device, stages = args
    text = R.render_site(tenant, sites, PLACEHOLDERS, device, stages)
    key = str((config or {}).get("psk") or "")
    if key and key not in PLACEHOLDERS.values() and key in text:
        raise ConnectorError("the rendered text holds the tunnel key: nothing is returned")
    answer.update(
        config=text,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        lines=len(text.splitlines()),
        commands=sum(1 for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")),
        secrets_shown_as=sorted(v for v in PLACEHOLDERS.values() if v in text),
    )
    return _say(answer, "render", f"Rendered {answer['commands']} commands (stages {stages}), SHA-256 {answer['sha256'][:12]}. "
                                  f"No device was touched.")


# ---- the run on a device: the lab's provision.py, undo.py and device_baseline.py, one login each --

_LABRUN = None


def _labrun():
    """The lab's run code (provision, undo, device_baseline), loaded like the schema code: by path,
    with the plain names they import each other by lent only while they load."""
    global _LABRUN
    S, R, pin = _labcode()
    with _LAB_LOCK:
        if _LABRUN is None:
            root = os.path.dirname(LAB_FOLDER)
            names = ("sdwan_schema", "render", "fgt_ssh", "device_baseline", "undo")
            before = {n: sys.modules.get(n) for n in names}
            try:
                sys.modules["sdwan_schema"], sys.modules["render"] = S, R
                ssh = sys.modules["fgt_ssh"] = _load_by_path("dhoward_sdwan_lab_fgt_ssh", os.path.join(root, "fgt_ssh.py"))
                B = sys.modules["device_baseline"] = _load_by_path("dhoward_sdwan_lab_device_baseline",
                                                                  os.path.join(LAB_FOLDER, "device_baseline.py"))
                U = sys.modules["undo"] = _load_by_path("dhoward_sdwan_lab_undo", os.path.join(LAB_FOLDER, "undo.py"))
                P = _load_by_path("dhoward_sdwan_lab_provision", os.path.join(LAB_FOLDER, "provision.py"))
            finally:
                for n, mod in before.items():
                    if mod is None:
                        sys.modules.pop(n, None)
                    else:
                        sys.modules[n] = mod
            _LABRUN = (P, U, B, ssh)
    return _LABRUN


def _login(s):
    """ONE login. A refused login is an answer the caller must not repeat."""
    _need_login(s)
    _P, _U, _B, ssh = _labrun()
    import paramiko
    try:
        return ssh.FgtSession(s["host"], s["username"], s["password"], port=s["port"], timeout=s["timeout"])
    except paramiko.AuthenticationException:
        raise ConnectorError(REFUSED)
    except Exception as e:  # noqa: BLE001  network, or no prompt after the login
        raise ConnectorError(_clean(f"no SSH session: {type(e).__name__}: {e}", s))


def _lab_call(s, fn, *args, **kwargs):
    """Call lab code. The lab's command-line tools end with SystemExit when a device refuses
    something; inside a connector that must be an error text, never the end of the process."""
    try:
        return fn(*args, **kwargs)
    except SystemExit as e:
        raise ConnectorError(_clean(str(e.code), s))


def _site_run(config, params, real_key):
    """What a device operation needs about the site: the validated answer, the lab's loaded site,
    the rendered text (with the real tunnel key when `real_key`), the commands, the tunnel names."""
    answer, args = _checked(config, params)
    if args is None:
        return answer, None
    S, _R0, _pin = _labcode()
    R, tenant, sites, device, stages = args
    schema = S.load_schema()
    loaded = S.load_site(schema, S.load_tenant(schema, tenant), next(d for d in sites if d.get("key") == device))
    if loaded["role"] != "spoke":
        answer.update(ok=False, refused=f"{device} is a {loaded['role']}: this solution provisions a spoke")
        return answer, None
    secrets = dict(PLACEHOLDERS, psk=str(config.get("psk"))) if real_key else PLACEHOLDERS
    rendered = R.render_site(tenant, sites, secrets, device, stages)
    masked = rendered if not real_key else R.render_site(tenant, sites, PLACEHOLDERS, device, stages)
    cmds = [ln.rstrip("\r\n") for ln in rendered.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    tunnels = sorted(set(re.findall(r'^\s*edit "(H\d+_[A-Za-z0-9]+)"', rendered, re.M)))
    pings = _structure(config.get("verify_pings"), "the ping targets in the configuration") or {}
    hubs = {h["key"]: {"bgp_lo": h["bgp_lo"], "lan": {"ip": str(pings.get(h["key"]) or "")}} for h in tenant["hubs"]}
    return answer, {"site": loaded, "stages": stages, "fortios": str(schema["meta"]["fortios"]), "rendered": rendered,
                    "sha256": hashlib.sha256(masked.encode("utf-8")).hexdigest(), "cmds": cmds, "tunnels": tunnels,
                    "hubs": hubs, "ping_targets": bool(pings) and all(h["lan"]["ip"] for h in hubs.values())}


def _arrival_port(session, lines_of):
    """Best effort: the port of the device this session arrived on. The session table names the
    device's own address the session goes to; our source port tells our row from another
    administrator's. Returns (port name or None, a note)."""
    try:
        local_port = session.client.get_transport().sock.getsockname()[1]
        rows = lines_of(f"get system session list | grep :{local_port}")
    except Exception as e:  # noqa: BLE001
        return None, f"not read ({type(e).__name__})"
    # a row on 7.6.8: PROTO EXPIRE SOURCE SOURCE-NAT DESTINATION DESTINATION-NAT, for example
    #   tcp  3599  198.51.100.7:12918  -  10.210.24.10:22  -
    addresses = set()
    for row in rows.splitlines():
        cells = row.split()
        if (len(cells) >= 5 and cells[2].endswith(f":{local_port}")
                and re.fullmatch(r"\d+\.\d+\.\d+\.\d+:\d+", cells[4])):
            addresses.add(cells[4].rsplit(":", 1)[0])
    if len(addresses) != 1:
        return None, f"not told apart ({len(addresses)} candidate addresses)"
    address = addresses.pop()
    for line in lines_of("get system interface").splitlines():
        m = re.search(r"name:\s+(\S+).*?\bip:\s+(\S+)\s+", line)
        if m and m.group(2) == address:
            return m.group(1), "read from the session table"
    return None, "the session's address belongs to no port"


def _device_checks(session, s, run, serial):
    """The lab's read-only checks, the device as it names itself, and the port the session came in on."""
    P, _U, _B, _ssh = _labrun()
    lines_of = lambda cmd: session.run(cmd, timeout=60)  # noqa: E731
    device = parse_status(lines_of("get system status"))
    checks = [{"check": c, "ok": bool(ok), "detail": _clean(str(d), s)}
              for c, ok, d in _lab_call(s, P.validate_device, session, run["site"], run["fortios"], run["stages"])]
    if serial:
        same = str(device.get("serial", "")).strip().upper() == str(serial).strip().upper()
        checks.append({"check": "serial number", "ok": same, "detail": "as stated" if same else "the device has another serial"})
    first = run["site"]["transports"][0]
    port, note = _arrival_port(session, lines_of)
    if port is not None:
        same = port == first["port"]
        checks.append({"check": "the box is logged in through the first circuit's port", "ok": same,
                       "detail": f"{port} ({first['name']})" if same else f"arrived on {port}; the first circuit ({first['name']}) is {first['port']}"})
    else:
        checks.append({"check": "the box is logged in through the first circuit's port", "ok": True,
                       "detail": f"could not be read: {note}. Taken as {first['port']}"})
    return device, checks


def _checks_text(checks):
    return "\n".join(f"{'ok  ' if c['ok'] else 'FAIL'} {c['check']}: {c['detail']}" for c in checks)


def _device_text(device):
    return f"{str(device.get('version', '?')).split(',')[0]}, serial {device.get('serial', '?')}"


def _refusal(checks):
    bad = [c for c in checks if not c["ok"]]
    if not bad:
        return None
    return ("the device is not what the site values describe, or not in its starting state: "
            + "; ".join(f"{c['check']}: {c['detail']}" for c in bad))


def op_check_device(config, params):
    params = params or {}
    answer, run = _site_run(config, params, real_key=False)
    answer.update(logged_in=False, login_attempts=0, checks=[], device=None, checks_text="", device_text="")
    if run is None:
        return _say(answer, "check", f"Refused: {answer['refused']}")
    s = _settings(config, params)
    try:
        session = _login(s)
    except ConnectorError as e:
        answer.update(ok=False, refused=str(e), login_attempts=1)
        return _say(answer, "check", f"Refused: {e}")
    try:
        device, checks = _device_checks(session, s, run, params.get("serial") or _record_value(params, "serialNumber"))
    finally:
        session.close()
    refused = _refusal(checks)
    answer.update(ok=refused is None, refused=refused, logged_in=True, login_attempts=1, checks=checks,
                  device={k: device.get(k) for k in ("version", "serial", "hostname")},
                  checks_text=_checks_text(checks), device_text=_device_text(device))
    return _say(answer, "check", "The device is the one the site describes, in its starting state. Nothing was changed."
                if refused is None else f"Refused: {refused}. Nothing was changed.")


def _comparable_hash(session, U):
    lines = U.comparable(session.run("show", timeout=300))
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest(), len(lines)


def op_config_hash(config, params):
    s = _settings(config, params)
    _P, U, _B, _ssh = _labrun()
    session = _login(s)
    try:
        digest, count = _comparable_hash(session, U)
        revisions = [i for i, _ in _lab_call(s, U.list_revisions, session)]
    finally:
        session.close()
    return _say({"ok": True, "sha256": digest, "lines": count, "revisions": revisions, "login_attempts": 1},
                "hash", f"Running configuration: {count} lines, SHA-256 {digest[:12]}.")


def _comment(params, default):
    comment = str((params or {}).get("comment") or default)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", comment):
        raise ConnectorError("`comment`: letters, digits, dot, hyphen and underscore only, at most 60 characters")
    return comment


def op_snapshot(config, params):
    s = _settings(config, params)
    _P, U, _B, _ssh = _labrun()
    comment = _comment(params, "fortisoar-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    session = _login(s)
    try:
        digest, count = _comparable_hash(session, U)
        revision = _lab_call(s, U.snapshot, session, comment)
    finally:
        session.close()
    return _say({"ok": True, "revision": revision, "comment": comment, "sha256": digest, "lines": count, "login_attempts": 1},
                "snapshot", f"Snapshot taken: revision {revision}.")


def op_restore(config, params):
    s = _settings(config, params)
    _P, U, _B, _ssh = _labrun()
    try:
        revision = int((params or {}).get("revision"))
    except (TypeError, ValueError):
        raise ConnectorError("`revision` is required: the number a snapshot returned")
    session = _login(s)
    try:
        said = _lab_call(s, U.restore, session, revision)
    finally:
        try:
            session.close()
        except Exception:  # noqa: BLE001  the device is already rebooting
            pass
    return _say({"ok": True, "revision": revision, "device_said": _clean(str(said), s), "reboots": True, "login_attempts": 1},
                "restore", f"Restore of revision {revision} sent. The device reboots.")


def op_push(config, params):
    params = params or {}
    answer, run = _site_run(config, params, real_key=True)
    answer.update(logged_in=False, login_attempts=0, pushed=False, changed=False, checks_text="", device_text="", push_text="")
    if run is None:
        return _say(answer, "push", f"Refused: {answer['refused']}")
    s = _settings(config, params)
    P, U, _B, ssh = _labrun()
    hide = [str(config.get("psk") or ""), s["password"]]
    cmds = list(run["cmds"])
    if params.get("break_at"):
        n = int(params["break_at"])
        if not 1 <= n <= len(cmds):
            raise ConnectorError(f"`break_at`: the render has {len(cmds)} commands")
        cmds[n - 1] = "set not-a-fortios-setting 1"
        answer["test_break_at"] = n
    try:
        session = _login(s)
    except ConnectorError as e:
        answer.update(ok=False, refused=str(e), login_attempts=1)
        return _say(answer, "push", f"Refused: {e}. Nothing was changed.")
    answer.update(logged_in=True, login_attempts=1, config_sha256=run["sha256"], commands=len(cmds))
    try:
        device, checks = _device_checks(session, s, run, params.get("serial") or _record_value(params, "serialNumber"))
        answer.update(checks=checks, device={k: device.get(k) for k in ("version", "serial", "hostname")},
                      checks_text=_checks_text(checks), device_text=_device_text(device))
        refused = _refusal(checks)
        if refused:
            answer.update(ok=False, refused=refused)
            # nothing was changed: this is what makes a second call harmless
            return _say(answer, "push", f"Refused: {refused}. Nothing was changed.")
        digest, count = _comparable_hash(session, U)
        comment = _comment(params, "before-provision-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
        revision = _lab_call(s, U.snapshot, session, comment)
        answer.update(snapshot_revision=revision, sha256_before=digest, lines_before=count, changed=True)

        class _Sink:                         # the lab's push writes a transcript; here it is not kept
            def write(self, _text):
                return None

        try:
            pushed = P.push_lines(session, cmds, _Sink(), hide)
        except Exception as e:  # noqa: BLE001  the session died half-way
            answer.update(ok=False, pushed=False, session_error=_clean(ssh.mask(f"{type(e).__name__}: {e}", hide), s))
            answer["push_text"] = f"The session was lost during the push: {answer['session_error']}"
            return _say(answer, "push", f"The push stopped: the session to the device was lost. Snapshot revision {revision} "
                                        f"holds the state before the push.")
        for key in ("error_command", "error_text"):
            if pushed.get(key):
                pushed[key] = _clean(ssh.mask(str(pushed[key]), hide), s)
        answer.update(push=pushed, pushed=pushed["error_line"] is None, ok=pushed["error_line"] is None)
        if pushed["error_line"] is not None:
            answer["refused"] = None
            answer["push_text"] = (f"Stopped at command {pushed['error_line']} of {pushed['of']}: {pushed.get('error_command')}\n"
                                   f"FortiOS said: {pushed.get('error_text')}\nSnapshot revision {revision} holds the state before the push.")
            return _say(answer, "push", f"The push stopped at command {pushed['error_line']} of {pushed['of']}: FortiOS refused "
                                        f"`{pushed.get('error_command')}`. Snapshot revision {revision} holds the state before the push.")
        answer["push_text"] = (f"{pushed['sent']} of {pushed['of']} commands sent in {pushed['seconds']} s, no FortiOS error.\n"
                               f"Snapshot revision {revision} holds the state before the push.")
        return _say(answer, "push", f"Pushed {pushed['sent']} commands in {pushed['seconds']} s with no FortiOS error "
                                    f"(snapshot revision {revision}).")
    finally:
        session.close()


def op_verify(config, params):
    params = params or {}
    answer, run = _site_run(config, params, real_key=True)
    answer.update(logged_in=False, login_attempts=0, proven=False, evidence_text="")
    if run is None:
        return _say(answer, "verify", f"Refused: {answer['refused']}")
    s = _settings(config, params)
    P, _U, B, _ssh = _labrun()
    site = run["site"]
    sources = {"LAN": site["lan_ip"], **{f"VLAN_{v['id']}": v["ip"] for v in site.get("vlans", [])}} if run["ping_targets"] else {}
    try:
        session = _login(s)
    except ConnectorError as e:
        answer.update(ok=False, refused=str(e), login_attempts=1)
        return _say(answer, "verify", f"Not verified: {e}")
    try:
        got = B.check_device(session, run["rendered"])
        state = P.read_state(session, run["tunnels"], run["hubs"], sources)
    finally:
        session.close()
    missing = [B.PUBLIC_IP.sub("<public>", f"[{w}] {line}") for w, line, _ in got["missing"]]
    settled = P.state_ok(state, run["tunnels"], run["hubs"])
    proven = not missing and settled
    answer.update(
        ok=proven, proven=proven, logged_in=True, login_attempts=1, config_sha256=run["sha256"],
        settings={"checked": got["checked"], "on_device": got["checked"] - len(missing), "hidden_defaults": got["confirmed"],
                  "not_on_device": [_clean(m, s) for m in missing[:40]]},
        tunnels={"expected": run["tunnels"], "up": state["tunnels_up"]},
        bgp={"expected": sorted(run["hubs"]), "established": state["bgp_established"]},
        sla={"expected": run["tunnels"], "inside": state["overlays_in_sla"]},
        pings=state["ping_received_of_3"] if sources else "not run: the configuration names no ping targets",
        overlay_settled=settled, settings_complete=not missing,
        verified_utc=_now(),
    )
    n = len(run["tunnels"])
    evidence = [f"Read back from the device at {answer['verified_utc']}:",
                f"settings: {answer['settings']['on_device']} of {got['checked']} rendered settings are on the device "
                f"({got['confirmed']} are defaults that `show` hides)",
                f"tunnels up: {len(state['tunnels_up'])} of {n} ({', '.join(state['tunnels_up']) or 'none'})",
                f"BGP established with: {', '.join(state['bgp_established']) or 'no hub'} (expected {', '.join(sorted(run['hubs']))})",
                f"overlays alive and inside the SLA: {len(state['overlays_in_sla'])} of {n}"]
    if sources:
        evidence += [f"ping from the {name} address to each hub's LAN, answers of 3: "
                     + ", ".join(f"{hub} {got_n}" for hub, got_n in sorted(per_hub.items()))
                     for name, per_hub in state["ping_received_of_3"].items()]
    else:
        evidence.append("pings: not run (the configuration names no ping targets)")
    evidence += ["not on the device: " + m for m in answer["settings"]["not_on_device"][:10]]
    answer["evidence_text"] = "\n".join(evidence)
    if proven:
        verdict = (f"Proven: {answer['settings']['on_device']} of {got['checked']} settings on the device, {n} of {n} tunnels up, "
                   f"BGP with {len(state['bgp_established'])} hubs, every overlay inside the SLA"
                   + (", pings answered from the LAN and every VLAN." if sources else "."))
    else:
        verdict = (f"Not proven yet: settings {answer['settings']['on_device']} of {got['checked']}, tunnels "
                   f"{len(state['tunnels_up'])} of {n}, BGP with {len(state['bgp_established'])} of {len(run['hubs'])} hubs, "
                   f"overlays inside the SLA {len(state['overlays_in_sla'])} of {n}.")
    return _say(answer, "verify", verdict)


OPERATIONS = {
    "runtime_check": op_runtime_check,
    "ssh_reach": op_ssh_reach,
    "device_status": op_device_status,
    "run_commands": op_run_commands,
    "validate_site": op_validate_site,
    "render_site": op_render_site,
    "check_device": op_check_device,
    "config_hash": op_config_hash,
    "snapshot": op_snapshot,
    "restore": op_restore,
    "push": op_push,
    "verify": op_verify,
}


def _safe(config):
    try:
        return _settings(config)
    except Exception:  # noqa: BLE001
        return {}


def health(config):
    """A configuration with an address: an SSH handshake, never a login. A configuration with
    customer values: the lab's own check of them. One with neither is refused."""
    has_host = bool(str(config.get("host") or "").strip())
    has_customer = _structure(config.get("tenant"), "the customer values in the configuration") is not None
    if not has_host and not has_customer:
        raise ConnectorError("the configuration has neither a FortiGate address nor customer values")
    if has_customer:
        S, _R, _pin = _labcode()
        try:
            S.load_tenant(S.load_schema(), _customer(config, {}))
        except S.InputError as e:
            raise ConnectorError(f"the customer values are refused: {e}")
    if has_host:
        result = _handshake(_settings(config))
        logger.info("dhoward-sdwan-provision health OK: %s on port %s", result["ssh_banner"], result["port"])
    return True


class DhowardSdwanProvision(Connector):
    def check_health(self, config=None):
        config = config or getattr(self, "config", None) or {}
        return health(config)

    def execute(self, config, operation, params, *args, **kwargs):
        fn = OPERATIONS.get(operation)
        if fn is None:
            raise ConnectorError(f"unknown operation {operation!r}")
        try:
            return fn(config, params or {})
        except ConnectorError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.error("dhoward-sdwan-provision %s failed: %s", operation, type(e).__name__)
            raise ConnectorError(_clean(f"{operation}: {type(e).__name__}: {e}", _safe(config)))
