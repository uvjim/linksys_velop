[![GitHub Release][badge_github_release_version]][github_release_link]
![GitHub Downloads (latest release)][badge_github_release_downloads]
[![GitHub Pre-release][badge_github_prerelease_version]][github_prerelease_link]
![GitHub Downloads (pre-release)][badge_github_prerelease_downloads]

# Linksys Velop

Home Assistant integration for the Linksys Velop Wi-Fi system.

## Table of Contents

* [Description](#description)
* [Installation](#installation)
* [Definitions](#definitions)
* [Entities Provided](#entities-provided)
  * [Binary Sensors](#binary-sensors)
  * [Buttons](#buttons)
  * [Device Trackers](#device-trackers)
  * [Event](#event)
  * [Select](#select)
  * [Sensors](#sensors)
  * [Switches](#switches)
* [Actions](#actions)
* [Repairs](#repairs)
* [Setup](#setup)
* [Configurable Options](#configurable-options)
  * [Timers](#timers)
  * [UI Devices](#ui-devices)
  * [Events](#events)
  * [Entity Options](#entity-options)
  * [Logging Options](#logging-options)
* [Troubleshooting](#troubleshooting)
  * [Debug Logging](#debug-logging)
  * [Diagnostics Integration](#diagnostics-integration)

## Description

This custom component has been designed for Home Assistant and enables access
to the functions that would be useful (and probably some that aren't) in the
Home Assistant environment.

## Installation

> [!NOTE]  
> In Home Assistant 2026.11.0 HACS became a built-in feature and is called Marketplace.

The integrations is not available in the default repositories, so you will need
to add the URL of this repository as a custom repository.

For Home Assistant versions prior to 2026.11.0 see [Custom Repositories on HACS](https://hacs.xyz/docs/faq/custom_repositories).

For Home Assistant versions after 2026.11.0 see [Custom Repositories](https://www.home-assistant.io/integrations/marketplace/#custom-repositories).

Alternatively you can use the button below which should work in any Home
Assistant version.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=uvjim&repository=linksys_velop&category=Integration)

## Definitions

__Mesh__: the mesh is the network itself and refers to anything that is not
attributed to a single node or device in the network.

__Node__: a node is a device that helps to form the mesh.

__Device__: a device is an endpoint that connects to the mesh network. Think of
these as the endpoint devices, such as a laptop, phone or tablet.

## Entities Provided

All device entities are only available if a [UI Device](#ui-devices) or the
[`Device Browser`](#ui-devices) is enabled.

Entities are only available if the required capability for that data is available
on the Mesh. For example, if the Mesh does not support the storage JNAP actions
then the entities detailing storage partitions etc. will not be available.

### Binary Sensors

| Location | Name | Enabled by default | Additional Information | Comments |
| --- | --- | :---: | --- | --- |
| Device | Blocked Times | ✔️ | Times of the week that are blocked | |
| Device | Guest Network | ✔️ | | |
| Device | Reserved IP | ✔️ | | |
| Device | Status | ✔️ | | This should not be confused with the [Device Tracker](#device-trackers). This shows the last reported status and is not subject to the [Consider Home](#timers) period. It is not affected by the [Device Tracker Interval](#timers) for [Device Trackers](#device-trackers) either. |
| Mesh | Channel Scanning | ✖️ | | |
| Mesh | Client Steering | ✖️ | | |
| Mesh | DHCP Server | ✖️ | | |
| Mesh | Express Forwarding | ✖️ | | |
| Mesh | HomeKit Integration Paired | ✖️ | | |
| Mesh | Multi-Link Operation (MLO) | ✖️ | | |
| Mesh | Node Steering | ✖️ | | |
| Mesh | SIP | ✖️ | | |
| Mesh | Speedtest Status | ✖️ | | |
| Mesh | UPnP Allow Users to Configure | ✖️ | | |
| Mesh | UPnP Allow Users to Disable Internet | ✖️ | | |
| Mesh | WAN Status | ✔️ | IP, DNS and MAC | |
| Node | Status | ✔️ | Reservation, guest network, IP and MAC | |

### Buttons

| Location | Name | Enabled by default | Comments |
| --- | --- | :---: | --- |
| Device | Clear Selection | ✔️ | Only created for the [Device Browser](#ui-devices) |
| Device | Delete | ✔️ | |
| Mesh | Check for Updates | ✔️ | |
| Mesh | Reboot the Whole Mesh | ✖️ | See [Entity Options](#entity-options) |
| Mesh | Start Channel Scan | ✖️ | |
| Mesh | Start Speedtest | ✖️ | |
| Node | Reboot | ✔️ | |

>
> __N.B.__ There is deliberately no button provided to restart the primary node.
Restarting the primary node will cause all nodes in the Mesh to reboot and this
can be quite a destructive action. There is no confirmation in the Home Assistant
frontend when a button is pressed, so there is no time to warn anyone. If you'd
like to reboot the primary node you must use the [Reboot Mesh](#actions) with the
`acknowledge` flag provided, or the `Mesh: Reboot the Whole Mesh` button.

### Device Trackers

Each selected UI device has a device tracker for home/away presence. New tracker
entities are disabled by default; enable them in Home Assistant when needed.

| Location | Name | Enabled by default | Comments |
| --- | --- | :---: | --- |
| Device | As per mesh device | ✖️ | Not applicable to the [Device Browser](#ui-devices). This entity will be the main entity of the device. |

### Event

This entity provides access to data for the events selected in the configuration.
Available events are: -

| Event | Triggered | Comments |
| --- | --- | --- |
| Mesh rebooted | When the Mesh data collection receives a response | This is the first response after the back off period |
| Mesh rebooting | When either the service or button is used to reboot the Mesh | The Mesh is flagged as rebooting and will then back off carrying out updates for 30s |
| New device found | When the integration carries out its normal polling period and a device with a new unique ID is found | The unique ID for comparison is the one provided by Linksys |
| New node found | When the integration carries out its normal polling period and a node with a new unique ID is found | The unique ID for comparison is the one provided by Linksys |

### Image

| Location | Name | Enabled by default | Comments |
| --- | --- | :---: | --- |
| Device | Image | ✔️ | Image for the device's selected icon, including the Device Browser |
| Node | Image | ✔️ | Image for the node's model |

Image entities are created when a Velop image path is configured. Device images
update after the Icon select changes or the mesh reports an external icon change.
Replacing an image file is detected on a subsequent coordinator update if its
modification time or size changes.

### Select

| Location | Name | Enabled by default | Primary value | Additional Information | Comments |
| --- | --- | :---: | --- | --- | --- |
| Device | Devices | ✔️ | Selected device to show in the UI | Allows selecting of a device to show the information for the Device Browser | Only available if [Device Browser](#entity-options) is enabled |
| Device | Icon | ✔️ | | Set the icon based on a predefined list (the list matches that used by the Linksys App/Web UI) | |
| Mesh | Scheduled Reboot | ✔️ | The schedule used for the automatic reboot of the mesh | | See details [Scheduled Reboot on Linksys](https://support.linksys.com/kb/article/4960-en/) |

### Sensors

| Location | Name | Enabled by default | Primary value | Additional Information | Comments |
| --- | --- | :---: | --- | --- | --- |
| Device | Blocked sites | ✔️ | Count of blocked sites | List of blocked sites | |
| Device | Description | ✔️ | | | |
| Device | Friendly Signal Strength | ✔️ | | | |
| Device | ID | ✔️ | Unique ID as assigned by Linksys | | |
| Device | IP | ✔️ | | | |
| Device | IPv6 | ✔️ | | | |
| Device | MAC | ✔️ | | | |
| Device | Manufacturer | ✔️ | | | |
| Device | Model | ✔️ | | | |
| Device | Operating system | ✔️ | | | |
| Device | Parent | ✔️ | | | |
| Device | Serial | ✔️ | | | |
| Device | Signal strength | ✔️ | RSSI value | | |
| Mesh | Available Storage | ✖️ | Count of partitions available | List of the available partitions including: IP, label, available Kb, used Kb, used %age and last checked time | |
| Mesh | DHCP Reservations | ✖️ | Count of DHCP reservations | List of DHCP reservations | |
| Mesh | Filtered MAC Addresses | ✖️ | Count of addresses on the filter list | List of the MAC addresses being filtered | |
| Mesh | Offline Devices | ✔️ | Count of offline devices | List of offline device names and unique ID | |
| Mesh | Online Devices | ✔️ | Count of online devices | List of online devices with the following details name, internal ID on the mesh, guest network, IPv4 address, IPv6 address, MAC, negotiated speed, connection type, Wi-Fi band, RSSI, timestamp for RSSI reading, signal strength, parent name | |
| Mesh | Guest Devices | ✔️ | Count of guest devices | List of guest devices | List of online devices with the following details name, internal ID on the mesh, guest network, IPv4 address, IPv6 address, MAC, negotiated speed, connection type, Wi-Fi band, RSSI, timestamp for RSSI reading, signal strength, parent name |
| Mesh | MAC Filtering Mode | ✖️ | Current mode of the MAC filtering functionality | | |
| Mesh | Speedtest Download Bandwidth | ✖️ | | | |
| Mesh | Speedtest Last Run | ✖️ | Timestamp when a Speedtest was last executed | | |
| Mesh | Speedtest Latency | ✖️ | | | |
| Mesh | Speedtest Progress | ✖️ | Textual representation of the current stage in the Speedtest execution | | |
| Mesh | Speedtest Result | ✖️ | | | |
| Mesh | Speedtest Upload Bandwidth | ✖️ | | | |
| Mesh | WAN IP | ✔️ | | | |
| Node | Backhaul Friendly Strength | ✖️ | | | only available if using a wireless backhaul and is a secondary node |
| Node | Backhaul Last Checked | ✖️ | Timestamp of when the backhaul connection was last checked | | only available if a secondary node |
| Node | Backhaul Signal Strength | ✖️ | RSSI value | | only available if using a wireless backhaul and is a secondary node |
| Node | Backhaul Speed | ✖️ | | | only available if a secondary node |
| Node | Backhaul Type | ✔️ | Wired/Wireless | | only available if a secondary node |
| Node | Connected Devices | ✔️ | Count of connected devices | List of online devices with the following details name, internal ID on the mesh, guest network, IPv4 address, IPv6 address, MAC, negotiated speed, connection type, Wi-Fi band, RSSI, timestamp for RSSI reading, signal strength, parent name | |
| Node | Last Reboot | ✖️ | Timestamp when the node last rebooted | | It's unclear if the timer starts at boot time or based on a particular service |
| Node | Last Update Check | ✖️ | Timestamp when the last check for a firmware update was made | | |
| Node | Model | ✔️ | | | |
| Node | Parent Name | ✔️ | | IP address of the parent | only available if a secondary node |
| Node | Serial | ✔️ | | | |
| Node | Type | ✔️ | Primary/Secondary | | |
| Node | X Port Y | ✖️ | Negotiated speed in Mbps | The port type, port index and speed as returned by the API are set as attributes | X = port type, Y = port index |

### Switches

| Location | Name | Enabled by default | Additional Information | Comments |
| --- | --- | :---: | --- | --- |
| Device | Internet Access | ✔️ | | |
| Mesh | Guest Wi-Fi | ✔️ | List of guest networks including: SSID and band | |
| Mesh | HomeKit Integration | ✖️ | | |
| Mesh | Parental Control | ✔️ | List of objects defining the devices, blocked times and blocked sites | |
| Mesh | UPnP | ✖️ | | Only controls the state of the UPnP not the sub-components of UPnP, these are only binary sensors |
| Mesh | WPS | ✖️ | | |

### Text

| Location | Name | Enabled by default | Additional Information | Comments |
| --- | --- | :---: | --- | --- |
| Device | Name | ✔️ | Allows viewing and changing the name of the device | This writes the update back to the mesh |

### Update

| Location | Name | Enabled by default | Comments |
| --- | --- | :---: | --- |
| Node | Update | ✔️ | |

## Actions

| Name | Admin | Usage | Comments |
| --- | :---: | --- | --- |
| Control Internet Access for a Device | ✔️ | Allow/Block access to the Internet for a device | |
| Delete Device | ✔️ | Delete a device from the Mesh device list | |
| Reboot Mesh | ✔️ | Reboot the selected Mesh | |
| Rename Device | ✖️ | Rename the given device in the Mesh device list | |
| Set Device Parental Controls | ✔️ | Set the times a device is blocked from using the Internet | see [Parental Control Specifics](#parental-control-specifics) |

Admin actions require a Home Assistant administrator when called in a user’s
context. These checks apply to the services only.  Calls without an associated
user account, such as some automation runs, are not checked against a user’s
administrator status.

### Parental Control Specifics

As with setting parental controls using the app backups are made when necessary
when changing values. Think of the process like so: -

1. Set some parental control rules.
2. Set some more parental control rules - these rules replace the previously set
rules.
3. Set to pause/block Internet access - this backs up the existing rules to the
cache.
4. Set to resume/unblock Internet access - this restores the cached rules.
5. Set to resume/unblock Internet access - this removes all rules and doesn't
backup to the cache.

## Repairs

| Reason | Trigger | Resolution | Comments |
| --- | --- | --- | --- |
| Image directory unavailable | Raised when the configured image directory is missing, inaccessible or invalid | Fix the directory or its permissions, or update or clear the image path in Entity Options | One warning is raised per mesh. It clears when the directory becomes usable or the image path is cleared |
| Mesh device database failure | Raised when the Mesh reports a device database failure during integration setup or a coordinator update | Restart the Mesh manually | The integration cannot restart the Mesh for this repair. The repair clears when all coordinators that reported the failure have successfully updated |
| Missing node | Raised when the given node no longer appears on the Mesh | Deletes the node device | This is based on the unique ID supplied by Linksys. If the node is still on the Mesh, and only its unique ID has changed, you should carry out the resolution and reload the integration |
| Missing UI device | Raised when the device, selected to be shown in the UI, no longer appears on the Mesh | Deletes the UI device | This is based on the unique ID supplied by Linksys. If the device is still on the Mesh, and only its unique ID has changed, you should reconfigure the integration to use the device as a tracker again |

## Setup

When setting up the integration you will be asked for the following information.

If the mesh reports a device database failure during setup or device selection,
restart the mesh manually and submit the retry form.

![Initial Setup Screen](images/setup_user.png)

* `Friendly name`: a recognisable name given to this instance of the integration.
* `Primary node address`: must be the node classed as the primary node
* `Password`: the password you would use to log in to the router. This may
  not be the same as the password for the application or web UI if you use
  the Linksys cloud service.

![Configure Timers](images/config_timers.png)

* `Scan Interval`: the frequency of updates for the sensors, default `60s`
* `Device Tracker Interval`: the frequency of updates for the device
  trackers, default `10s`
* `Consider Home Period`: the time to wait before considering a device away
  after it notifies of becoming disconnected, default `180s`
* `Response Timeout`: the number of seconds to wait for a response from
  an individual request to the API, default `10s`

![Configure UI Devices](images/config_ui_devices.png)

* `Available devices`: a multi-select list of the devices found on the mesh.
* `Enable the Device Browser`: browse device details without selecting each device.

On successful set up the following screen will be seen detailing the Mesh
device, its nodes, and any selected UI devices.

![Final Setup Screen](images/setup_final.png)

## Configurable Options

It is possible to configure the following options for the integration.

### Timers

![Configure Timers](images/config_timers.png)

* `Scan Interval`: the frequency of updates for the sensors, default `60s`
* `Device Tracker Interval`: the frequency of updates for the device
  trackers, default `10s`
* `Consider Home Period`: the time to wait before considering a device away
  after it notifies of becoming disconnected, default `180s`
* `Response Timeout`: the number of seconds to wait for a response from
  an individual request to the API, default `10s`

### UI Devices

A UI device is one which is available on the mesh and you would like to have
further information available in Home Assistant. Its entities can be used in
automations or scripts, including its device tracker for presence detection.

If you only need to occasionally look at these values then you can enable the
Device Browser option.

![Configure UI Devices](images/config_ui_devices.png)

* `Available devices`: a multi-select list of the devices found on the mesh.
  This list excludes any device which doesn't have a name - typically
  displayed in the official interfaces as `Network Device`
* `Enable the Device Browser`: creates a device whose entities will be populated
  with the details of the mesh device selected by the [select](#select) entity.

### Events

The events selected here will be raised with the `event` entity.

You can also specify whether a new device should have an IP address assigned before
raising the `New device found on the mesh` event - this is disabled by default.
This caters for situations where a device connects to the mesh for the first time
but then disconnects before the refresh period. With this option disabled the event
would fire and the attributes would be that of a disconnected device which may
not be very useful for you.

![Configure Events](images/config_events.png)

### Entity Options

![Configure Entity Options](images/config_entity_options.png)

* `Velop image path`: a filesystem directory containing PNG images, for example
  `/config/velop_images`. Relative paths are resolved from the Home Assistant
  configuration directory. Name node images after their model and device images
  after their icon type (for example `MX4200.png`). Home Assistant must have
  permission to read the directory and files. The directory must exist when
  configuring it, and relative and `/local/...` paths must stay inside the
  configuration directory. The path is also checked when images are used;
  an invalid path does not prevent the rest of the integration from loading.
  An invalid directory creates a warning repair that clears after the path is
  corrected or disabled.
  Leave the path empty to disable image entities. Images are served through Home
  Assistant's image proxy rather than requiring public hosting in `www`.
  Existing `/local/...` paths continue to refer to files under `www`.
* `Allow rebooting the Mesh`: creates a button on the Mesh entity that allows
  rebooting the whole mesh.

### Logging Options

![Configure Logging Options](images/config_logging_options.png)

On this screen you are able to define the redaction paths on a per mesh capability
basis.

Under normal circumstances you shouldn't need to update these. However, if
you find there is information in the debug logs, or diagnostics output, that you
need to have redacted, then you can add them here.

The paths specified here are in addition to the paths maintained by the `pyvelop`
module.

## Troubleshooting

### Debug Logging

> This way of logging is most useful if there is an intermittent problem as it
will continue logging until it is disabled again.

Debug logging can be enabled in Home Assistant using the `logger`
integration see [Home Assistant `logger` Integration](https://www.home-assistant.io/integrations/logger/).

```yaml
logger:
  default: warning
  logs:
    custom_components.linksys_velop: debug
    pyvelop: debug
```

### Diagnostics Integration

The highlighted area in the image below shows where the link for downloading
diagnostics can be found.

![Diagnostics link](images/diagnostics.png)

[badge_github_release_version]: https://img.shields.io/github/v/release/uvjim/linksys_velop?display_name=release&style=for-the-badge&logoSize=auto
[badge_github_release_downloads]: https://img.shields.io/github/downloads/uvjim/linksys_velop/latest/total?style=for-the-badge&label=downloads%40release
[badge_github_prerelease_version]: https://img.shields.io/github/v/release/uvjim/linksys_velop?include_prereleases&display_name=release&style=for-the-badge&logoSize=auto&label=pre-release
[badge_github_prerelease_downloads]: https://img.shields.io/github/downloads-pre/uvjim/linksys_velop/latest/total?style=for-the-badge&label=downloads%40pre-release
[github_release_link]: https://github.com/uvjim/linksys_velop/releases/latest
[github_prerelease_link]: https://github.com/uvjim/linksys_velop/releases
