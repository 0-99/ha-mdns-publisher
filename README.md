# mDNS Publisher for Home Assistant

Make services running on your Home Assistant host discoverable on the local
network. Publish multiple DNS-SD records, update their TXT properties from
automations and withdraw them individually.

The service must already be running on the Home Assistant host and reachable
on the port you advertise.

## Installation

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=0-99&repository=ha-mdns-publisher&category=integration)

1. Open the link above or use **Add from link** in the Marketplace and enter
   `https://github.com/0-99/ha-mdns-publisher`. Select **Integration** if
   prompted. Adding a custom repository requires an administrator account
   and a GitHub connection. Install **mDNS Publisher**.
   On older installations, add the same URL as a custom integration
   repository in HACS. For manual installation, extract `integration.zip`
   from a [release](https://github.com/0-99/ha-mdns-publisher/releases) into
   `custom_components/mdns_publisher/` under your configuration directory.
2. Restart Home Assistant. Under Settings → Devices & services, add
   **mDNS Publisher** once.
3. Manage individual records in Developer tools → Actions. Use an admin
   account. The actions are also available to automations.

## Updates

The Marketplace offers stable releases by default. See the
[release notes](https://github.com/0-99/ha-mdns-publisher/releases) for changes.
To test Edge builds, open **Settings → Devices & services → Marketplace** and
select the mDNS Publisher device. Enable its **Pre-release** switch entity
and turn it on. To return to stable, turn the switch off and reinstall a
stable version or wait for the next stable update. Restart Home Assistant
after updating.

## How it works

mDNS Publisher uses Home Assistant's shared Zeroconf instance to announce
services via Multicast DNS (mDNS) and DNS-Based Service Discovery (DNS-SD).
Clients such as Bonjour and Avahi can discover the host, port and optional
TXT properties of each service. The integration runs locally and responds
to events without polling or a separate daemon.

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

- Advertisements use the Home Assistant host's network addresses. Publishing
  a record does not start a server, implement a protocol or forward traffic
  to another device. Discovery across VLANs requires a network configured
  to relay mDNS traffic.
- IDs use lowercase letters, digits, underscores and hyphens (1–64). Instance
  names are single labels without dots, up to 63 UTF-8 bytes.
- Types use `_service._tcp.local.` or `_service._udp.local.`. Ports range from
  1 to 65535. Use string keys and values for TXT, including quoted numbers.
- Update merges TXT keys. Remove and republish to change the name, port or
  type, or to delete a TXT key. Publishing a duplicate ID fails.
- Home Assistant saves each record in the integration's config entry.
  Unloading the integration withdraws its advertisements. When you reload
  or re-enable the integration or restart Home Assistant, mDNS Publisher
  automatically advertises the saved services with their latest TXT values.
- If a name conflicts on startup, check the logs, fix the conflict and retry
  with update or reload.
- Removing the integration deletes the stored records. TXT data is visible to
  the LAN. Never put credentials or sensitive information into records.

## Development

In a Python 3.13 virtual environment, run
`python .github/scripts/install_zeroconf.py stable` followed by
`python -m unittest discover -s tests -v`. Use `minimum` for the Home Assistant
version in `hacs.json` or `dev` for Home Assistant's development branch.
Each target uses the Zeroconf version from the corresponding Home Assistant
manifest. The unit tests build real DNS-SD records and mock network calls.

## Releases

The repository owner can open **Actions → Create stable release → Run
workflow** on `main`. Choose which component of the highest published stable
version to increment. From `1.2.3`, **patch** (default) yields `1.2.4`,
**minor** yields `1.3.0` and **major** yields `2.0.0`. Drafts and
pre-releases are ignored. The initial baseline is `0.0.0`, so choose
**minor** for `0.1.0`.

Start a fresh run for each tag. Reruns skip tag creation. Leave
the commit field empty to use the tip of `main` when the run starts, or
enter the full SHA of an earlier commit reachable from `main`.

The workflow creates an annotated tag with a message such as
`Release v0.1.0`. Existing tags stay in place. The owner
can also push the tag directly. Follow **Tests** for the test matrix,
Marketplace validation, Hassfest and publication of the selected revision.
The archive version omits the leading `v`.

GitHub uses the workflow at the tagged commit. Check the release rules in
that revision before tagging an older commit.

<details>
<summary>Maintainer setup for the manual workflow</summary>

1. Create a GitHub Actions environment named `stable`. Under **Deployment
   branches and tags**, choose **Selected branches and tags** and allow
   only the branch `main`.
2. Create a fine-grained personal access token as the repository owner.
   Select only this repository and grant **Contents: Read and write**.
   Choose an expiration date and renew the token before it expires.
3. Save it as the **environment secret** `STABLE_TAG_TOKEN` in `stable`.
   Keep the owner-only protection on stable tags. The owner token lets
   the tag push trigger the existing release workflow.

</details>

Edge builds use tags such as `v1.2.4-edge.42`. The final number identifies
the workflow run. The release title and notes identify the source commit.
