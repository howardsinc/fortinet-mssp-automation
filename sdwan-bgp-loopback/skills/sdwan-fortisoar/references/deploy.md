# Deploy a new SD-WAN site through FortiSOAR

This is the deploy job of the skill `sdwan-fortisoar`. Its front door, `SKILL.md`, says which job
to read. The run talks to FortiOS over SSH and calls no cloud's API, so these steps are the same
wherever the FortiGate runs. What differs by platform is in `platforms.md`, beside this file.

You write one site file. One command turns it into a site record on FortiSOAR, and the playbook
`DHOWARD > SD-WAN > Provision site` does the rest: it validates the values, renders the FortiOS
configuration, checks the device, takes a snapshot, pushes, reads everything back, and restores the
snapshot by itself when the push fails. You wait for the final status and report it.

A person sees the same record in the GUI (left menu, `DHOWARD SD-WAN Sites`): the values, the
status, the verdict, the log, the configuration and the evidence. The agent deploys; the form is how
people watch. A person can also deploy from that form. That is their own approval, it asks no
window, and it is not part of this skill.

## What this skill can reach, and what it cannot

Having this skill gives you no access to anything. A deployment needs three things that only people
can give, and the tool stops by itself when one is missing:

| Needed | Who gives it |
|---|---|
| A FortiSOAR with the `sdwan-bgp-loopback` solution installed | The owner of the box. The install job, `install.md` beside this file, walks an agent through it |
| The operator's access to that box | The operator, with `python scripts/fsr.py --setup` in their own terminal. Never ask for a key and never print one |
| The owner's window for the FortiGate | The owner, by hand, in one file on the operator's machine. An agent never edits it |

## Where to run

This skill needs a clone of the **fortinet-mssp-automation** repository on the machine (GitHub:
`howardsinc/fortinet-mssp-automation`). The skill file alone is not enough: the tool, and the
operator's access to the box, come with the clone.

- **Change into the root of the clone before the first command.** It is the folder that holds
  `FRAMEWORK.md` and `scripts/run.py`.
- An agent whose shell starts somewhere else does that first (FortiAgent starts in a folder of its
  own for the session) and may be asked once to approve the clone's folder.
- **If you do not know where the clone is, ask the operator for the path.** Do not search the disk.
- **If the operator says there is no clone yet,** ask where to put it, then clone one release
  tag and nothing else. The paths in this file are those of release `v0.3.0` and later; use the
  newest tag unless the operator names another:
  `git clone --branch <tag> https://github.com/howardsinc/fortinet-mssp-automation.git <folder>`.
  The operator then registers the box and sets up their access: the three steps under "Register
  your box" in `FRAMEWORK.md`. Those are theirs to do, not yours.

Every command below is one line, typed as written, from that root. The tool runs through
`scripts/run.py`, which brings the operator's access to the box:

```
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py <step> ...
```

The steps are `template`, `check`, `deploy`, `access`, `status`, `list` and `remove`.

## Before you start

| Check | How | If it fails |
|---|---|---|
| This machine reaches the box, and the solution is on it | the tool's `list` step answers (`no site record` is fine) | no credential file: the operator creates it with `python scripts/fsr.py --setup`; never ask for a key or print one. Anything else: stop, the solution is installed by the owner of the box |
| The owner's window covers the gate | `python scripts/go_gate.py <gate>` says `GO` | you can still run `check`. For `deploy`, tell the owner which gate needs a window. Never edit their file |
| The FortiGate is in its starting state | you cannot and need not check this yourself: `deploy` on a gate that is not ready ends `Refused` after one read-only login and names the check that failed | see "The starting state". Do not reset a gate to find out |

`<gate>` is the FortiGate by the name the owner's window uses, and it is also the name of the
connector configuration on the box that holds the gate's address. The site key is the name of the
site and can be anything.

## The steps

**1. Write the site file.** The tool's `template` step prints one to fill in. Save it outside every
repository, for example `~/.fortisoar/sites/<key>.yaml`: it can hold a public address.

