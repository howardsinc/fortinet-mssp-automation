# The connector: dhoward-sdwan-provision

FortiGate over SSH from FortiSOAR, and the SD-WAN provisioning run behind it. Version 0.3.0. The
playbook of this solution calls it, and any other playbook on the box can.

Every operation that contacts a FortiGate logs in once. The login and the tunnel key live in the
connector's configuration, which FortiSOAR stores encrypted. They are never an operation parameter
and never written into this repository: a person types them into the form in the FortiSOAR GUI.

## The configurations

A configuration of this connector is one of two things. The same form serves both.

| Kind | Named | Fill in | Leave empty |
|---|---|---|---|
| **A customer** | `sdwan-lab` in this release | `Customer values`, `Tunnel key`, `Username`, `Password`, `SSH port`, and optionally `Ping targets` | `FortiGate address`: each site brings its own |
| **A gate** | as you call the gate, for example `spoke-2` | `FortiGate address`: where the box reaches the gate's SSH port | everything else |

| Field | What it holds |
|---|---|
| `FortiGate address` | The address the box reaches a gate's SSH port on. Used when an operation names no address |
| `SSH port` | 22 unless the gate listens elsewhere |
| `Username`, `Password` | An administrator on the gates. The password is stored encrypted. The health check never uses it |
| `Timeout (s)` | For one SSH step. 20 by default |
| `Customer values` | The values every site of one customer shares, as YAML or JSON: the AS number, the loopback ranges, the two hubs, the circuit names. `../examples/customer-values.yaml` is a commented example |
| `Tunnel key` | The IPsec pre-shared key of the customer's overlay. Stored encrypted. No operation returns it: a rendered configuration shows `<PSK>` in its place |
| `Ping targets` | Optional. One address behind each hub, as YAML or JSON: `hub-1: 10.0.0.10`. `verify` pings each of them from the site's LAN address and from each VLAN. Without them the pings are not run, and the evidence says so |

The health check of a gate's configuration is an SSH handshake. It never logs in, because
FortiSOAR runs health checks by itself and FortiOS locks an administrator for 60 seconds after
three failed logins. The health check of a customer's configuration validates the customer values
and contacts no device.

## The operations

| Operation | What it does | Logs in? | Changes the gate? |
|---|---|---|---|
| `runtime_check` | reports the Python version of the connector runtime, whether paramiko, Jinja2 and PyYAML import, and whether the carried files match their pin | no device contact | no |
| `ssh_reach` | an SSH handshake with the gate, then close. Returns the SSH banner and the host key fingerprint | no | no |
| `device_status` | one login, then `get system status` | once | no |
| `run_commands` | one login, then the CLI lines it is given, one by one. Stops at the first line FortiOS refuses | once | **yes, whatever the lines say** |
| `validate_site` | checks a site's values against the schema. Returns what is derived: the loopback, the stages, the addressing of each circuit | no device contact | no |
| `render_site` | the same, then the site's FortiOS configuration from the templates, with `<PSK>` in place of the tunnel key, and its SHA-256 | no device contact | no |
| `check_device` | is this the device the site describes, is it in its starting state, and did the box come in through the first circuit's port? | once | no |
| `config_hash` | a SHA-256 of the running configuration, made comparable, and the revisions on the gate | once | no |
| `snapshot` | saves the running configuration as a revision on the gate | once | a revision is added; no setting changes |
| `restore` | loads a revision | once | **yes: the gate reboots** |
| `push` | the checks of `check_device` again, then a snapshot, then the configuration line by line with the real tunnel key. Stops at the first line FortiOS refuses | once | **yes: this provisions the site** |
| `verify` | reads back every rendered setting, the tunnels, BGP, the SLA and the pings | once | no |

**How they answer.** A refused input, a device that does not fit and a login the gate refuses are
answers, not failed steps: `ok` is false and `refused` holds the sentence. Each operation also
returns `verdict` (one sentence), `log_line` and the texts a site record shows, so a playbook needs
no logic of its own.

**Where the values come from.** A site is given as `site` (the site format of the reference
design, with its `schema_version`) or as `record`: a whole record of the module
`dhoward_sdwan_sites`, which `site_from_record` in `connector.py` turns into site values. The gate's
address is the operation's `host`, else the record's management address, else the configuration's.

**FortiOS has no transaction.** When `run_commands` or `push` stops at a refused line, every line
before it stays applied. `push` takes its own snapshot first, and the playbook restores it. If you
call `run_commands` yourself with lines that change a configuration, take a `snapshot` first.

