# sdwan-bgp-loopback: deploy an SD-WAN spoke through FortiSOAR

An agent deploys a new SD-WAN site from one site file. FortiSOAR does the work on the FortiGate:
it checks the values, renders the FortiOS configuration, takes a snapshot, pushes, reads everything
back, and restores the snapshot by itself when the push fails. A person watches the same run as a
record in the FortiSOAR GUI.

The design is FortiOS 7.6.8 SD-WAN with dynamic BGP on loopback, two hubs and ADVPN 2.0. The test
gates are FortiGate-VMs in AWS.

**Where the FortiGate runs is not part of the run.** FortiSOAR reaches the gate over SSH and talks
to FortiOS. It calls no cloud's API. So the gate can be a FortiGate-VM in AWS, in another public
cloud or in a private cloud, or a hardware FortiGate. Only AWS is proven so far:
`skills/sdwan-fortisoar/references/platforms.md` keeps the list, says what a gate needs on each platform, and how
a platform gets onto it.

## What it can do today

| Step | What happens | Touches the FortiGate? |
|---|---|---|
| Check a site file | The values are validated and the full FortiOS configuration is rendered. The record ends `Rendered` or `Refused`, with the sentence that names the value to change | No |
| Check the device | One read-only login: version, licence, the WAN1 port, no tunnels and no BGP yet, the serial when the file states one | Reads only |
| Snapshot | The running configuration is saved as a revision on the gate | A revision is added |
| Push | The configuration goes in line by line and stops at the first line FortiOS refuses | **Yes** |
| Verify | Every rendered setting is read back. Tunnels, BGP with both hubs, SLA and pings from the LAN and each VLAN are checked | Reads only |
| Roll back | If the push stops, the snapshot is restored, the gate reboots, and the configuration hash is compared with the one before | **Yes** |
| Hand over | Prints the link to the site's record and the address of the gate's GUI, for the operator | One read-only login |

A site can have one to three circuits (`WAN1`, `WAN2`, `5G`), each on DHCP or static, and any
number of VLANs on the LAN port.

## What it does not do yet

- **Create the FortiGate-VM.** The gate, its licence, its public address and the rule that lets
  FortiSOAR reach it by SSH have to exist first.
- **Start from a factory default.** Every run so far started from a prepared day-0 snapshot.
- **Deploy a hub.** The hub template is inside the connector, and `render_site` renders a hub's
  configuration, but this release only provisions spokes onto hubs that already run this design.
- **Change or remove a site that is already deployed.**
- **More than one customer on one box.** Version one has one, the connector configuration named
  `sdwan-lab`.

## What is proven, and what is not

| Claim | State |
|---|---|
| A new spoke on a FortiGate-VM 7.6.8 in AWS, both WANs on DHCP, one or two VLANs | **Proven three times** on the author's lab in November 2026. Each run ended `Proven` in about two minutes: 534 to 548 commands, every rendered setting read back, 4 of 4 tunnels, BGP with both hubs, pings from the LAN and each VLAN |
| An agent that had never seen the solution deploys from the skill file alone | **Proven** on 2026-11-28 with a fresh coding agent and on 2026-11-30 with FortiAgent, both from the author's working copy. This repository's edition of the skill has not been run by a fresh agent yet |
| The rollback | Proven by the playbook's own tests. Not yet through the agent's tool |
| The offline test suite | 127 checks pass from a fresh clone of this repository, with no box and no device |
| Running from this repository's layout against a box | **Not proven.** The scripts are the author's working copy with new folder paths and reworded comments. From this layout only the offline suite, the playbook's dry run (36 steps, 35 routes) and the window check have run |
| Installing the solution on a second FortiSOAR from this repository alone | **Not proven.** It was built once, on one box, by its author. The steps under "Install it" follow the code; nobody has run them on a second box |
| Typing the customer's configuration into the GUI form | **Not proven.** On the author's box it was written through the API by a lab script |
| The install check, `install_check.py` | On a box that has the whole solution: **proven** on 2026-12-16 on the author's box, from this layout (`RESULT: installed`). An empty box, the half-finished states, the stops, a busy box and a refused key: by its offline test only, 59 checks with stand-in answers |
| An agent installs from the skill's install job | **Not proven.** The job file is written from the code and from the one install the author did. Nobody has run it on a box that lacks the solution |
| A FortiGate anywhere but in AWS: another public cloud, a private cloud, hardware | **Not proven.** Nobody has run it there. The run itself has nothing that belongs to one platform; `skills/sdwan-fortisoar/references/platforms.md` lists what to check |
| A static WAN, a single-circuit site, a 5G circuit, through the agent's tool | Not proven |
| FortiSOAR versions other than 8.0.1, FortiOS versions other than 7.6.8 | Not tried |