| Key | What to write |
|---|---|
| `key` | the site's short name: lower-case letters, digits, hyphens. One record per key |
| `hostname` | the FortiGate's host name |
| `site_id` | any free whole number. It decides the loopback address, nothing else needs to match it |
| `mgmt_address` | where FortiSOAR reaches the gate by SSH: the public address of the WAN1 port. **Leave it out for a gate the box already knows**: with `--gate <gate>` the tool reads the address from the box, and your machine needs none. **An address in the file wins over the gate's own:** the run then goes to the address in the file, whatever `--gate` says. The template prints this line with a placeholder address: delete the line for a gate the box knows |
| `serial` | optional, recommended for a real site: the run refuses a device with another serial |
| `lan_port`, `lan_ip`, `lan_mask` | the LAN port and the FortiGate's address on it. Always static, any private subnet. **On a cloud gate it must be the address the cloud gave that port** (`platforms.md`) |
| `transports` | the circuits, WAN1 first. **DHCP is the default: a name and a port, nothing more.** A static circuit adds `mode: static`, `ip`, `mask`, `gateway`. Names: `WAN1`, `WAN2`, `5G` |
| `vlans` | optional. VLANs on the LAN port: `id`, and the FortiGate's `ip` and `mask` in each. On a public cloud read `platforms.md` first: the gate gets the interfaces, the cloud's network may not carry the tags |

`sdwan-bgp-loopback/examples/site-12.yaml` is a complete file as the author's lab deployed it. Its LAN
address belongs to that lab's gate: change it for yours.

**2. Check the values. No device is touched.** The tool needs the management address even here.

```
# a gate the box already knows: the file states no address
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py check --site <file> --gate <gate>

# a site whose file states mgmt_address
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py check --site <file>
```

The tool says where it took the address from and never prints it.

`RESULT: Rendered` means the values are good; the derived values (loopback, circuits, VLAN names)
are printed. `RESULT: Refused` comes with a sentence that names the value to change. Fix the file
and run it again as often as needed.

`check` writes on the box: it creates the site's record with action `Render only`. See "A record of
this site already exists" for what happens to an earlier one.

**3. Deploy. This writes to the FortiGate.**

```
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py deploy --site <file> --gate <gate>
```

`--gate` is always required here. The tool asks the owner's window first and
stops on `NO GO`. Then it repeats the check, creates the record with action `Provision`, and prints
each status it sees: Validating, Pushing, Verifying. It looks every five seconds, so a status that
passes faster is not printed. A run that ends `Proven` takes about two minutes, one that rolls back
about three. Do not start a second run while one is going.

The tool waits up to three minutes for the check and then up to nine for the deployment
(`--patience <seconds>` sets the nine). Then it gives up with exit code 5 while the playbook carries
on. Give the command a time limit of more than twelve minutes. If your shell ends the command
first, nothing is lost: the playbook finishes on the box. Read the result with the `status --key
<key>` step. Do not deploy again; a second deploy stops by itself while a run is in progress.

**4. Read the ending and act on it.**

| `RESULT` | Exit code | What happened | What you do |
|---|---|---|---|
| `Proven` | 0 | every rendered setting was read back, the tunnels are up, BGP is established with both hubs, and pings from the LAN and each VLAN answer. When the customer's configuration names no ping targets, the pings are not run and the evidence says so | report it: the evidence lines are printed. Say so when the pings were not run |
| `Refused` | 2 | nothing was changed. The values, the login or the device did not pass; the verdict says which | values: fix the file. A device that is "not in its starting state", or a login that was refused: that is the gate, not the file. Tell the owner; do not push again and do not reset a gate on your own |
| `Rolled Back` | 3 | FortiOS refused a command in the middle. The playbook restored the snapshot (the gate rebooted) and read the hash back | copy the verdict into your report first: it has FortiOS's message and the command, and the next run replaces the record. Fix the site file, then deploy again |
| `Failed` | 4 | the gate's state is not confirmed: a restore that could not be read back, or a push that never came up | **stop.** Do not submit again. Report the record's log to the owner |
| no final status | 5 | the tool stopped waiting; the playbook may still be running | the tool's `status --key <key>` step, about once a minute, until the status is final. Do not submit again before that. Still not final 15 minutes after the deployment started: treat it as `Failed`, stop, and report to the owner |
| no `RESULT` line | 1 | the tool stopped before it created anything: a missing file, address or option, a `NO GO`, or a record that is in the way | the message says which |

