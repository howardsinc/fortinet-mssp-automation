# box/ : one registry entry per FortiSOAR

Once a FortiSOAR has an entry here, the scripts refuse a credential file that points at any other
box. An entry is one Markdown file, `box/<box-id>.md`. You choose `<box-id>`: a short name such as
`lab-soar`. The same name is used for the two files on your machine:

| File | Who writes it | What it holds |
|---|---|---|
| `~/.fortisoar/<box-id>.yaml` | `python scripts/fsr.py --setup` | the URL and the API key |
| `~/.fortisoar/<box-id>.TARGET.md` | the owner, by hand | `go_act` and the `window` for device writes |

## What an entry needs

Copy this into `box/<box-id>.md` and change the three values:

```
# lab-soar: our lab FortiSOAR

| | |
|---|---|
| Owner | `your-name` |

Applies to: soar.example.net
Do not probe: connector-one, connector-two
```

- **`Applies to:`** is required. It is the host name or address in the box's URL, without
  `https://`. Several hosts are separated by commas. A credential file that points anywhere else is
  refused before anything is sent. An entry without this line does not arm that guard, yet it
  still counts as a box for the window. Always write the line.
- **`Owner`** is optional. It is the default answer when `--setup` asks for the owner's name.
- **`Do not probe:`** is optional. It lists connectors on the box that scripts must leave alone.
  A script reads the list as `fsr.NO_PROBE`. Nothing enforces it for you: the scripts of this
  release call only their own connector.

Entries are git-ignored in this repository, because `Applies to:` names your box. Keep the file on
your machine, or commit it in a private fork.
