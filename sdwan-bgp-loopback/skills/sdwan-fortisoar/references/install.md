# Install the SD-WAN solution on a FortiSOAR

This is the install job of the skill `sdwan-fortisoar`. Its front door, `SKILL.md`, says which job
to read. What a FortiGate needs on each platform is in `platforms.md`, beside this file.

The install puts four things on a FortiSOAR box: a connector, its configurations, a module with its
form, and a playbook. After it, the deploy job (`deploy.md`, beside this file) can deploy a site.
**Nothing in this job logs in to a FortiGate or changes one,** so it is the same on every
platform the gates run on.

You do not work from a list in your head. One check reads the box and names the next step:

```
python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py
```

You run it, do the one thing it names, and run it again, until it says `RESULT: installed`. One
step in the middle belongs to a person: the owner types the device login and the tunnel key into
the FortiSOAR GUI. There you stop and hand over.

## What this skill can reach, and what it cannot

Having this skill gives you no access to anything. An install needs three things that only people
can give:

| Needed | Who gives it |
|---|---|
| The word to install on this box | The owner of the box. The install writes on it, and one step logs every GUI user out for about a minute |
| The operator's access to the box | The operator, with `python scripts/fsr.py --setup` in their own terminal. Never ask for a key and never print one. The install was built with a key whose role is `Full App Permissions` |
| The customer's configuration: the device login, the tunnel key, the customer values | The owner, typed into the connector's form in the FortiSOAR GUI. You never see them, and you never ask for them in a chat |

## Where to run

This skill needs a clone of the **fortinet-mssp-automation** repository on the machine (GitHub:
`howardsinc/fortinet-mssp-automation`). The skill file alone is not enough: the scripts, and the
operator's access to the box, come with the clone.

- **Change into the root of the clone before the first command.** It is the folder that holds
  `FRAMEWORK.md` and `scripts/run.py`.
- An agent whose shell starts somewhere else does that first (FortiAgent starts in a folder of its
  own for the session) and may be asked once to approve the clone's folder.
- **If you do not know where the clone is, ask the operator for the path.** Do not search the disk.
- **If the operator says there is no clone yet,** ask where to put it, then clone one release
  tag and nothing else:
  `git clone --branch <tag> https://github.com/howardsinc/fortinet-mssp-automation.git <folder>`.
  The paths in this file are those of release `v0.3.0` and later. Use the newest tag unless the
  operator names another:
  `git ls-remote --tags https://github.com/howardsinc/fortinet-mssp-automation.git` lists them.
  Then `pip install -r requirements.txt` from the root.
- **A clone that is older than `v0.3.0`** has no folder `sdwan-bgp-loopback`. Say so and stop: the operator
  updates the clone. Do not install from memory without the check.
- **The box must be registered in the clone**, and the operator's access set up: the three steps
  under "Register your box" in `FRAMEWORK.md`. Those are the operator's to do, not yours. The check
  refuses a clone with no registered box, because nothing would then guard against the wrong box.
  It also refuses when `FSR_URL` is set in the shell and names another box than the credential
  file: the operator then removes `FSR_URL` and `FSR_API_KEY` from their shell. Do not work around
  either refusal: set no `FSR_URL` yourself, and write no credential file.

Every command below is one line, typed as written, from that root. If `python` is not a command
on this machine, ask the operator which interpreter to use (`py`, `python3` or a full path) and
use that one for every command.

## Before the first write

**1. Prove the clone is whole.** No box and no device is needed:

```
python sdwan-bgp-loopback/scripts/connector_offline_test.py
```

It ends `all offline tests passed`. If it stops with `ModuleNotFoundError`, the requirements are
not installed: `pip install -r requirements.txt` from the root. If a test fails, stop: the
connector refuses to work when one of its carried files was altered, and a clone with changed
line endings is the usual cause.

**2. Read the box.**

```
python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py
```