## What you need

| Need | Detail |
|---|---|
| A FortiSOAR | 8.0.1. An API key for the operator. The solution was built and run with a key whose role is `Full App Permissions`; a narrower role has not been worked out. Building the module logs GUI users out for about a minute |
| Two hubs | Already running this design, reachable from the new site's circuits. A new spoke needs no change on them. This repository does not build them yet |
| A FortiGate-VM for the new site | FortiOS 7.6.8, licensed, in its starting state (below), with SSH open to FortiSOAR on its WAN1 port |
| An administrator login on that gate | Typed into the connector's configuration in the FortiSOAR GUI. It never passes through this repository or an agent |
| The customer's values | The AS number, the loopback ranges, the two hubs and the circuit names: `examples/customer-values.yaml` is a commented example. And the tunnel key, which is typed into its own field |
| Python 3.10 or newer on the operator's machine | `pip install -r requirements.txt` from the root of the repository. Developed on 3.13 |

**The starting state.** A gate is ready when it runs FortiOS 7.6.8 with a valid licence, FortiSOAR
reaches it by SSH on the WAN1 port, the WAN1 port is what the site file says (DHCP with a lease and
a default route, or the stated static address), and it has no IPsec tunnel and no BGP configured.
The run writes everything else. A gate that is not ready is refused after one read-only login, and
the record names the check that failed.

## Install it on your FortiSOAR

Do the three steps under "Register your box" in `FRAMEWORK.md` first. Then run each command from
the root of the repository. **Every step below writes on your box.** None of them touches a
FortiGate.

**An agent can do this with you.** Give it the skill, the folder `skills/sdwan-fortisoar/`, and ask it to install
the solution. Its install job runs the steps below and stops at step 2, which is yours.

**Where does my box stand?** This reads the box, writes nothing, and names the next step:

```
python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py
```

A read that fails ends it with exit code 1 and names no install step: it never takes a busy box or a refused
key for an empty one. Run it before you start and after anything that was interrupted. Three steps are not safe to
repeat blindly: step 1 installs over whatever is there, the `build` of step 4 publishes again,
and the build of step 5 does not look for a playbook that is already on the box. Built twice,
every new site record would start two runs on the same gate.

1. **The connector.** Packs the folder `connector/dhoward-sdwan-provision` and installs it.

   ```
   python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py install
   ```

   On a box that has no configuration for the connector yet, the script installs the connector,
   prints `3 find` with its version, and then stops at `4 config` with exit code 1, because there
   is no configuration to check. That is expected: the next step creates the configurations. The
   message names `spoke-2`, which is the default of `--device`.

