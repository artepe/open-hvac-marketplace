## Open HVAC 1.3.0

### EH-800B V3.1.3 over USB

The optional L1 controls now cover 14 settings. The ten additions are supply minimum and maximum, curve points A, C, D and E, summer shutoff, maximum rate of supply change, fixed supply target and fine adjustment. Curve B and the three tuning settings remain available. Curve points use their order on the controller because their outdoor coordinates can change.

**Before upgrading**, back up Home Assistant and check dashboards and automations. Previous EH-800B permissions expire. The affected controls return to sensors until you choose Configure and compare a current setting with the controller panel. Check entity IDs after changing permissions. Airfi fan permissions granted in 1.2.2 remain valid.

The five-point curve and supply limits are checked on the controller. An unconfirmed write is never repeated automatically. Manual valve position stays read only. There are no new control paths on the other profiles.

### Service Desk

Only live observations feed the panel, baseline and report. Reopening or refreshing a view cannot turn a cached value into a new trend point. Missing readings interrupt the line. A real zero remains visible.

All 17 connection profiles are retained. The automated checks exercise the installer and device replies without operating a heating system.

[Installation, supported versions and limitations](https://github.com/artepe/open-hvac-marketplace/tree/1.3.0#readme)
