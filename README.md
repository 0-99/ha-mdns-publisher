# mDNS Publisher for Home Assistant

Advertise multiple DNS-SD services on the local network using Home Assistant's
shared Zeroconf instance. Each record points to Home Assistant's announced
addresses. This integration does not open a port, provide the advertised
service, or implement Google Cast. A DNS-SD record alone does not guarantee
Android media controls.

## Install

1. In HACS, add https://github.com/0-99/ha-mdns-publisher as a custom
   repository of type Integration if your HACS installation has access.
   For a private repository, you can instead copy the directory
   `custom_components/mdns_publisher` into your HA configuration's
   `custom_components` directory.
2. Restart Home Assistant. Under Settings → Devices & services, add
   **mDNS Publisher** once.
3. Manage individual records in Developer tools → Actions. Use an admin
   account. The actions are also available to automations.

## Example

Run each YAML document separately. Use distinct IDs and instance names for
additional rooms. These sample services only test discovery.

```yaml
action: mdns_publisher.publish
data:
  id: bedroom
  name: Bedroom Demo
  type: _demo._tcp.local.
  port: 18009
  properties:
    state: "0"
    app: ""
---
action: mdns_publisher.publish
data:
  id: office
  name: Office Demo
  type: _demo._tcp.local.
  port: 18010
  properties:
    state: "0"
---
action: mdns_publisher.update
data:
  id: bedroom
  properties:
    state: "1"
    app: Netflix
---
action: mdns_publisher.remove
data:
  id: bedroom
---
action: mdns_publisher.remove
data:
  id: office
```

Check discovery from another device on the same multicast network, for example
with `avahi-browse -rt _demo._tcp`. After the update, only Bedroom Demo should
change. An mDNS browser may cache records temporarily.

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

Run `python -m pip install zeroconf==0.147.0` and
`python -m unittest discover -s tests -v`. Tests use real service records
and mock the network. A live Home Assistant installation test is still needed.
