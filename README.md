# mDNS Publisher for Home Assistant

Make services running on your Home Assistant host discoverable on the local
network. Publish multiple DNS-SD records, update their TXT properties from
automations and withdraw them individually.

The integration uses Home Assistant's shared Zeroconf instance. It advertises
existing endpoints on the host's network addresses. The service itself must
already be listening on the advertised port.

## Install

1. In HACS, add https://github.com/0-99/ha-mdns-publisher as a custom
   repository of type **Integration**. Download **mDNS Publisher** from HACS.
   For manual installation, extract `integration.zip` from a
   [release](https://github.com/0-99/ha-mdns-publisher/releases) into
   `custom_components/mdns_publisher/` under your configuration directory.
2. Restart Home Assistant. Under Settings → Devices & services, add
   **mDNS Publisher** once.
3. Manage individual records in Developer tools → Actions. Use an admin
   account. The actions are also available to automations.

## Updates

HACS offers stable releases by default. See the
[release notes](https://github.com/0-99/ha-mdns-publisher/releases) for changes.
To test Edge builds, open the repository device under the HACS integration
in Home Assistant, enable its disabled **Pre-release** switch entity and
turn it on. To return to stable, turn it off and redownload a stable version
or wait for the next stable update. Restart Home Assistant after installation.

## Example

Suppose two HTTP dashboards run on the Home Assistant host. Advertise both,
then update the path of one dashboard without changing the other. Run each
action separately in Developer tools → Actions.

```yaml
action: mdns_publisher.publish
data:
  id: weather
  name: Weather Dashboard
  type: _http._tcp.local.
  port: 8081
  properties:
    path: "/weather"
---
action: mdns_publisher.publish
data:
  id: energy
  name: Energy Dashboard
  type: _http._tcp.local.
  port: 8082
  properties:
    path: "/energy"
---
action: mdns_publisher.update
data:
  id: weather
  properties:
    path: "/forecast"
```

On another device on the same multicast network, run
`avahi-browse -rt _http._tcp`. Check the advertised ports and paths.
Browsers can cache older values briefly.

Withdraw the two records when you finish the example.

```yaml
action: mdns_publisher.remove
data:
  id: weather
---
action: mdns_publisher.remove
data:
  id: energy
```

## Behavior

- IDs use lowercase letters, digits, underscores and hyphens (1–64). Instance
  names are single labels without dots, up to 63 UTF-8 bytes.
- Types use `_service._tcp.local.` or `_service._udp.local.`. Ports range from
  1 to 65535. Use string keys and values for TXT, including quoted numbers.
- Update merges TXT keys. Remove and republish to change the name, port or
  type, or to delete a TXT key. Publishing a duplicate ID fails.
- Records persist in the integration config entry. Unloading withdraws the
  advertisements. Re-enabling restores them. If a name conflicts on startup,
  check the logs, fix the conflict and retry with update or reload.
- Removing the integration deletes the stored records. TXT data is visible to
  the LAN. Never put credentials or sensitive information into records.
- There is no separate daemon, polling loop or need for a Home Assistant token.

## Development

In a Python 3.13 virtual environment, run
`python .github/scripts/install_zeroconf.py stable` followed by
`python -m unittest discover -s tests -v`. Use `minimum` for the Home Assistant
version in `hacs.json` or `dev` for Home Assistant's development branch.
Each target uses the Zeroconf version from the corresponding Home Assistant
manifest. The automated tests run outside Home Assistant and build real
DNS-SD records with a simulated network.

We also tested `v0.0.1-edge.22` on Home Assistant Container 2026.12.3 after
installing it through the Marketplace. A separate mDNS client confirmed that
both services were discoverable, updating one left the other unchanged, and
reloading the integration restored both with their latest TXT values. We
then withdrew each service individually. This test covered an integration
reload only. A full Home Assistant restart remains untested.

Edge builds use tags such as `v1.2.4-edge.42`. The final number identifies
the workflow run. The release title and notes identify the source commit.