| It ends | Exit code | Meaning |
|---|---|---|
| `RESULT: installed` | 0 | Nothing to do. Say so, and stop |
| `RESULT: not installed yet`, or `installed, with something left for the owner` | 2 | `NEXT` names the one thing that comes now, and who does it |
| `RESULT: STOP` | 3 | A state the install does not cover. Change nothing. Give the owner the whole output |
| no `RESULT` line | 1 | The check could not run, or could not read something. The message says why: no registered box, no credential file, `FSR_URL` set in the shell, a key the box refuses, or a box that is busy or does not answer. **There is no next step from such a run: run no install command** |

A read that fails never counts as "not there". While the box publishes it answers 503 for about a
minute; the check then ends with exit code 1 and says to wait.

Output that carries a `RESULT` line holds no address, no login and no key, and can go into your
report as it is. A run that ends without one can print the box's address: a line that starts
`!!`, a line with `points at`, and any traceback. Keep those out of your report, and say in your
own words what happened.

**3. Say what is about to happen, once, before you write anything.** In one message to the
operator:

- what will be created on the box: the connector `DHOWARD SD-WAN Provision`, the module `DHOWARD
  SD-WAN Sites` with three picklists and a role grant, and the playbook `DHOWARD > SD-WAN >
  Provision site` in the collection `DHOWARD - SD-WAN Provisioning`;
- that the module step logs every GUI user out for about a minute;
- what the owner will be asked to type in the GUI, so they can have it ready: the customer values,
  the tunnel key, an administrator login for the gates, and the address of each gate;
- anything the check noted, for example another FortiSOAR version than 8.0.1.

If the request you were given is the owner's own ask to install on this box, go on. If it came
from someone else, or you cannot tell, wait for the owner's word. That word covers the whole
install: do not ask again for each step.

## The loop

**Run the check. Do what `NEXT` names. Run the check again.** Say in one line what each command
writes before you run it.

| `NEXT` says | You |
|---|---|
| `NEXT (agent)` | run the commands it lists, in that order, and read the ending of each in the table below. Once it may say to wait a minute and check again: do that, once |
| `NEXT (owner)` | stop. Hand over what it lists (see "The owner's step"). Go on when the owner says it is done |
| `STOP` | stop. Change nothing, and run no install command. Report the output to the owner |

The steps, in the order the check will name them:

| Step | Command | It went well when | Writes on the box |
|---|---|---|---|
| The connector | `python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py install` | it prints `2 install   -> 200` or `201`, then `3 find` with the version. **On a box with no configuration yet it then stops at `4 config` with exit code 1, and names a configuration that is missing. That is the expected ending.** Then run the check, whatever `3 find` said about `active` and `status`: the check tells you whether the box has taken the connector, or to wait. Run this step only when the check names it, which is only when the connector is not on the box: on a box that already has a configuration named `spoke-2` it would go on to an SSH handshake with that gate | the connector |
| The connector's own check | `python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py lab` | the last line is `rung 2 on the box: all checks passed`, exit code 0. The check names it until the module is built; run it once in a sitting. **If it does not pass, stop: the owner is not asked to type anything for a connector that fails its own check** | one configuration named `golden-fixture`, with a made-up key, which it removes again |
| The configurations | none: the owner's step | the check no longer says `NEXT (owner)` | the owner, in the GUI |
| The module, 1 | `python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py plan` | it lists 36 fields and ends `already staged: False; already live: False` | nothing |
| The module, 2 | `python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py build` | the last line is `built`. It waits for the box to register the module: give the command a time limit of fifteen minutes. Then run the check | three picklists, the module, a publish, a role grant |
| The module's test | `python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py smoke` | `the typed values kept = True`, the second record `refused`, `record deleted`, exit code 0. The check names it together with the playbook, as the first of three commands. **Without that ending no playbook is built** | one record, which it deletes again |
| The playbook, 1 | `python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py --dry-run` | it prints `36 steps, 35 routes`. The warning that the trigger has no filter is the design: the playbook starts on every new site record | nothing |
| The playbook, 2 | `python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py` | the read-back line ends `-> OK`, with `steps 36/36 routes 35/35 trigger_ok=True isActive=True` | the collection and the playbook, active |
| The end | `python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py`, then `python scripts/run.py sdwan-bgp-loopback/scripts/site_deploy.py list` | `RESULT: installed`, and the list answers `no site record` | nothing |

