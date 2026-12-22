# Platforms: where the FortiGate runs

This belongs to the skill `sdwan-fortisoar`. Read it when someone asks whether the solution works
on their platform, or before a first deployment on a platform that is not on the proven list.

**The run does not know the platform.** FortiSOAR opens an SSH session to the FortiGate and talks
to FortiOS. It calls no cloud's API, creates nothing in a cloud, and reads nothing from one. The
install job and the deploy job are therefore the same everywhere. The platform decides two things
only: how the gate comes to exist and reaches its starting state, and a few values in the site
file.

## The list

| Platform | State | What was read back |
|---|---|---|
| FortiGate-VM 7.6.8 in AWS | **Proven**, three deployments, 2026-11-28 to 2026-11-30 | Each ended `Proven` in about two minutes: every rendered setting, 4 of 4 tunnels, BGP with both hubs, pings from the LAN address and each VLAN address of the gate |
| FortiGate-VM in Azure | Not proven | |
| FortiGate-VM in Google Cloud | Not proven | |
| FortiGate-VM in Oracle Cloud (OCI) | Not proven | |
| FortiGate-VM in a private cloud: vSphere, KVM, Nutanix AHV, Hyper-V, OpenStack | Not proven | |
| A hardware FortiGate | Not proven | |

"Not proven" means that nobody has run it there. It does not mean that it is known to fail.
The sections below are what an engineer checks on each platform. They were written from how these
platforms work in general, not from a run of this solution. Treat each line as a thing to check.

## What every platform has to give the gate

This is the starting state. The run refuses a gate that is not in it, after one read-only login,
and names the check that failed.

- FortiOS 7.6.8 with a valid licence.
- FortiSOAR reaches the gate by SSH, and the session arrives on the port of the first circuit
  (WAN1). The address FortiSOAR uses is `mgmt_address` in the site file, or the address in the
  gate's connector configuration.
- The WAN1 port is what the site file says: on DHCP with a lease and a default route, or static
  with the stated address and gateway.
- No IPsec tunnel and no BGP configured yet.
- An administrator login that the customer's connector configuration holds.

The run writes everything else: the other WAN ports, the LAN port, the VLANs, the loopback, the
tunnels to both hubs, BGP, SD-WAN and the policies. It never re-addresses WAN1, because the
session rides on it.

## What the platform changes

| Question | In a public cloud | In a private cloud, or on hardware |
|---|---|---|
| Who gives the ports their addresses? | The cloud does. Leave each WAN on DHCP, which is the default in the site file. **`lan_ip` must be the address the cloud gave the LAN interface**: the LAN port is always static in this design | The owner does. A WAN is on DHCP only if that network hands out leases; otherwise the circuit is `mode: static` with `ip`, `mask` and `gateway` |
| Which address does FortiSOAR use? | The public address the cloud maps to the WAN1 interface. The gate itself holds a private address, and the tunnels pass through that mapping | Whatever address of WAN1 the FortiSOAR box can reach. It may be a private one |
| Which port is which? | `port1`, `port2`, `port3` follow the order in which the interfaces were attached to the VM. Look on the gate before you write the site file | Hardware names its ports by model (`wan1`, `internal1`, and so on). The site file takes the names as the device has them |
| How many interfaces? | One for each circuit and one for the LAN. The size of the VM limits how many it can have | The same count, as ports of the device |
| VLANs on the LAN port? | The gate gets the VLAN interfaces, but a public cloud's network generally does not carry 802.1Q tags between machines, so no host can sit in such a VLAN. The run can still end `Proven`: its pings start on the gate | They work where the layer 2 carries tags: a port group or virtual interface set up as a trunk, or a switch port behind hardware |

## What the run does not check

A deployment can end `Proven` while hosts behind the gate still cannot reach anything. The run
proves the gate: its settings, its tunnels, BGP, and pings that start on the gate itself. These
belong to the platform, and the owner sets them:

- **Forwarding has to be allowed.** A cloud drops what a VM forwards for other addresses until it
  is told otherwise.

  | Platform | The setting |
  |---|---|
  | AWS | source/destination check switched off on the gate's network interfaces |
  | Azure | IP forwarding switched on, on the gate's network interfaces |
  | Google Cloud | IP forwarding (`canIpForward`) set on the VM. Each interface of a VM sits in a different VPC network there |
  | Oracle Cloud | "skip source/destination check" on the gate's VNICs |
  | OpenStack | port security or allowed address pairs on the gate's ports |

- **The network behind the gate has to route to it.** The route table of the LAN's subnet points
  at the gate's LAN interface for the prefixes that live behind the overlay.
- **The firewall in front of the gate has to let the run and the tunnels through:** SSH from the
  FortiSOAR box to the WAN1 address, and IKE and IPsec NAT traversal (UDP 500 and 4500) between
  the gate and both hubs. In a cloud that is the security group, the network security group, the
  firewall rules or the security list.
- **The licence.** The device check refuses a gate without a valid one.

## What this release does not do on any platform

- **Create the FortiGate.** The virtual machine or the box, its interfaces, its licence, its public
  address and the rules in front of it exist before the deploy job starts.
- **Bring a factory-default gate to the starting state.**
- **Build the hubs.**

Creating a gate is the one step that is different for every platform. When it is added, it comes
as one more file beside this one for each platform, with its own tools in the clone. The install
job and the deploy job stay as they are.

## How a platform gets onto the proven list

1. Bring one gate on that platform to the starting state, and note what the platform needed for
   it.
2. Run the deploy job: `check`, then `deploy`, inside the owner's window.
3. The record ends `Proven`. Keep its evidence lines.
4. From a host behind the gate, reach a host behind a hub. The run does not do this, and on a new
   platform it is the part that was never seen.
5. Add the row above: the platform, the date, what was read back. Put what the platform needed
   into its section here. A platform that needed a different starting state, or a change to a
   tool, says so.

Until step 5 is done for a platform, say "not proven" when someone asks about it.