**5. Hand the site over.** After `Proven`, give the operator the way to look for themselves:

```
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py access --key <key>
```

It prints the link to the site's record in FortiSOAR, which shows the box's address, and for the
FortiGate itself the address of its GUI with the admin port, the SSH port and the name of the
administrator. It reads the admin port
from the gate with one read-only login through the box. It never prints a password: the operator
has it. **Put what it prints at the end of your report, as it is.**

This is the one step that prints the gate's address and the box's address, and the operator is the
only reader it is meant for. Not the change log, not a commit, not a file. If the operator is sharing their screen or
recording, ask before you run it.

**6. Write it down.** `sdwan-bgp-loopback/CHANGES.md` gets one row per sitting that wrote on the box, added
at the bottom. It names every record the sitting created or replaced. Its seven cells:

| Cell | For a deployment |
|---|---|
| When (UTC) | the time of the push. For a sitting without one: the time of its first write |
| MACD (move, add, change, delete) | `**Device write**` for a deployment. Otherwise what the sitting did to records: `Add`, `Delete`, or both |
| Object | the gate, the snapshot revision, the site key and its main values; the record on the box |
| Change | the steps you ran, for example `site_deploy.py deploy` |
| Why | who asked for the site, and the window line `scripts/go_gate.py` printed |
| By | the operator and the machine, written as the earlier rows of the file write it. If there is no earlier row, ask the operator how they want to be named |
| Evidence | the result, the time it took, the verdict and the evidence lines. And how the gate was left |

Then report in plain words: the result, the evidence, anything that is not proven, and last the
hand-over lines of step 5.

## A record of this site already exists

One site key holds one record. `list` shows them all; `status --key <key>` prints one.

| The earlier record ended | `check` and `deploy` do this |
|---|---|
| `Rendered`, `Refused` or `Rolled Back` | replace it without asking, because it left nothing on a gate. What it said is printed first. If the record is not yours, pick another key or ask |
| `Proven` or `Failed` | stop. A `Proven` record of a gate that has since been put back into its starting state is history: when the owner says so, or the last rows of `CHANGES.md` show the reset, `remove --key <key>` it or deploy with `--replace`. If you cannot tell, ask. A `Failed` record: only on the owner's word |
| a run in progress | stop. Wait for it |

`remove --key <key>` deletes a record and touches no gate. `--force` also removes a record that is
stuck in progress: only on the owner's word, because its run may have changed the gate.

## The starting state

The run refuses a gate that is not in it, after one read-only login. A gate is in its starting
state when:

- it runs FortiOS 7.6.8 and its licence is valid;
- FortiSOAR reaches it by SSH on the WAN1 port, and the administrator login of the customer's
  connector configuration (`sdwan-lab`) works on it;
- the WAN1 port is what the site file says: on DHCP with a lease and a default route, or static with
  the stated address and a default route through the stated gateway;
- it has no IPsec tunnel and no BGP configured;
- its serial is the one in the site file, when the file states one.

The run writes everything else itself: the other WAN ports, the LAN port, the VLANs, the loopback,
the tunnels to both hubs, BGP, SD-WAN and the policies. The WAN1 port is checked and never
re-addressed, because the session rides on it. The hubs need no change for a new spoke.

Bringing a gate into this state is not part of this skill. It goes back to the owner.

## Rules

1. **The window is the go.** `deploy` asks `scripts/go_gate.py` itself. On `GO`, act and report at
   the end without asking again for each step. On `NO GO`, stop and say which gate needs a window.
   The owner sets that file with their own hand; an agent never edits it.
2. **Do not log in to the gate yourself.** The playbook logs in once per step, and FortiOS locks
   an administrator for 60 seconds after three failed logins.
3. **One deployment at a time per gate, and no retry on `Failed`.** A `Refused` or `Rolled Back`
   run left the gate as it was; a `Failed` one did not prove that.
4. **A site is deployed once.** A second `Provision` for a gate that already has tunnels ends
   `Refused`.
5. **Nothing secret in a transcript or a commit.** Apart from the `access` step, which hands the
   gate's address and the link to the record to the operator, the tool prints no public address,
   and never a serial. A connect timeout prints the box's address: keep that line out of your report.
   Do not print the site file's management address, a key, a password or a token, and do not commit
   a site file that states a management address. `python scripts/fsr.py --check` prints the box's
   address: do not run it for show, and keep that line out of what you report.
