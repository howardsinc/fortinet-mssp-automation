# Fortinet MSSP Automation

Solutions that an AI agent runs for an engineer, through FortiSOAR, against real Fortinet devices.

Each solution pairs two things:

- **Deterministic tools.** Scripts, a FortiSOAR connector and a thin playbook. They validate, take a
  snapshot, act, read the result back, and undo by themselves when a step fails.
- **A skill file.** Plain instructions that tell an agent (Claude Code, FortiAgent or similar) which
  tool to call, in what order, and where to stop.

The agent decides nothing about the device. It fills in a file, runs a command, waits for the proof
and reports what was read back. A person watches the same run as a record in the FortiSOAR GUI.

## Solutions

| Folder | What it does | State |
|---|---|---|
| [`sdwan-bgp-loopback/`](sdwan-bgp-loopback/README.md) | Deploys a new SD-WAN spoke (FortiOS 7.6.8, dynamic BGP on loopback, two hubs, ADVPN 2.0) onto existing hubs, from one site file. The gate is reached over SSH, so it can run in any cloud or be hardware | Spoke deployment proven on the author's lab in AWS. Installing on a second FortiSOAR is not proven yet |

Each solution's README says exactly what is proven, with dates and what was read back, and lists
what is not.

## Start here

1. Read [`FRAMEWORK.md`](FRAMEWORK.md). It is short: the rules, how to register your FortiSOAR, and
   how the owner opens a window for device writes.
2. Install what the scripts need: `pip install -r requirements.txt`.
3. Give your agent the solution's skill: the folder `<solution>/skills/<skill-id>/`. Its `SKILL.md`
   is the front door, and it sends the agent to the install job or to the job itself. Or open the
   solution's README and follow "Install it on your FortiSOAR" by hand.
4. Ask for the job.

Run the offline tests at any time. They need no FortiSOAR and no device:

```
python sdwan-bgp-loopback/scripts/connector_offline_test.py
python sdwan-bgp-loopback/scripts/install_check_offline_test.py
```

## Layout

```
FRAMEWORK.md       the rules, and the marker for the root of the repository
SECURITY.md        known limits, and how to report a problem
scripts/           shared: credentials (fsr.py), the runner (run.py), the window (go_gate.py)
box/               the registry entry for your FortiSOAR (yours stays on your machine)
sdwan-bgp-loopback/         one folder per solution: README, skills, scripts, connector, tests
```

## Safety, in short

- Once you register your FortiSOAR in `box/`, the scripts refuse a credential file that points at
  any other box.
- The API key is typed at a hidden prompt and never appears in a chat, a command line or a file here.
- An agent's deployment needs the owner's dated window, set by hand. Without a registered box there
  is no window, and the answer is `NO GO`.
- A person who saves the site form in the FortiSOAR GUI with action `Provision` also starts a
  deployment. That is their own approval, and no window is asked there.
- Every run is judged by what was read back from the device, never by a response code.

[`SECURITY.md`](SECURITY.md) lists what the tools do not check.

## Licence and affiliation

Apache License 2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). [`SECURITY.md`](SECURITY.md) lists
the known limits and says how to report a problem.

This is an independent automation reference. It is not an official Fortinet product or release, and
it is not endorsed by or affiliated with Fortinet, Inc. in an official capacity. Test it in a lab
before you point it at anything that matters.
