# mDNS Publisher for Home Assistant

Advertise existing services on your local network with DNS-SD. Choose the
Home Assistant host, fixed IP addresses, an entity or a DNS hostname as the target.
Each service has its own switch and publication status.

## Installation

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=0-99&repository=ha-mdns-publisher&category=integration)

1. Open **Settings → Marketplace** and search for **mDNS Publisher**, or
   use the link above.
2. Select **Install** and complete the integration setup.
3. Open the integration and select **Add service**. Administrators can
   also manage services in **Developer tools → Actions** and via automations.

On older Home Assistant versions with HACS, search for **mDNS Publisher** in
HACS and install it. Restart Home Assistant, then add the integration under
Settings → Devices & services.

### Alternative installation

If the repository is not yet visible in the catalog, use **Add from link**
in the Marketplace or add it as a custom integration repository in HACS:
`https://github.com/0-99/ha-mdns-publisher`. Select **Integration** if prompted.
Adding a custom repository in the Marketplace requires an administrator
account and a GitHub connection.

For manual installation, extract `integration.zip` from a
[release](https://github.com/0-99/ha-mdns-publisher/releases) into
`custom_components/mdns_publisher/` under your configuration directory.
Restart Home Assistant, then add the integration under Settings → Devices &
services.

## Updates

**Upgrading from v0.1.0 to v0.2.0 requires a one-time migration.** This
also applies to Edge builds that include the new service management UI.
Back up Home Assistant before upgrading.

The first time Home Assistant loads the updated integration, it automatically
converts each saved service into a separate configuration subentry. Service
IDs, hostnames and TXT properties are preserved. No manual migration is needed.

Older versions cannot read the new format. To roll back to v0.1.0 after
migration, restore the backup you made before upgrading.

The Marketplace offers stable releases by default. See the
[release notes](https://github.com/0-99/ha-mdns-publisher/releases) for changes.
To test Edge builds, open **Settings → Devices & services → Marketplace** and
select the mDNS Publisher device. Enable its **Pre-release** switch entity
and turn it on. To return to stable, turn the switch off and install a
stable version that supports your configuration format, or wait for the
next compatible stable release. Restart Home Assistant after updating.

## How it works

mDNS Publisher uses Home Assistant's shared Zeroconf instance to announce
services via Multicast DNS (mDNS) and DNS-Based Service Discovery (DNS-SD).
Clients such as Bonjour and Avahi can discover the host, port and optional
TXT properties of each service. The integration runs locally and responds
to state and template changes. DNS targets can also refresh on a timer.

## Managing services

### Service ID

Leave **Service ID** blank to generate a stable ID from the instance name.
For example, `Office Printer` becomes `office_printer`. If that ID is taken,
the next available suffix is used, starting with `office_printer_2`.
The instance name still needs to be unique for its service type.

You can also enter a custom ID of 1–64 lowercase ASCII letters, digits,
underscores or hyphens. When editing a service, the first step shows its
ID. Renaming the instance leaves this ID unchanged. Actions still require
an explicit ID when publishing a service.

### Service type and port

Choose a suggestion or enter your own DNS-SD type, such as
`_demo._udp.local.`. Include the final dot. When adding a service, check
the suggested port on the next screen and change it if necessary. For a
custom type, enter the port yourself. Editing a service keeps its saved
port even if you change the type.

| Service | DNS-SD type | Suggested port | Extra field |
| --- | --- | ---: | --- |
| HTTP | `_http._tcp.local.` | 80 | Path |
| HTTPS | `_https._tcp.local.` | 443 | Path |
| SMB | `_smb._tcp.local.` | 445 | |
| MQTT | `_mqtt._tcp.local.` | 1883 | |
| SSH | `_ssh._tcp.local.` | 22 | |
| SFTP | `_sftp-ssh._tcp.local.` | 22 | |
| IPP | `_ipp._tcp.local.` | 631 | |

The action editor offers the same suggestions. Always supply a port for
`publish`. For `update`, omit the port to keep the current one.

### Publication conditions and deadlines

The switch enables publication. The status sensor shows whether a service
is published, disabled, waiting for a condition, or in error. Use an entity
and its required state or a boolean template as a condition. Only admins
and automations can operate the switch.

A duration of zero means unlimited. Otherwise the deadline starts when
you enable the service and continues while it waits for a condition.
At expiry, the service is disabled by default or deleted if you chose
`on_expiry: delete`. Re-enabling starts a new duration.

### Address sources

A single service can advertise both IPv4 and IPv6 addresses. With
`target: local` (the default), Home Assistant supplies the addresses.
With `target: dns`, the publisher looks up both A and AAAA records.

For `target: ip`, add one address per row. In YAML, `address` accepts a
single IP or a list of IPv4 and IPv6 addresses. Updating the list replaces
all previous addresses for that service.

For `target: entity`, set `address_entity` to an entity whose state contains
a single IP or a comma-separated list. Use `attribute` to read a native list
or text from an attribute instead. Duplicate addresses are ignored. An empty
or invalid entity value withdraws the service until all addresses are valid.

### DNS names and refresh intervals

Use a final dot, as in `printer.example.`, to query only that exact DNS name.
Without the dot, the resolver may try configured search domains. For example,
`printer` could resolve to `printer.office.example.` and point to a different
device on another network. Review saved DNS targets when upgrading from Edge
builds that stripped the final dot. Actions follow the same rules without
an interactive confirmation.

For DNS targets, automatic refresh uses the shortest returned TTL with
a default minimum of 15 minutes and no upper limit. The defaults for an
unknown TTL and a failed lookup are 30 and 15 minutes respectively.
Change these three intervals in the integration options. Services share
lookups for the same hostname. Turn off automatic refresh per service to
keep the last result until a manual refresh or restart.

### TXT keys and values

Under **TXT attributes**, add one row per key. Choose **Static value** to
publish text literally or **Template** to publish a rendered value. For
example, enter `version` with the static value `001`, or `load` with the
template `{{ states('sensor.example') }}`.
Use the integration form to keep template expressions intact. Automations
normally render Jinja before passing data to the integration.

[**Keys** (RFC 6763 §6.4)](https://www.rfc-editor.org/rfc/rfc6763.html#section-6.4)
must contain at least one printable US-ASCII character and cannot contain
`=`. Case is ignored when comparing keys. Spaces count, even at the start
or end. The RFC recommends at most nine characters. Longer keys are accepted.

Follow the service protocol's spelling. For your own keys, prefer short
lowercase names such as `model` or kebab-case such as `build-id`. Avoid
spaces even though they are valid.

[**Values** (RFC 6763 §6.5)](https://www.rfc-editor.org/rfc/rfc6763.html#section-6.5)
can contain arbitrary bytes in DNS-SD. This integration accepts text and
encodes it as UTF-8. Capitalization, accents and emoji are preserved.
Quote numbers and booleans in YAML to keep them as strings.

Each `key=value` can occupy up to 255 bytes, including the equals sign.
For example, `ä` takes two bytes. A static entry over the limit is rejected
without changing the saved service. An oversized template result withdraws
the advertisement until a valid value is available. The error log identifies
the service, key and encoded size without printing the value.

### Optional shortening per TXT key

Choose a shortening mode for each TXT attribute. Leave the mode empty to
reject oversized values. In publish and update actions, use the
`truncation` map, for example `{"title": "ellipsis", "artist": "truncate"}`.

| Mode | Result when the value is too long |
| --- | --- |
| `none` (default) | Reject the entry |
| `truncate` | Keep the longest prefix that fits on a UTF-8 character boundary |
| `ellipsis` | Reserve three bytes for `…` and shorten the prefix to fit |

Only the advertised text changes. Original values and templates are preserved.
Keys are matched without regard to ASCII case. A supplied mapping replaces
all previous rules. Use `truncation: {}` to clear it. Avoid shortening URLs,
identifiers or structured data. If the key, equals sign and requested suffix
alone exceed the limit, the entry is rejected.

Intentional shortening is silent. The status sensor reports `truncated_keys`
with the original and published byte counts per entry. Its `txt_bytes`
attribute includes one length byte per published item. Above 1200 bytes the
integration logs a warning once per excursion and still attempts publication.
This threshold is advisory. Large responses may impair discovery.

### HTTP and HTTPS paths

The optional **Path** field stores the TXT key `path`. Choose one of these
ways to supply it. For a template or custom shortening mode, leave **Path**
blank and add the key to **TXT attributes**. On reopening, an ordinary
static `path` appears in **Path**. A path with a shortening rule stays in
the list so you can edit that rule.

| Path field | TXT attribute | Result |
| --- | --- | --- |
| `/docs/` | Static `version` = `1` | Valid |
| Empty | Static `path` = `/docs/` | Valid |
| Empty | Template `path` = `{{ states('sensor.web_path') }}` | Valid |
| `/docs/` | Static `PATH` = `/other/` | Duplicate key |

If a key appears in more than one field, the form shows an error and
keeps the previous configuration. No field takes precedence. Remove the
duplicate before saving. To change an existing static value via `update`,
use its original key spelling in `properties`. This replaces that value
and keeps the other keys.


## Examples

Run each single action in **Developer tools → Actions** in YAML mode. Adjust
the names, ports and paths to match services on your host. Choose a unique
local `id` for each record. Other devices see the `name` when browsing.

### Advertise a web dashboard

Suppose a weather dashboard is available at `/weather` on TCP port 8081.
Publish it once so clients browsing for HTTP services can find it.

```yaml
action: mdns_publisher.publish
data:
  id: weather
  name: Weather Dashboard
  type: _http._tcp.local.
  port: 8081
  properties:
    path: "/weather"
```

### Advertise a remote service temporarily

This example advertises an existing HTTPS endpoint while a helper is on.
The ten-minute deadline runs even while the condition is false. At expiry
the switch turns off. Use `on_expiry: delete` to remove the definition instead.

```yaml
action: mdns_publisher.publish
data:
  id: preview
  name: Preview
  type: _https._tcp.local.
  port: 443
  target: dns
  hostname: preview.example.
  condition: state
  condition_entity: input_boolean.preview
  condition_state: "on"
  duration: 600
```

### Replace the preview address with fixed addresses

```yaml
action: mdns_publisher.update
data:
  id: preview
  target: ip
  address:
    - "192.0.2.10"
    - "2001:db8::10"
    - "fd12:3456::10"
```

### Advertise an MQTT broker

If a broker listens on TCP port 1883 on the same host, publish it under a
second ID. Clients that browse for MQTT brokers can now find the endpoint.
Home Assistant's [MQTT discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery)
uses MQTT topics to configure devices and is independent of this announcement.

```yaml
action: mdns_publisher.publish
data:
  id: broker
  name: Home MQTT Broker
  type: _mqtt._tcp.local.
  port: 1883
```

### Change the advertised path during maintenance

Publish the weather dashboard first. Create a **Toggle** helper with the
entity ID `input_boolean.dashboard_maintenance` or substitute your own.
Paste the following into the YAML editor of a new automation.

```yaml
alias: Update the advertised weather dashboard path
triggers:
  - trigger: state
    entity_id: input_boolean.dashboard_maintenance
    to:
      - "on"
      - "off"
actions:
  - action: mdns_publisher.update
    data:
      id: weather
      properties:
        path: "{{ '/maintenance' if trigger.to_state.state == 'on' else '/weather' }}"
mode: queued
```

Turn the helper on to advertise `/maintenance` and off to restore `/weather`.
Only the TXT property changes. The web server must serve both paths.
Clients decide whether to use the advertised path.

### Verify discovery

Use a second device on the same multicast network. On Linux, resolve both
services with Avahi.

```sh
avahi-browse -rt _http._tcp
avahi-browse -rt _mqtt._tcp
```

On macOS, run each command separately and press Ctrl+C to stop it.

```sh
dns-sd -L "Weather Dashboard" _http._tcp local.
dns-sd -L "Home MQTT Broker" _mqtt._tcp local.
```

Check the port and the dashboard's `path` value after toggling the helper.
Discovery clients may briefly show cached values.

### Withdraw a service

Disable the example automation before removing the dashboard record.
This action also deletes the saved record. The web server keeps running.

```yaml
action: mdns_publisher.remove
data:
  id: weather
```

If you also advertised the MQTT broker, remove it separately.

```yaml
action: mdns_publisher.remove
data:
  id: broker
```

## Behavior and limitations

- Publishing a record does not start a server, implement a protocol or forward traffic
  to another device. Discovery across VLANs requires a network configured
  to relay mDNS traffic.
- IDs use lowercase letters, digits, underscores and hyphens (1–64). Instance
  names are single labels without dots, up to 63 UTF-8 bytes.
- Types use `_service._tcp.local.` or `_service._udp.local.`. Ports range from
  1 to 65535. Use string keys and values for TXT, including quoted numbers.
- `update` changes the supplied settings and merges TXT keys. To remove keys,
  edit the service in the integration. The ID remains fixed.
- `enable`, `disable`, `refresh` and `remove` each take an `id`.
  `list` returns the definitions, status and errors in `records`.
- Home Assistant saves services and their deadlines across restarts. A
  temporary service created with `persistent: false` disappears on
  reload or restart. Unloading withdraws all announcements.
- Removing the integration deletes the stored records. TXT data is visible to
  the LAN. Never put credentials or sensitive information into records.

## Development

In a Python 3.13 virtual environment, run
`python .github/scripts/install_zeroconf.py stable` followed by
`python -m unittest discover -s tests -v`. Use `minimum` for the Home Assistant
version in `hacs.json` or `dev` for Home Assistant's development branch.
Each target uses the Zeroconf version from the corresponding Home Assistant
manifest. The unit tests build real DNS-SD records and mock network calls.
Install Home Assistant Core in the test environment to include the config
flow, migration, permissions and event tests.

## Releases

**Stable** releases are the default for everyday use. In `v1.2.3`, the
three numbers represent the major, minor and patch versions. Home Assistant
shows the installed version without the leading `v`.

**Edge** builds let you try changes from `main` before the next stable
release. For example, after `v1.2.3`, a build might be labeled
`v1.2.4-edge.42`. The final number identifies the workflow run.

See [GitHub Releases](https://github.com/0-99/ha-mdns-publisher/releases)
for downloads and release notes. The workflow comments describe
[stable tag creation](.github/workflows/stable.yml),
[stable releases](.github/workflows/release.yml) and
[Edge builds](.github/workflows/tests.yml). Both channels share the same
[checks](.github/workflows/checks.yml) and
[publication steps](.github/workflows/publish.yml).

### Verify a download

For releases with a [build attestation](https://github.com/0-99/ha-mdns-publisher/attestations),
use the GitHub CLI to check the downloaded ZIP against the publishing workflow.
Set `TAG` to the stable release you downloaded.

```sh
gh attestation verify integration.zip --repo 0-99/ha-mdns-publisher \
  --signer-workflow 0-99/ha-mdns-publisher/.github/workflows/publish.yml \
  --source-ref "refs/tags/${TAG:?Set TAG to the release tag including v}"
```

For Edge, replace the last line with `--source-ref refs/heads/main --source-digest "$SHA"`,
where `SHA` is the full commit ID in the release notes.