6. **Only the gate you were given.** The hubs and the other sites are not targets of this skill.
   The window checks the gate's name, not its address: for a gate the box knows, the site file
   states no `mgmt_address`.

## What this skill does not do

- **Install the solution on a FortiSOAR.** That is done once, on the owner's word. The install job,
  `install.md`, is for that.
- **Create the FortiGate.** `platforms.md` says what a gate needs on each platform. The virtual machine or the box, its licence, its public address and the
  rule that lets FortiSOAR reach it by SSH come first and are the owner's call.
- **Start from a factory default.** A gate fresh from the factory does not have the administrator
  login the box uses and may have no licence. Bringing it to the starting state is not automated
  and not proven here.
- **More than one customer.** Version one has one, `sdwan-lab`: its hubs, its tunnel key and its
  login are a configuration of the connector on the box.
- **Change or remove a deployed site,** or deploy a hub.

## Practise on a test gate

Only when the owner asks you to practise, on a gate they name, inside their window. Each of these
writes to the gate.

A gate keeps configuration revisions, and every deployment saves one first: the record's snapshot
revision is a copy of the state that deployment started from. Restoring a revision puts the gate
back to that state. The gate reboots, which takes about two minutes.

```
# which revisions does the gate hold, and what is the hash of its running configuration?
# (one read-only login)
python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py hash --device <gate>

# put the gate back to a revision the owner names (THE GATE REBOOTS)
python scripts/run.py sdwan-bgp-loopback/scripts/run_from_box.py restore --device <gate> --revision <N>

# deploy a site on it
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py deploy --site <file> --gate <gate>
```

**Only reset a gate when you were asked to.** When the owner says a gate is ready, it is: deploy.
When they ask for a site and do not say to put the gate back afterwards, leave the site in place
and say so in your report.

**A revision number is not a permanent name.** A gate keeps a limited number of revisions (the
lab's gates keep the 20 newest), and the oldest is deleted when a new one is saved. Each restore
prints the configuration's hash: the owner knows which hash their starting state has.

## Proven

Every run below was on FortiGate-VMs in AWS. No other platform has been tried: `platforms.md`
keeps that list.

All of this was proven on the author's lab: two hubs and a test spoke, FortiGate-VM 7.6.8 in AWS,
FortiSOAR 8.0.1.

2026-11-28: an agent that had never seen this solution deployed the new site `site-12` (site ID 12,
both WANs on DHCP, two VLANs) from the first version of this file alone. `Proven` in 126 seconds:
548 commands, 301 of 301 settings read back, 4 of 4 tunnels, BGP with both hubs, pings from the LAN
and both VLANs.

2026-11-29: with the gate's address taken from the box, `check` and a whole deployment of the site
`site-123` (site ID 123, one VLAN): `Proven` in 121 seconds, 534 commands, 293 of 293 settings,
4 of 4 tunnels, BGP with both hubs, pings from the LAN and the VLAN. The same day a second agent
ran `list`, `remove` and `check` from this file.

2026-11-30: **FortiAgent ran this skill** from an import of this file and a five-line request. It
found the clone, wrote the site file for `site-123`, checked it, stopped on `NO GO`, and once the
owner had opened the window it deployed: `Proven` in 121 seconds, with the same evidence. The step
`access` was added afterwards and run against that site.

Not proven through this tool: a static WAN, a single-circuit site, a 5G circuit, and the `Rolled
Back` and `Failed` endings (the playbook's own tests cover `Rolled Back`). Not proven at all: this
edition of the file, with its new folder names, run by a fresh agent; and the solution installed on
a second FortiSOAR.

## Where things are

| Thing | Place |
|---|---|
| The tool | `sdwan-bgp-loopback/scripts/site_deploy.py` |
| What the solution does, needs and has proven; how it is installed | `sdwan-bgp-loopback/README.md` |
| Every write on the box and on a gate | `sdwan-bgp-loopback/CHANGES.md` |
| The connector the playbook calls, operation by operation | `sdwan-bgp-loopback/connector/README.md` |
| The window, and how the owner opens it | `scripts/go_gate.py`, `FRAMEWORK.md` |