Two of these leave nothing behind for the check to read: the connector's own check (`lab`) and
the module's test (`smoke`). So the check names them itself, at the only moments they belong:
`lab` for as long as the module is not built, and `smoke` right before the playbook, when no
playbook is on the box. You never have to remember whether they ran: run them when the check
names them. Repeating `lab` in a later sitting does no harm.

The order differs from `sdwan-bgp-loopback/README.md` in two places. There the connector's own check is
step 3, after the configurations. Here it runs before them: it needs no configuration, and a
connector that fails it should not cost the owner their typing. And the README lists `smoke` at
the end of step 4, where the check names it at the start of step 5: the same moment, after the
module and before the playbook. The check's `NEXT` lines keep the README's step numbers.

## The owner's step

When the check says `NEXT (owner)`, give the owner this, with the lines the check printed, and then
stop. Do not offer to do any of it another way.

```
In the FortiSOAR GUI, open the connector "DHOWARD SD-WAN Provision" and add two kinds of configuration.

1. One named exactly  sdwan-lab  (the name is fixed in this release):
     Customer values   the text of sdwan-bgp-loopback/examples/customer-values.yaml, with your own values
     Tunnel key        the pre-shared key of your overlay
     Username          an administrator on the gates
     Password          its password
     SSH port          22, unless your gates listen elsewhere
     Ping targets      optional: one address behind each hub, for example  hub-1: 10.0.0.10
     FortiGate address leave it empty

2. One for each FortiGate you want to deploy to, named as you will call the gate (for example spoke-2):
     FortiGate address where this FortiSOAR reaches the gate's SSH port
     everything else   leave it empty

Save both, and tell me when it is done. Tell me also the names you gave the gates, and how you
want to be named in the change log. The next step logs GUI users out for about a minute, so I
wait for your word: "done" is also your word for that.
```

- The name of a gate's configuration is the name the owner later uses in their window and you
  later give with `--gate`.
- The owner's "done" is their word for the logout of the module step. Say that it starts now,
  and go on without asking again.
- When the owner says it is done, run the check with those names:
  `python scripts/run.py sdwan-bgp-loopback/scripts/install_check.py --gate <gate> [--gate <gate> ...]`.
  It says which fields are filled, never what is in them, and it has the box validate the
  customer values. If something is missing it says `NEXT (owner)` again and names the field: pass
  that on. If the box does not accept the customer values, the check does not repeat the box's
  sentence, because that sentence can quote a value: the owner reads it on the configuration's
  health check in the GUI.
- If the customer's configuration holds a FortiGate address, the check asks the owner to empty
  that field. With an address in it the box's validation would reach out to that gate, so the
  check leaves it out.
- You may help the operator with the layout of a copy of `customer-values.yaml`, saved **outside
  the repository**, if they ask. Leave placeholders where the hubs' public addresses go: the
  operator types those in themselves, so that they do not pass through a chat. The tunnel key and
  the login are never yours to handle. If someone pastes one into the chat, say that it is now
  spent and has to be changed.
- Without ping targets a deployment can still end `Proven`, and its evidence says that the pings
  were not run. Without a gate's configuration a site file has to state the gate's address itself.

## When a step does not end well

