# Security

This repository holds tools that log in to network devices and change them. Read this page before
you point it at anything that matters.

## Where the secrets are

| Secret | Where it lives | Who types it |
|---|---|---|
| The FortiSOAR API key | `~/.fortisoar/<box-id>.yaml` on the operator's machine, as plain text. Protect that file as you protect an SSH key | The operator, at the hidden prompt of `python scripts/fsr.py --setup` |
| The administrator login for the FortiGates | The connector's configuration on FortiSOAR, which stores it encrypted | A person, in the FortiSOAR GUI |
| The tunnel key | The same configuration | A person, in the FortiSOAR GUI |

None of them belongs in this repository, in a site file, in a chat with an agent, or on a command
line. A key that was seen in a chat, a log or a page is spent: rotate it.

## Known limits

This is how the code behaves today. These are choices made for a lab, written down so that you can
decide whether they fit your network.

### What the window covers, and what it does not

The owner's window (`FRAMEWORK.md`) is a rule that some tools ask. It is not a lock on a device.

- **Asked:** `site_deploy.py deploy`, and the steps `undo`, `provision` and `restore` of
  `run_from_box.py`. They stop on `NO GO`.
- **Not asked: the form.** A person who creates a site record in the FortiSOAR GUI with action
  `Provision` starts a deployment. Saving the form is the approval. Anyone whose role may create
  records of the module can do this, and the build grants the module to `Full App Permissions`.
- **Not asked:** `connector_test.py run`, which sends any CLI lines to a gate, and anyone who
  executes the connector's operations in FortiSOAR directly.
- **The window names a gate, not an address.** `site_deploy.py` sends the run to the
  `mgmt_address` of the site file when the file states one, whatever `--gate` says. A window for
  `spoke-2 only` therefore does not stop a file that carries another gate's address. For a gate
  the box knows, keep `mgmt_address` out of the site file.
- **The window is read loosely.** A window without the word `only` opens every target, hours count
  only for a single date, and a gate's name is matched as text. `FRAMEWORK.md` has the exact rules.
- **The window file sits on the operator's machine.** An agent that ignores its instructions could
  edit it. Set the agent's permissions with that in mind.

### The guard against a wrong box

- It holds once a box is registered in `box/` with an `Applies to:` line. Before that, the scripts
  read `~/.fortisoar/target.yaml` if the machine has one, whatever box it names.
- `FSR_URL` and `FSR_API_KEY` set in the shell are kept, with a note, even for a box that is not
  registered. Do not set them.

### Connections

- **The FortiSOAR certificate is not verified by default.** `--setup` writes `verify_tls: false`.
  Set it to `true` in the credential file when your box has a certificate your machine trusts.
  The upload of the connector package and the calls in `scripts/connector_chain.py` never verify
  the certificate, whatever that setting says.
- **The FortiGate's SSH host key is accepted as it comes.** The connector does not pin host keys.
  `ssh_reach` returns the fingerprint so that a person can compare it.

### Logins and roles

- **One administrator login serves every gate of a customer.** A dedicated account for FortiSOAR
  and a password per site are not built.
- **The API key is the operator's.** Whatever the key may do on the box, an agent that runs these
  scripts may do. The solution was built and run with a key whose role is `Full App Permissions`.
  A narrower role has not been worked out.

### What gets printed

- `site_deploy.py access` prints a gate's address and a link that shows the box's address. It is
  meant for the operator only.
- `fsr.py --check`, `fsr.py --setup` and a connect timeout print the box's address. `--setup` also
  prints the box's version and the names of its appliance users.

Keep that output out of anything you share.

### Undo

- **FortiOS has no transaction.** A push that stops half-way is undone by restoring a snapshot,
  which reboots the gate.

## Report a problem

If you find a vulnerability, or a secret or an address that should not be in this repository, do
not open a public issue with the details. Use **Report a vulnerability** under the repository's
Security tab on GitHub, which reaches the maintainer privately.

A bug that exposes nothing can go into an ordinary issue. Never paste a key, a password, a public
address or a serial number into one.
