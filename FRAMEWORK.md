# Framework: how work is done in this repository

This repository holds solutions that an AI agent runs for an engineer against a live FortiSOAR.
A solution writes to real devices, so the rules come before the tools. Every script here expects
them, and this file is also how the scripts find the root of the repository: do not remove it.

## The three parties

| Party | What they do |
|---|---|
| **The owner** | The person who answers for the FortiSOAR box and the devices behind it. Opens a window for device writes, by hand, in one file |
| **The operator** | The engineer at the keyboard. Holds an API key for the box. May be the owner |
| **The agent** | Claude Code, FortiAgent or similar. Runs the scripts with the operator's access, and never holds a secret |

## The rules

1. **Verify effects, never responses.** An HTTP 200 or a task id proves nothing. Read back the
   record the run should have changed, and for a device, read the device.
2. **An agent's write to a device needs the owner's window.** The owner sets two lines in
   `~/.fortisoar/<box-id>.TARGET.md` (see "The window" below). `python scripts/go_gate.py <target>`
   answers `GO` or `NO GO`. On `GO` the agent acts without asking again for each step and reports
   at the end. On `NO GO` it stops and says which target needs a window. **An agent never edits
   that file.** The window is asked by the tools an agent runs. A person who acts in the FortiSOAR
   GUI is not asked: that is their own approval.
3. **Secrets live in one file per box on each machine**, `~/.fortisoar/<box-id>.yaml`, created with
   `python scripts/fsr.py --setup`. The key is typed at a hidden prompt. It is never printed, never
   copied, never put on a command line, and never pasted into a chat. A key that was seen in a
   chat, a log or a page is spent: rotate it. Device logins are typed into the connector's
   configuration form in the FortiSOAR GUI, which stores them encrypted.
4. **Announce a write before making it,** and write it down afterwards: one row in the solution's
   `CHANGES.md` for every sitting that wrote on the box or on a device.
5. **Script first.** Anything built on the box is built by a script in the solution's folder, so it
   can be rebuilt and reviewed. Logic lives in Python, in a connector operation or a script.
   Playbooks stay thin.
6. **One deployment at a time per device, and no retry on a failed run** whose result is not
   confirmed. Stop and show the owner the record's log.
7. **Nothing that identifies a network goes into this repository:** no public address, no serial
   number, no key, no login. Site files that state an address live outside it.

## Register your box

Once a box is registered here, the scripts refuse to send anything to any other FortiSOAR. That
is on purpose: a machine set up for one box must never run against another by accident.

**Register before anything else.** With no entry in `box/` there is no such guard: the scripts
then read the single file `~/.fortisoar/target.yaml` if the machine has one, whatever box it
names. And `go_gate.py` answers `NO GO` for every target, so nothing can be deployed.

1. Write `box/<box-id>.md` for your FortiSOAR. `box/README.md` has the three lines it needs.
   The file is git-ignored here, because it names your box's address.
2. Run `python scripts/fsr.py --setup` in your own terminal and type the URL and the API key at the
   prompts. It then tests the key against the box and prints the box's URL, its version and the
   names of its appliance users.
3. Run `python scripts/fsr.py --check`. It prints the box, the URL, the owner and `key: present`,
   never the key. Keep that output out of anything you share: it shows the box's address.

`--setup` writes `verify_tls: false` into the credential file, because a lab FortiSOAR usually
has a self-signed certificate. `SECURITY.md` says what that means and what else is not checked.

Do not set `FSR_URL` or `FSR_API_KEY` in your shell. `scripts/run.py` keeps values it finds there,
with a note, even for a box that is not registered. Some scripts would then follow them while the
others follow the credential file.

## The window

The owner creates `~/.fortisoar/<box-id>.TARGET.md` on the machine that runs the scripts, with
these two lines:

```
go_act: true
window: "2026-12-15 to 2026-12-16, spoke-2 only"
```

- `go_act` must be `true`.
- `window` must name a date, or a range of dates, that holds today. Today is the UTC date or the
  date on the machine: either one counts.
- Hours are read only when the window names one date and the hours end in `UTC`, for example
  `2026-12-15 18:00-19:00 UTC`. A range of dates is open for whole days.
- When the window says `<target> only`, only a target named on that line gets a `GO`. **A window
  without the word `only` opens every target.**
- The target is looked for as text on the line, so `spoke-2` is also found in `spoke-21`. Give
  your gates names that do not contain one another.
- The window names a gate. It does not check an address: `SECURITY.md` says what follows from that.

Anything missing or unreadable is a `NO GO`, never an error. The scripts also call this file the
owner's TARGET file.

## Running things

```
python scripts/run.py <script> [arguments]
```

`scripts/run.py` loads the box's credential file into the process and puts `scripts/` on the import
path. Call scripts plainly: no `VAR=value python` prefix and no trailing `&`, so the same line works
in every agent. Run every command from the root of the clone.

## The shape of a solution

Each solution is one folder at the root, and stands on its own:

| In the folder | What it is |
|---|---|
| `README.md` | What the solution does, what it needs, how to install and run it, what is proven and what is not |
| `skills/<skill-id>/` | The skill an agent follows, and the folder that is published to a skill marketplace. `SKILL.md` is the front door: what the solution does, which job to read, the rules. `references/` holds one file per job |
| `scripts/` | The deterministic tools the agent calls, and the scripts that build the solution on a box |
| `connector/` | The FortiSOAR connector, when the solution has one |
| `tests/` | Tests that run with no box and no device |
| `CHANGES.md` | Your record of every write this solution made on your box and your devices |

A claim in a README or a skill is either **proven**, with the date and what was read back, or it is
listed under what is not proven. Nothing is described as working because it should.
