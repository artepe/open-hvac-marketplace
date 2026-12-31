## Upgrading from 1.2.1 or earlier

**Existing control permissions expire.** Review your automations and dashboards before upgrading. At setup Open HVAC replaces affected controls with sensors. Re-enable supported controls in Configure only after checking the device panel.

All 17 connection profiles remain available. Ouman Modbus TCP and both Ouflex profiles now monitor only. Optional controls are limited to the Airfi Model 60 fan level and four L1 settings on the Ouman EH-800B running 3.1.3. The manual valve command is no longer available.

## Other changes

New MODBUS-200 connections require confirmation of independent alarm delivery. The card can silence the local buzzer even during monitoring.

Ouflex now reports invalid binary readings as unavailable. Airfi updates the requested and reported fan levels together after successful readback. Setup catches duplicate TCP connections without using the host address as a new device ID.

[Installation, supported versions and limitations](https://github.com/artepe/open-hvac-marketplace/tree/1.2.2#readme)
