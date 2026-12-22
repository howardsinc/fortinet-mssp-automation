"""Minimal FortiOS SSH session (paramiko) shared by push.py / verify.py.

Rules baked in:
  * ONE login attempt per call. FortiOS locks `admin` for 60 s after 3 failures from a
    source — never retry in a loop.
  * `set psksecret ...` and passwords are masked in everything we log or print, including the
    text of a timeout error.
  * Pagination is disabled per session (`config system console / set output standard`).
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import paramiko
import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
INVENTORY = REPO / "terraform" / "inventory.local.json"
SECRETS = HERE / "secrets.local.yaml"

PROMPT_RE = re.compile(r"[\w\-\.]+ (\([^\)]*\) )?[#$] ?$")
ERROR_RE = re.compile(
    r"(command parse error|value parse error|unknown action|entry not found|"
    r"node_check_object fail|command fail|return code|is in use|can not be|cannot be|"
    r"not allowed|invalid|duplicate|out of range|unset .* fail|please .* first)",
    re.IGNORECASE,
)
MASK_RE = re.compile(r"(set (?:psksecret|password|ssh-public-key\d*|passwd)\s+).*$", re.IGNORECASE | re.MULTILINE)


# FortiOS 7.6 asks for the logged-in administrator's own password before it sets another
# administrator's password (`config system admin` / `set password`).
PWD_PROMPT_RE = re.compile(r"enter current administrator password:\s*$", re.IGNORECASE)
KEY_RE = re.compile(r"^(\s*SK_\w+:\s*).*$", re.MULTILINE)  # IKE session keys in `diagnose vpn ike gateway list`


def mask(text: str, extra: list[str] | None = None) -> str:
    out = MASK_RE.sub(lambda m: m.group(1) + "***", text)
    out = KEY_RE.sub(lambda m: m.group(1) + "***", out)
    for s in extra or []:
        if s:
            out = out.replace(s, "***")
    return out


def load_secrets() -> dict:
    if not SECRETS.exists():
        raise SystemExit(f"missing {SECRETS} (admin_password + psk; gitignored)")
    return yaml.safe_load(SECRETS.read_text()) or {}


def device_host(inventory: dict, device: str, via: str | None = None) -> str:
    """Management address. A spoke answers on every transport's public IP (FortiOS replies out
    the interface the session arrived on), so `via` picks which one: WAN1 (default) | WAN2 | 5G."""
    if device in inventory.get("hubs", {}):
        return inventory["hubs"][device]["public_ip"]
    if device in inventory.get("spokes", {}):
        transports = inventory["spokes"][device]["transports"]
        if via:
            match = [t for t in transports if t["name"].lower() == via.lower()]
            if not match:
                raise SystemExit(f"{device} has no transport {via}")
            return match[0]["public_ip"]
        return transports[0]["public_ip"]
    raise SystemExit(f"unknown device {device}")


class FgtSession:
    def __init__(self, host: str, username: str, password: str, port: int = 22, timeout: int = 20):
        self.host = host
        self._password = password  # only ever sent in answer to PWD_PROMPT_RE
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        # exactly one authentication attempt
        self.client.connect(
            host, port=port, username=username, password=password,
            look_for_keys=False, allow_agent=False, timeout=timeout, banner_timeout=timeout,
            auth_timeout=timeout,
        )
        self.chan = self.client.invoke_shell(width=512, height=5000)
        self.chan.settimeout(timeout)
        self._read_until_prompt(timeout=timeout)
        # kill pagination for this session
        self.run("config system console")
        self.run("set output standard")
        self.run("end")

    def _read_until_prompt(self, timeout: float = 20.0) -> str:
        buf = ""
        answered = False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.chan.recv_ready():
                buf += self.chan.recv(65535).decode("utf-8", errors="replace")
                tail = buf.rstrip("\r\n").splitlines()[-1] if buf.strip() else ""
                if PROMPT_RE.search(tail):
                    return buf
                if "--More--" in buf[-20:]:
                    self.chan.send(" ")
                if PWD_PROMPT_RE.search(buf) and not answered:
                    answered = True  # once per command, never in a loop
                    self.chan.send(self._password + "\n")
                if re.search(r"\(y/n\)\s*$", buf):
                    # FortiOS confirmation prompt — answer yes (only purge/delete would ask)
                    self.chan.send("y\n")
            else:
                time.sleep(0.05)
        # the tail can hold a `set password` line: mask it, and never print the address
        raise TimeoutError(f"no prompt after {timeout}s; tail={mask(buf[-200:], [self._password])!r}")

    def run(self, line: str, timeout: float = 20.0) -> str:
        """Send one CLI line; return the output (echo stripped)."""
        self.chan.send(line + "\n")
        out = self._read_until_prompt(timeout=timeout)
        lines = out.replace("\r", "").split("\n")
        # drop the echo of our own command and the trailing prompt line
        if lines and lines[0].strip() == line.strip():
            lines = lines[1:]
        if lines and PROMPT_RE.search(lines[-1]):
            lines = lines[:-1]
        return "\n".join(lines).strip("\n")

    def close(self) -> None:
        try:
            self.chan.send("exit\n")
        except Exception:
            pass
        self.client.close()