| You see | What it means | What you do |
|---|---|---|
| `the check could not read ...`, with the advice to wait | the box is busy, most often with a publish | wait a minute and run the check again. Run no install command in between. If it says the same three times, stop |
| `the check could not read ...`, with `The key may not read that` | the operator's key lacks a permission the check needs | stop. The owner looks at the role of the operator's key. The install was built with `Full App Permissions` |
| `!! 401`, or the check says `The box refuses the key` | the operator's key is wrong, expired or revoked | stop. The operator gets a new key, removes their credential file for this box (`~/.fortisoar/<box-id>.yaml`) and runs `python scripts/fsr.py --setup` again: it does not overwrite a file that is there. Do not retry |
| `!! connect timeout` | the box does not answer, or this machine may not reach it | stop and say so. **That line prints the box's address: keep it out of your report** |
| `points at ..., which is not a box this repository registers` | the credential file on this machine is for another FortiSOAR. Nothing was sent | stop. The operator runs `python scripts/fsr.py --setup` for this box. **The line names two hosts: keep it out of your report** |
| a Python traceback from any command | the command broke off. It may have written, or not | keep the traceback out of your report: it can hold the box's address. Run the check, and say what it says |
| `2 install   ->` with any other number than 200 or 201 | the box did not take the connector | stop. Report the line |
| `3 find      NOT in the connector list after install` | the same | stop. Run the check once after a minute, and report what it says |
| a `FAIL` line from `connector_test.py lab` | the connector on this box does not render what the tests expect | stop. Report the `FAIL` lines. Do not go on to the owner's step |
| `a configuration named golden-fixture already exists` | an earlier `lab` run was interrupted | the owner deletes that one configuration in the GUI. Then run `lab` again |
| `staging refused` | the box did not accept the module's definition | stop. Report the line |
| `the module was not registered within 6 minutes` | the publish is slow, or it failed | wait five minutes and run the check. If it then names `build` again, run `build` once more. If that fails too, stop |
| `built, but the role grant is still to do` | this key may not change a role | run the check. It says `NEXT (owner)`: a person makes the one grant in the GUI |
| `create refused` from `smoke`, with 403 | this key may not create a site record. The key may work under another role than `Full App Permissions`, the one the build grants | **stop, and build no playbook.** Run the check: when the box refuses this key the site records, it says `NEXT (owner)` with the grant to make. If it does not say so, hand the owner the line of `smoke` and stop all the same |
| `smoke` ends with any other exit code than 0 | a record was not kept as typed, or a second record with the same key was accepted | stop, and build no playbook. Report its lines |
| the read-back line of the playbook ends `-> MISMATCH`, exit code 2 | the playbook on the box is not complete | **do not build again.** Run the check: it says `STOP` and what the owner can do |
| `... exists: already built` | the file of an earlier build is in this clone | run the check: it names the command that clears it. Never delete that file by hand while a playbook is on the box |
| your shell ended a command before it finished | the box may or may not have taken the write | run the check. It is the only thing that knows |

## Rules

1. **The check names the next step, and you run no install command it did not name.** Three of
   them are not safe to repeat: `connector_test.py install` installs over whatever is there,
   `build_site_module.py build` publishes again and logs GUI users out again, and
   `build_provision_playbook.py` does not look for a playbook that is already on the box. Built
   twice, every new site record would start two runs on the same gate.
2. **`smoke` comes before the playbook, and has to pass.** The check names it as the first command
   of the playbook step. If it does not end with exit code 0, build no playbook. And never run
   `smoke` once a playbook exists: every new record starts the playbook.
3. **No device.** An install logs in to no FortiGate. Do not run `connector_test.py status` or
   `connector_test.py run`, any step of `run_from_box.py`, or a deployment, to "test" the install:
   `run` writes whatever it is given to a gate and asks no window. The first deployment is a job
   for the deploy job (`deploy.md`), inside the owner's window.
4. **No secret passes through you.** Not the API key, not the device login, not the tunnel key.
   Do not open the credential file, and do not read a connector's configuration yourself: the
   check does, and prints only which fields are filled.
5. **Nothing that identifies a network in a transcript, a file of the repository or a commit.**
   The check prints none. `python scripts/fsr.py --check` prints the box's address: do not run it
   for show.
6. **Only the objects of this solution.** They carry the prefix `DHOWARD` and the customer name
   `sdwan-lab`. Do not rename them: the connector, the playbook and the tools find each other by
   these names. Touch nothing else on the box.
7. **Announce a write before you make it, and write the sitting down afterwards.**

## Write it down, and report

`sdwan-bgp-loopback/CHANGES.md` gets one row for the sitting, added at the bottom:

