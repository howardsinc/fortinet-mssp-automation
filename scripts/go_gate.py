#!/usr/bin/env python3
"""Does the owner's window cover this target? Ask the file, not the owner (framework rule 2).

    python scripts/go_gate.py spoke-2        ->  GO for spoke-2: window '...'
    python scripts/go_gate.py spoke-1        ->  NO GO for spoke-1: the window says '... spoke-2 only' ...

It reads the owner's intent file, ~/.fortisoar/<box-id>.TARGET.md. The answer is GO when
  * go_act is true,
  * the window names a date, or a range of dates, that holds today
    (a single date may carry hours, "18:00-19:00 UTC", and then the time must be inside them),
  * and, when the window says "<something> only", the target is named in it.

The window is the go. On GO a session acts without asking again for each step and reports at the
end. On NO GO it says which line of the file would open the work, and carries on with what needs no
go. The owner sets go_act and the window with their own hand; an agent never edits that file.

From a script, when its author wants the same answer in code:

    from go_gate import check_go, require_go
    ok, why, window = check_go("spoke-2")
    require_go("push to spoke-2", target="spoke-2")     # exits on NO GO

Why it exists: a go given in a chat can be read as wider than it was meant. With the file, nobody
has to guess, or to ask, what the owner already wrote down.
"""
import datetime as dt
import re
import sys
from pathlib import Path

CFG_DIR = Path.home() / ".fortisoar"
DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
HOURS = re.compile(r"\b(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*UTC\b", re.IGNORECASE)


def _box_ids():
    """The boxes this repository registers: box/<box-id>.md."""
    for parent in Path(__file__).resolve().parents:
        box = parent / "box"
        if (parent / "FRAMEWORK.md").exists() and box.is_dir():
            return [f.stem for f in sorted(box.glob("*.md"))
                    if f.stem.lower() != "readme" and not f.stem.startswith("discovery-")]
    return []


def target_file(box=None):
    for b in ([box] if box else _box_ids()):
        f = CFG_DIR / f"{b}.TARGET.md"
        if f.exists():
            return f
    return None


def _value(text, key):
    m = re.search(rf"(?m)^{key}:[ \t]*(.*)$", text)
    if not m:
        return ""
    raw = m.group(1)
    quoted = re.match(r'\s*"([^"]*)"', raw)
    if quoted:
        return quoted.group(1).strip()
    return raw.split("#", 1)[0].strip()


def read_go(box=None, now=None):
    """(ok, reason, window). Anything missing or unreadable is a no, never an error."""
    f = target_file(box)
    if f is None:
        return False, f"there is no TARGET file in {CFG_DIR} for a box of this repository", ""
    text = f.read_text(encoding="utf-8", errors="replace")
    window = _value(text, "window")
    if _value(text, "go_act").lower() != "true":
        return False, f"go_act is not true in {f.name}", window
    if not window:
        return False, f"go_act is true but the window is empty in {f.name}", window
    try:
        dates = [dt.date(int(y), int(m), int(d)) for y, m, d in DATE.findall(window)]
    except ValueError:
        dates = []
    if not dates:
        return False, f"the window names no date (write 2026-11-25, or 2026-11-25 to 2026-11-30): {window!r}", window
    now = now or dt.datetime.now(dt.timezone.utc)
    first, last = min(dates), max(dates)
    today = {now.date(), now.astimezone().date()}          # the UTC date, and the date on this machine
    if not any(first <= d <= last for d in today):
        return False, f"today is outside the window {window!r}", window
    hours = HOURS.search(window)
    if hours and first == last:
        h1, m1, h2, m2 = (int(x) for x in hours.groups())
        minute = now.hour * 60 + now.minute
        if now.date() != first or not h1 * 60 + m1 <= minute <= h2 * 60 + m2:
            return False, f"the time is outside the window {window!r}", window
    return True, "", window


def check_go(target=None, box=None, now=None):
    """(ok, reason, window), with the target held against a window that says 'only'."""
    ok, why, window = read_go(box, now)
    if ok and target and re.search(r"\bonly\b", window, re.IGNORECASE) and target.lower() not in window.lower():
        return False, f"the window says {window!r}, which does not name {target!r}", window
    return ok, why, window


def require_go(what, target=None, box=None):
    """For a script whose author wants a hard stop: exit on NO GO. Returns the window text."""
    ok, why, window = check_go(target, box)
    if not ok:
        sys.exit(f"NO GO for: {what}. {why}. The owner opens it in their TARGET file (go_act and window); "
                 "an agent never edits that file.")
    print(f"go: the window {window!r} covers: {what}")
    return window


if __name__ == "__main__":
    wanted = sys.argv[1] if len(sys.argv) > 1 else None
    good, reason, win = check_go(wanted)
    print(("GO" if good else "NO GO") + (f" for {wanted}" if wanted else "") + (f": window {win!r}" if good else f": {reason}"))
    sys.exit(0 if good else 1)