## The carried code

The schema, both templates and the code that validates, renders, provisions, verifies and undoes
come from the author's reference design for this SD-WAN, a private repository. They sit in `lab/`,
and the SSH session code in `fgt_ssh.py`, unchanged. `lab/PIN.json` names the commit they were
taken from and holds a SHA-256 for each of the nine files.

- **Do not edit those files.** The connector validates and renders nothing when a carried file no
  longer matches its pin, and `runtime_check` reports it.
- **They must keep Unix line endings.** `.gitattributes` at the root of this repository sees to
  that on Windows.
- Comments inside them name files of the reference design that are not in this repository:
  `check_golden.py`, `push.py`, `verify.py`, `METHOD.md` and others. `connector.py` names
  `scripts/carry_lab.py`, the author's tool that carries the files in. None of them is needed to
  run the connector.

## What was proven on the author's box

FortiSOAR 8.0.1, connector runtime Python 3.12.15, FortiGate-VM 7.6.8 in AWS, on 2026-11-25.

| Question | Answer |
|---|---|
| Do the libraries load inside a connector? | Yes, with no requirements file: paramiko 3.5.1, Jinja2 3.1.6, PyYAML 6.0.1 |
| Does the box keep the `lab/` folder with its templates and schema? | Yes. All nine carried files match their pin on the box |
| Is the render on the box the reference design's? | Yes. Two hubs, two spokes and both DHCP variants give the golden SHA-256, and the 28 inputs the design refuses are refused with its sentences |
| Do the multi-line fields work? | `Customer values` and `Ping targets` were written through the API and read by the connector. **They have not been typed into the GUI form** |
| Can a customer's configuration have no address? | Yes. Its health check validates the customer values and contacts no device |
| Does a login from the box work? | Yes. The handshake takes about 50 ms, and the host key equals the one a workstation sees |
| Does a refused line stop a run? | Yes. With a wrong command as line 2 of 3: stopped at line 2, the FortiOS error returned, line 3 not sent |
| Does the device check work from the box? | Yes. On a gate that already runs a site: refused, "4 tunnel(s), BGP configured", in under 2 seconds. On a gate in its starting state: every check passed |
| Does the undo work from the box? | Yes: snapshot, one harmless address object, restore. The hash after equals the hash before. SSH closed 29 s after the restore and answered again after 45 s |
| Has the box provisioned a site? | Yes. `push` on a gate in its starting state: 530 commands in 27 s with no FortiOS error. `verify` read 291 of 291 settings, and after 92 s 4 of 4 tunnels, BGP with both hubs, SLA and pings. With both WANs static: 558 commands, 305 of 305. With both WANs on DHCP: 548 commands, 301 of 301 |
| Does a failed push roll back? | Yes. With command 40 broken on purpose, and with a LAN address FortiOS refuses at command 12: the snapshot was restored and the hash equals the one before the push |
| How long may one operation run? | 300 seconds return cleanly through the API and from a playbook step. Longer was not tried |
| How long does `verify` take? | 15 s with the overlay up, 23 s while the tunnels are still coming up |
| Does an upgrade keep the configurations? | Yes. Installing a newer version over an older one kept a gate's configuration with its login |
| Is the password kept encrypted? | The box does not return it as plain text when the configuration is read back. Nothing more was tested |

## Not built

- The choice of the customer by the record's `Customer` field. The playbook uses `sdwan-lab`.
- A dedicated administrator for the box, and a password per site. The login in the configuration is
  one administrator for every gate of the customer.
- A wrong serial through the record, and WAN1 static with WAN2 on DHCP from the form: not proven.

## Test it

From the root of the repository.

```
python sdwan-bgp-loopback/scripts/connector_offline_test.py
python scripts/run.py sdwan-bgp-loopback/scripts/connector_test.py lab
```

- The first needs no box and no device: 127 checks.
- `lab` runs against the connector installed on your box, with no device. It makes one
  configuration named `golden-fixture` with a made-up tunnel key, renders the six golden
  configurations, replays the refused inputs, checks that no answer holds the key, and removes the
  configuration.

`connector_test.py status --device <gate>` and `run --device <gate> --file <lines>` use the
configuration named after the gate, and they need a login in it. A gate's configuration made as the
install steps say holds an address and no login, so both stop with "the configuration has no
username or no password". They are tools from the build of the connector. `run` writes whatever
its lines say, and it does not ask the owner's window.
