# Open HVAC for Home Assistant

Monitor Ouman heating, Airfi ventilation and NIBE heat pumps over a local network or serial connection. Open HVAC provides **17 connection profiles** and a **Service Desk** panel for administrators to compare readings before and after a service visit.

**Upgrading to 1.2.2?** Back up Home Assistant and review your automations first. Earlier control permissions expire. Open HVAC replaces affected number, select and switch entities with sensors when the entry loads. Check dashboards, scripts and automations that use those entity IDs. Only the two profiles described under [Optional controls](#optional-controls) can regain controls.

<!-- ha-marketplace:exclude-start -->
## Install

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=artepe&repository=open-hvac-marketplace&category=integration)

On **Home Assistant 2026.11.0 or later**, open **Settings → Marketplace** as an administrator. Search for **Open HVAC**. If it is not listed, use the button above or choose **Add from link**, enter `https://github.com/artepe/open-hvac-marketplace` and choose **Integration**. Connect GitHub if prompted. Select **Install** and restart Home Assistant.

A manual installation uses the same `custom_components/open_hvac` folder. Keep a single copy.
<!-- ha-marketplace:exclude-end -->

## Choose a connection

**MODBUS-200 alarm warning.** The card automatically acknowledges alarms when updating registers 254 and 255. This can silence the local buzzer even during monitoring. Verify a separate alarm route before connecting. New connections require confirmation during setup. If you already use this card, check your alarm route now. See [Ouman’s manual, page 7](https://ouman.fi/documentbank/MODBUS-200__manual__en.pdf#page=7).

| Controller and version | Connection | What you can monitor |
| --- | --- | --- |
| Ouman EH-800 / EH-800B | Mini USB | 28 measurement slots and 15 L1 settings |
| Ouman Ouflex / Ouflex A | Modbus TCP | Up to 256 points from the installed application, including alarms |
| Ouman EH-201/V | Native RS-232 | Temperatures, valve, digital inputs, relays and sensor faults |
| Ouman EH-203 | Native RS-232, experimental | Firmware, temperatures, actuator commands, targets, curves and fault markers |
| Ouman C203 1.5.4 | Mini USB or Modbus RTU at 9600 8N1 | Temperatures, targets and active circuits |
| Ouman S203 16M 3.0.10 | Mini USB | Temperatures, targets and active circuits |
| Ouman A203 2.0.2, C203 3.0.10 or S203 3.0.10 | Modbus TCP or TCP to RTU gateway | Six measurements and two room targets |
| Ouman EH-201/V or EH-201/L | MODBUS-200 and TCP to RTU gateway | Hot water target (V) or heating circuit target (L) |
| Ouman EH-203 with firmware 1.22 or later in the 1.x series, or 2.x | MODBUS-200 and TCP to RTU gateway | Measurements, status and three targets |
| Airfi Model 60, hardware 1.50, application 3.02, map 2.5 | Modbus TCP | Temperatures, humidity, alarms, bypass settings and fan presets |
| NIBE F1345 | EMMY COM via the Service Pro relay on a Mac, UDP 10134 | Up to 32 readings from an active session |
| NIBE F1355 | NibeGW, UDP 9999 | Recognized LOG.SET values from a 47 point profile |

## Set up monitoring

1. After restarting, [add Open HVAC](https://my.home-assistant.io/redirect/config_flow_start/?domain=open_hvac) or choose **Settings → Devices & services → Add integration → Open HVAC**. Check the exact model and application version on the controller.
2. Select the connection and enter the details below. Use one entry per serial port, TCP unit or UDP listening port. Leave optional controls off. Compare two updates with the panel on the device.
3. As an administrator, open **Open HVAC** in the sidebar. Choose **Set baseline** before service and **Changed** afterwards. The example below uses simulated equipment.

![Service Desk showing four simulated devices, a temperature trend and readings before and after service](https://raw.githubusercontent.com/artepe/Open-HVAC/9ccc6078cb2c9b04976b03e35907bf64050641bd/docs/service-desk.png)

**USB and RS-232.** Close other serial tools and use the device path visible inside Home Assistant, preferably under `/dev/serial/by-id/`. For a gateway, check the selected unit ID and the serial settings at both ends.

**Modbus TCP.** Enter the host, port and Modbus unit ID. Use the same hostname or IP address consistently. Two aliases for one controller can create duplicate connections.

**Ouflex.** Paste the Open-HVAC JSON or Ounet XML map for the application currently running on the controller. On the original Ouflex, leaving the map blank imports it over FTP from a local IPv4 address. Ouflex A requires a pasted map. Check the unit ID and compare the selected points with the panel. Use **Configure** to select points or replace a map. Replacing the map selects all points again. Values other than 0 and 1 on binary inputs appear as unavailable. Alarm registers have separate bit flags.

**NIBE.** Start the external relay or gateway on a trusted local network. Direct it to the Home Assistant address and listening port. Enter the sender’s IPv4 address in Open HVAC. Setup checks the port. The telemetry sensor confirms that valid data has arrived. Readings go stale after 60 seconds. Keep the F1345 relay clock synchronized with Home Assistant.

## Optional controls

All profiles start in monitoring mode. Ouman Modbus TCP, Ouflex, Ouflex A, native RS-232 and NIBE are read only. The manual valve command is unavailable.

| Supported device | Available changes | Limits |
| --- | --- | --- |
| Airfi Model 60 | Ordinary fan level, 1 to 5 | Verify the nameplate. Version numbers alone do not identify the model. Another controller may change the level again. [Device test notes](https://github.com/artepe/Open-HVAC/blob/9ccc6078cb2c9b04976b03e35907bf64050641bd/tools/airfi/README.md) |
| Ouman EH-800B V3.1.3 over USB | L1 P band (56), I time (57), D time (58) and the heating curve point at −10 °C (69) | The driver checks the model and firmware before writing. These settings affect heating. The curve test changed the calculated supply temperature and the connection later dropped. [Device test notes](https://github.com/artepe/Open-HVAC/blob/9ccc6078cb2c9b04976b03e35907bf64050641bd/docs/PID_KNOWN_ISSUES.md) |

Use **Configure** on the integration entry to enable controls. Confirm the model, version and address and enter a current setting from the controller panel. It must match a fresh reading. Record original values before making changes. Enabling controls replaces the corresponding sensors with number or select entities.

Check the device after each change. If confirmation fails, inspect the panel before trying again. There is no automatic rollback. Avoid repeated writes, which can wear out flash memory. Clear the controls checkbox and save to return to monitoring.

## Help and updates

If setup fails, check the exact firmware, access to the serial port, the gateway unit ID or the application map. If telemetry is missing, verify the sender address and destination port. For an unavailable control, check alarms, overrides and device identity before enabling it again.

[Report a problem](https://github.com/artepe/open-hvac-marketplace/issues) with the Home Assistant and integration versions, controller model, firmware, connection type and steps to reproduce it. Remove addresses, serial numbers and site names. See [releases](https://github.com/artepe/open-hvac-marketplace/releases) for upgrade notes.

This repository contains the installable integration, its drivers and simulated tests. The [Open-HVAC project](https://github.com/artepe/Open-HVAC) also contains separate tools with different capabilities. The table above describes this Marketplace package.

An independent project distributed under the [MIT License](https://github.com/artepe/open-hvac-marketplace/blob/main/LICENSE). No affiliation with Ouman, Airfi or NIBE.
