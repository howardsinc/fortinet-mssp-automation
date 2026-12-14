#!/usr/bin/env python3
"""Run any script in this repository with the operator's credentials and the shared libraries in place.

    python scripts/run.py <script.py> [args...]

What it does, in this process only:
  1. puts <repo>/scripts on the import path, so a solution's build script can `from build_lib import ...`
     and `from fsr import ...` without copying those files;
  2. if FSR_URL / FSR_API_KEY are not already set, loads them from this box's credential file;
  3. makes stdout/stderr UTF-8 (Windows consoles default to cp1252 and die on the first check mark);
  4. runs the script as __main__ with the remaining arguments.

Which credential file: ONE FILE PER BOX, ~/.fortisoar/<box-id>.yaml, where <box-id> is a registry file in
box/ (for example ~/.fortisoar/my-box.yaml). Create it with `python scripts/fsr.py --setup`: the key is
typed at a hidden prompt and never passes through a chat or a command line. A machine that also works on
another FortiSOAR keeps that box's file beside it. The older single file ~/.fortisoar/target.yaml is still
read, but a file that points at a host this repository does not register is REFUSED before anything is
sent (2026-11-24: a laptop already set up for another lab's box would have sent every run there).

Why the wrapper exists: some scripts read FSR_URL / FSR_API_KEY from the environment
(scripts/connector_chain.py). The wrapper gives them the box's credential file, so no key is
ever typed on a command line.

The key is never printed, never written and never placed on a command line. Call scripts plainly:
no `VAR=... python` prefix and no trailing `&`, so the same line works in Claude Code and FortiAgent.
"""
import os
import runpy
import sys
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[1]
CFG_DIR = Path.home() / ".fortisoar"
LEGACY_FILE = CFG_DIR / "target.yaml"


def registry() -> dict:
    """{box_id: [hosts]} from the `Applies to:` line of each box/<box-id>.md. Same rule as scripts/fsr.py."""
    out = {}
    for f in sorted((REPO / "box").glob("*.md")):
        if f.stem.lower() == "readme" or f.stem.startswith("discovery-"):
            continue
        hosts = [h.strip().lower() for ln in f.read_text(encoding="utf-8", errors="replace").splitlines()
                 if ln.strip().lower().startswith("applies to:") for h in ln.split(":", 1)[1].split(",") if h.strip()]
        if hosts:
            out[f.stem] = hosts
    return out


def load_target() -> str:
    """Export FSR_URL / FSR_API_KEY for this box when the environment does not already have them."""
    reg = registry()
    known = {h for hs in reg.values() for h in hs}
    if os.environ.get("FSR_URL") and os.environ.get("FSR_API_KEY"):
        host = (urlparse(os.environ["FSR_URL"]).hostname or "").lower()
        if reg and host not in known:
            print(f"note: FSR_URL is set to {host}, which is not a box this repository registers; "
                  "continuing because you set it yourself", file=sys.stderr)
        return "environment"
    cfg_file = next((CFG_DIR / f"{b}.yaml" for b in reg if (CFG_DIR / f"{b}.yaml").exists()), None)
    if cfg_file is None and LEGACY_FILE.exists():
        cfg_file = LEGACY_FILE
    if cfg_file is None:
        return "none"
    try:
        import yaml  # pyyaml; the builder needs it anyway
    except ImportError:
        sys.exit("pyyaml is missing: pip install pyyaml")
    raw = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
    cfg = raw.get("fortisoar") or {}
    url, key = (cfg.get("url") or "").rstrip("/"), cfg.get("api_key") or ""
    if not url or not key or "<" in url or "<" in key:
        sys.exit(f"{cfg_file} is incomplete: run  python scripts/fsr.py --setup  (never paste the key in a chat)")
    host = (urlparse(url).hostname or "").lower()
    if reg and host not in known:
        sys.exit(f"{cfg_file} points at {host}, which is not a box this repository registers "
                 f"({', '.join(b + ' = ' + hs[0] for b, hs in reg.items())}).\n"
                 "Nothing was sent. That file is left as it is. Create this box's own credential file:\n"
                 "    python scripts/fsr.py --setup")
    os.environ.setdefault("FSR_URL", url)
    os.environ.setdefault("FSR_API_KEY", key)
    if not cfg.get("verify_tls", False):
        os.environ.setdefault("FSR_VERIFY", "false")
        os.environ.setdefault("PYTHONWARNINGS", "ignore")
    return cfg_file.name


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0 if len(sys.argv) >= 2 else 2
    script = Path(sys.argv[1])
    if not script.exists():
        sys.exit(f"no such script: {script}")
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    source = load_target()
    if source == "none":
        print(f"note: no credentials found (no FSR_URL/FSR_API_KEY, no credential file in {CFG_DIR}); running anyway",
              file=sys.stderr)
    for p in (str(REPO / "scripts"), str(script.resolve().parent)):
        if p not in sys.path:
            sys.path.insert(0, p)
    sys.argv = [str(script)] + sys.argv[2:]
    runpy.run_path(str(script), run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