2. **The configurations**, in the FortiSOAR GUI, on the connector `DHOWARD SD-WAN Provision`:

   | Configuration name | Fill in |
   |---|---|
   | `sdwan-lab` | **Customer values**: the text of `examples/customer-values.yaml` with your own values. **Tunnel key**. **Username** and **Password** of the administrator on the gates. **SSH port**. Optional, **Ping targets**: one address behind each hub, for example `hub-1: 10.0.0.10`. Leave **FortiGate address** empty |
   | one per gate, named as you will call it, for example `spoke-2` | **FortiGate address**: where the box reaches the gate's SSH port. Nothing else |

   The name `sdwan-lab` is fixed in this release. The name of a gate's configuration is the name
   you give with `--gate`, and the name the owner's window uses. Without ping targets a run can
   still end `Proven`, and its evidence says that the pings were not run.

3. **Check the connector on the box.** No device is contacted. It makes one configuration named
   `golden-fixture` with a made-up tunnel key, renders the six golden configurations, replays the
   inputs that must be refused, and removes the configuration again.

   ```
   python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py lab
   ```

4. **The module**, which is the form and the record for a site.

   ```
   python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py plan
   python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py build
   python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py smoke
   ```

   `plan` writes nothing. `build` publishes the module, which logs GUI users out for about a
   minute, and grants the role `Full App Permissions` on it. If your key may not change a role, the
   script says so, and a person makes that one grant in the GUI. `smoke` creates one record, reads
   it back and deletes it. Run it before step 5: once the playbook exists, every new record
   starts it.

5. **The playbook.** It needs the configuration `sdwan-lab` of step 2.

   ```
   python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py --dry-run
   python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py
   ```

   The dry run prints a warning that the trigger has no filter. That is the design: the playbook
   starts on every new site record. The build writes `sdwan-bgp-loopback/built-provision-site.json`, which
   is git-ignored, and refuses to run a second time while that file exists.

6. **Check.** The list answers `no site record`. If the module is missing, or the key may not read
   it, the command stops and says so.

   ```
   python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py list
   ```

Write one row in `CHANGES.md` for the sitting.

To remove the solution again: `build_provision_playbook.py --remove`, `build_site_module.py remove`,
then `connector_test.py uninstall`, which also removes the configurations with their logins.
Removing the module publishes again, so GUI users are logged out once more. The empty collection
`DHOWARD - SD-WAN Provisioning` stays on the box: delete it in the GUI.

## Run it

Give your agent the skill, the folder `skills/sdwan-fortisoar/`, and ask for a site. Its deploy job tells it every
step. By hand, the same thing is four commands:

```
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py template
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py check  --site <file> --gate <gate>
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py deploy --site <file> --gate <gate>
python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py access --key <site key>
```

`deploy` asks the owner's window first and stops on `NO GO`. `FRAMEWORK.md` says how the owner
opens one.

**The form deploys too.** A person can create a site record in the GUI, under `DHOWARD SD-WAN
Sites`. Saving it with action `Provision` starts the same run. Saving the form is that person's
approval: the window is not asked. Whoever holds a role with create permission on the module can
do this, and the build grants the module to `Full App Permissions`.

| The record ends | Exit code | Meaning |
|---|---|---|
| `Proven` | 0 | Every setting was read back, the tunnels are up, BGP is established with both hubs, and the pings answer. Without ping targets in the customer's configuration the pings are not run, and the evidence says so |
| `Rendered` | 0 | A check: the values are good, nothing was touched |
| `Refused` | 2 | Nothing was changed. The values, the login or the device did not pass |
| `Rolled Back` | 3 | FortiOS refused a command. The snapshot was restored and read back |
| `Failed` | 4 | The gate's state is not confirmed. Stop and read the record's log |

## The names on the box

The connector, the module and the playbook carry the author's prefix, because these are the exact
objects that were proven:

| Object | Name |
|---|---|
| Connector | `dhoward-sdwan-provision`, shown as `DHOWARD SD-WAN Provision` |
| Module | `dhoward_sdwan_sites`, shown as `DHOWARD SD-WAN Sites` |
| Picklists | `DHOWARD SD-WAN Status`, `DHOWARD SD-WAN Action`, `DHOWARD SD-WAN Addressing` |
| Playbook | `DHOWARD > SD-WAN > Provision site`, in the collection `DHOWARD - SD-WAN Provisioning` |
| Customer configuration | `sdwan-lab` |

