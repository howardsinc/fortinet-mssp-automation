---
name: sdwan-fortisoar
description: Deploy a new SD-WAN site through FortiSOAR, and install the solution on a FortiSOAR when it is not there yet. The site is a FortiOS 7.6.8 spoke with dynamic BGP on loopback, two hubs and ADVPN 2.0, deployed from one site file. The FortiGate can run in AWS, in another public cloud, in a private cloud or as hardware, because the run talks to FortiOS over SSH and calls no cloud's API. Proven on FortiGate-VMs in AWS. Use when someone asks to deploy, provision, onboard or ZTP an SD-WAN site, spoke or branch through FortiSOAR, to install, check or remove this solution on a FortiSOAR, to check a site's values before a deployment, or asks what a gate needs in AWS, Azure, Google Cloud, Oracle Cloud, VMware, KVM, Nutanix or on hardware. Needs a clone of the repository fortinet-mssp-automation, and this skill says how to get it.
---

# SD-WAN site deployment through FortiSOAR

An agent deploys a new SD-WAN site from one site file. FortiSOAR does the work on the FortiGate: it
validates the values, renders the FortiOS configuration, checks the device, takes a snapshot,
pushes, reads everything back, and restores the snapshot by itself when the push fails. You decide
nothing about the device. You fill in a file, run a command, wait for the proof and report what was
read back. A person watches the same run as a record in the FortiSOAR GUI.

The design is FortiOS 7.6.8 SD-WAN with dynamic BGP on loopback, two hubs and ADVPN 2.0.

## Which job

This skill has two jobs and one reference. Each job is its own file. **Read the whole file before
the first command:** it has its own steps, its own stops and its own rules.

| The person wants | Read, then follow |
|---|---|
| The solution installed on their FortiSOAR, checked, finished after an interruption, or removed | `references/install.md` |
| A site deployed, a site's values checked, or the ending of a deployment read | `references/deploy.md` |
| To know what a FortiGate needs on their platform, or whether a platform is proven | `references/platforms.md` |

If you cannot tell which job it is, ask the box. This reads only:

```
python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py
```

| It ends | Then |
|---|---|
| `RESULT: installed` | the deploy job |
| any other `RESULT` | the install job, which starts from this same check |
| no `RESULT` line | neither yet. The message says what the operator does first |

The three files are part of this skill. They are also in the clone, in
`sdwan-bgp-loopback/skills/sdwan-fortisoar/references/`: read them there if you cannot open them
from the skill.

## Where to run

Every command runs from the root of a clone of the **fortinet-mssp-automation** repository (GitHub:
`howardsinc/fortinet-mssp-automation`), release `v0.3.0` or later. The skill alone is not enough:
the tools, and the operator's access to the FortiSOAR box, come with the clone.

- If you do not know where the clone is, ask the operator for the path. Do not search the disk.
- If there is none yet, ask where to put it, then clone one release tag and nothing else:
  `git clone --branch <tag> https://github.com/howardsinc/fortinet-mssp-automation.git <folder>`,
  and `pip install -r requirements.txt` from its root. Use the newest tag unless the operator names
  another.
- The operator registers their FortiSOAR in the clone and sets up their key themselves: the three
  steps under "Register your box" in `FRAMEWORK.md`. Never ask for a key, and never print one.

Both job files say the rest.

## Any platform

The run reaches the FortiGate over SSH and talks to FortiOS. It calls no cloud's API. So the two
jobs are the same wherever the gate runs, and the platform decides only two things: how the gate
comes to exist and reaches its starting state, and a few values in the site file.

| Where the FortiGate runs | State |
|---|---|
| FortiGate-VM in AWS | **Proven.** Three deployments in November 2026, each read back from the device |
| FortiGate-VM in Azure, Google Cloud or Oracle Cloud | Not proven. No change to the jobs is expected. `references/platforms.md` lists what to check |
| FortiGate-VM in a private cloud: vSphere, KVM, Nutanix AHV, Hyper-V, OpenStack | Not proven. The same |
| A hardware FortiGate | Not proven. The same |

On a platform that is not proven, say so to the owner before the first deployment, and put into
your report what the platform needed. A platform joins the proven list with one deployment that
ends `Proven`, its date, and what was read back. `references/platforms.md` says how.

## What only people give

Having this skill gives you no access to anything. The tools stop by themselves when one of these
is missing.

| Needed | Who gives it |
|---|---|
| The word to install on a FortiSOAR | The owner of the box |
| The operator's access to the box | The operator, with `python scripts/fsr.py --setup` in their own terminal |
| The device login, the tunnel key and the customer's values | The owner, typed into a form in the FortiSOAR GUI. You never see them |
| The go for a write to a FortiGate | The owner, by hand, as a dated window in one file on the operator's machine. You never edit it |

## Rules in every job

1. **The tools name the next step, not your memory.** The install check names each install step.
   The deploy tool prints a `RESULT` line, and the job file says what each ending means.
2. **The owner's window is the go for a device write.** On `GO` you act and report at the end. On
   `NO GO` you stop and say which gate needs a window.
3. **No secret passes through you:** no API key, no device login, no tunnel key. If someone pastes
   one into the chat, say that it is now spent and has to be changed.
4. **Nothing that identifies a network goes into a transcript, a file of the repository or a
   commit:** no public address, no serial number. Each job file says which lines can hold one.
5. **One deployment at a time per gate, and no retry after `Failed`.**
6. **Say what is proven and what is not.** Nothing is described as working because it should.

## Proven, and not

| Claim | State |
|---|---|
| A new spoke on a FortiGate-VM in AWS, deployed by an agent from the deploy job | **Proven**: a coding agent on 2026-11-28, FortiAgent on 2026-11-30. About two minutes, every rendered setting read back, tunnels up, BGP with both hubs |
| The install check reads a box that has the whole solution | **Proven** on 2026-12-16 |
| An agent installs the solution on a FortiSOAR that does not have it | **Not proven.** It was installed once, by its author |
| Any platform other than AWS | **Not proven** |
| FortiSOAR other than 8.0.1, FortiOS other than 7.6.8 | Not tried |

## Where things are

| Thing | Place in the clone |
|---|---|
| The install job, the deploy job, the platforms | `sdwan-bgp-loopback/skills/sdwan-fortisoar/references/` |
| What the solution does, needs and has proven | `sdwan-bgp-loopback/README.md` |
| The rules, the box registry, the owner's window | `FRAMEWORK.md` |
| Known limits | `SECURITY.md` |
| Your record of every write | `sdwan-bgp-loopback/CHANGES.md` |
