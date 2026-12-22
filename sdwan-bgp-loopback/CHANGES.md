# Changes: sdwan-bgp-loopback on your box and your gates

One row for every sitting that wrote on the FortiSOAR box or on a FortiGate, added at the bottom.
A sitting that only read needs no row. Never write a public address, a serial number, a key or a
password here. The column MACD says what kind of change it was: move, add, change or delete, or
`**Device write**` when a FortiGate was changed.

| When (UTC) | MACD | Object | Change | Why | By | Evidence |
|---|---|---|---|---|---|---|
| 2026-01-15 14:02 (example) | **Device write** | spoke-2: revision 31 (snapshot), then the configuration of the site `site-12` (host name `sdwan-site-12`, site ID 12, both WANs on DHCP, VLANs 12 and 13). On the box: the record `site-12` | `site_deploy.py check`, then `site_deploy.py deploy --site <site file> --gate spoke-2` | asked for by the operator; window: `GO for spoke-2: window '2026-01-15, spoke-2 only'` | `<operator>`'s agent, `<machine>` | `Proven` in 124 s: every rendered setting read back, 4 of 4 tunnels, BGP with both hubs, pings from the LAN and both VLANs. The gate is left running the site |