A setting for your own prefix is planned. Until it exists, do not rename them by hand: the
connector, the playbook and the tool find each other by these names.

## Where the device code comes from

The folder `connector/dhoward-sdwan-provision/lab/` holds the schema, both templates and the
provisioning, verify and undo code of the author's reference design, a private repository. They are
carried unchanged, and `lab/PIN.json` records a SHA-256 for each file. The connector renders nothing
when a carried file no longer matches its pin, so do not edit those files in place.
`connector/README.md` has more on this.

## How it was built

The scripts speak of design rungs. Each rung was proven on the author's box before the next one
was started:

| Rung | What it proved | Script here |
|---|---|---|
| 0 | The connector runtime and the SSH path from the box to a gate | `connector_test.py install` |
| 1 | How long one connector operation may run: 300 seconds return cleanly | not shipped |
| 2 | The reference design's code inside the connector, with no device: the golden renders and the refused inputs | `connector_test.py lab` |
| 3 | The read-only device check | `run_from_box.py check` |
| 4 | The undo, from the box: snapshot, one harmless change, restore, compare the hashes | `run_from_box.py undo` |
| 5 | The push and the verify, from the box, and a broken push that rolls back | `run_from_box.py provision` |
| 6 | The module and its form | `build_site_module.py` |
| 7 | The playbook: one record, the whole run | `build_provision_playbook.py` |
| 8, 9 | Refusals and the rollback through the record, and DHCP circuits from the form | not shipped |
| 10 | The agent's route: a site file, no GUI | `site_deploy.py` and the skill |

## What is in this folder

| Path | What it is |
|---|---|
| `skills/sdwan-fortisoar/SKILL.md` | The skill's front door: which job to read, the platforms, the rules that hold in every job. This folder is what gets published to a skill marketplace |
| `skills/sdwan-fortisoar/references/install.md` | The agent's instructions for installing the solution on a box |
| `skills/sdwan-fortisoar/references/deploy.md` | The agent's instructions for deploying a site |
| `skills/sdwan-fortisoar/references/platforms.md` | What a gate needs in AWS, in another cloud, in a private cloud and on hardware; which platforms are proven |
| `scripts/site_deploy.py` | The agent's tool: `template`, `check`, `deploy`, `access`, `status`, `list`, `remove` |
| `scripts/connector_test.py`, `build_site_module.py`, `build_provision_playbook.py` | Install the solution on a box |
| `scripts/install_check.py` | Reads where the installation stands on the box and names the next step. Writes nothing |
| `scripts/run_from_box.py` | Single device operations through the box. `restore` and `hash` work on any gate the box has a configuration for. The other steps read a local checkout of the reference design, which you do not have |
| `scripts/connector_offline_test.py` | 127 checks with no box and no device: `python sdwan-bgp-loopback/scripts/connector_offline_test.py` |
| `scripts/install_check_offline_test.py` | 59 checks of the install check, with no box: `python sdwan-bgp-loopback/scripts/install_check_offline_test.py` |
| `connector/` | The connector, and `README.md` with its configurations and each operation |
| `examples/site-12.yaml` | A site file as the lab deployed it. The LAN address is the lab's: change it for your gate |
| `examples/customer-values.yaml` | The customer values, commented, with documentation addresses |
| `tests/lab-golden/` | Fixtures for the offline tests: the lab's customer values, sites and the expected hashes |
| `CHANGES.md` | Your record of every write on your box and your gates |

## Next

1. Install on a second FortiSOAR from this repository alone, a script for the configurations, and
   a setting for the prefix.
2. Create the FortiGate-VM and license it, so a site starts from nothing: AWS first, then one
   platform at a time. The install and the deployment do not change with the platform.
3. Deploy a hub.