| Cell | For an install |
|---|---|
| When (UTC) | the time of the first write |
| MACD (move, add, change, delete) | `Add` |
| Object | the connector with its version, the module, the three picklists, the playbook and its collection. The configurations by name, and that the owner made them |
| Change | the commands you ran, in order |
| Why | who asked for the install |
| By | the operator and the machine, as the earlier rows of the file write it. The row marked `(example)` is not one. If there is no earlier row, use the name the owner gave you at their step |
| Evidence | the lines of the last check, and the endings of `lab`, `smoke` and the playbook's read-back |

Then report in plain words: what is on the box now, the lines of the last check, what the owner
did, and what is not proven (below). Say which gates have a configuration, and that a deployment
still needs the owner's window.

## Remove it again

Only on the owner's word, and say first what goes with it: every site record, the configurations
with their logins and the tunnel key, and one more logout of the GUI users.

```
python scripts/run.py sdwan-bgp-loopback/scripts/build_provision_playbook.py --remove
python scripts/run.py sdwan-bgp-loopback/scripts/build_site_module.py remove
python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py uninstall
```

In that order: the playbook first, so that nothing starts on a record while the rest goes. Do not
remove anything while a site record shows a run in progress. The empty collection `DHOWARD - SD-WAN
Provisioning` stays on the box: the owner deletes it in the GUI. Then run the check: the
connector, the module and the playbook say `missing`. Write the row in `CHANGES.md` with `Delete`.

## What this skill does not do

- **Register the box or create the operator's key.** `FRAMEWORK.md`, "Register your box".
- **Type the configurations.** The login and the tunnel key go from the owner's hands into the
  form. A script for the configurations is planned, not built.
- **Create or prepare a FortiGate, or the hubs.** `sdwan-bgp-loopback/README.md` says what a gate needs
  before a site can be deployed on it, and `platforms.md` what that means in AWS, in another
  cloud, in a private cloud and on hardware.
- **Deploy a site.** That is the deploy job, `deploy.md`.
- **Upgrade a box that runs another version of the connector, or repair a playbook.** The check
  says `STOP` there, and the owner decides.
- **Use another prefix or another customer name.** A setting for that is planned.

## Proven

| Claim | State |
|---|---|
| The install commands create a working solution | **Proven once**, by the author, on one FortiSOAR 8.0.1, in November 2026. There the configurations were written through the API by a lab script |
| The check reads a box that has the whole solution | **Proven** on 2026-12-16 on the author's box, from this repository's layout: `RESULT: installed`, exit code 0. `build_site_module.py plan` and the playbook's `--dry-run` ran from this layout the same day and wrote nothing |
| The check's other answers: an empty box, each half-finished state, each `STOP`, a busy box, a refused key | Proven by `python sdwan-bgp-loopback/scripts/install_check_offline_test.py` only: 59 checks against stand-in answers, with no box |
| An agent installs on a box that does not have the solution, from this file | **Not proven.** Nobody has run this skill, or the install commands, on a second FortiSOAR |
| Customer values typed into the GUI form | **Not proven.** The check has the box validate them afterwards and says whether the box accepts them |
| A key with a narrower role than `Full App Permissions`; a FortiSOAR other than 8.0.1 | Not tried |

If you are the first to run this on a second box, say so in your report, and report every line
that did not match this file.

## Where things are

| Thing | Place |
|---|---|
| The check | `sdwan-bgp-loopback/scripts/install_check.py` |
| The install, step by step, for a person | `sdwan-bgp-loopback/README.md`, "Install it on your FortiSOAR" |
| The connector's form, field by field | `sdwan-bgp-loopback/connector/README.md` |
| The customer values, commented | `sdwan-bgp-loopback/examples/customer-values.yaml` |
| The rules, the box registry, the window | `FRAMEWORK.md`, `box/README.md` |
| Known limits | `SECURITY.md` |
| Every write on the box | `sdwan-bgp-loopback/CHANGES.md` |
| Deploying a site once this is done | `sdwan-bgp-loopback/skills/sdwan-fortisoar/references/deploy.md` |
| What a gate needs on each platform | `sdwan-bgp-loopback/skills/sdwan-fortisoar/references/platforms.md` |
