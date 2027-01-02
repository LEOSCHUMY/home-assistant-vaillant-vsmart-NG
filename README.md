# Vaillant vSMART & Saunier Duval MiGo NG

### Next-generation integration for Home Assistant

[![GitHub Release](https://img.shields.io/github/v/release/LEOSCHUMY/home-assistant-vaillant-vsmart-NG?style=for-the-badge)](https://github.com/LEOSCHUMY/home-assistant-vaillant-vsmart-NG/releases)
[![License](https://img.shields.io/github/license/LEOSCHUMY/home-assistant-vaillant-vsmart-NG?style=for-the-badge)](LICENSE)
[![Support development on Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20development-FF5E5B?logo=ko-fi&logoColor=white&style=for-the-badge)](https://ko-fi.com/LEOSCHUMY)

[![Vaillant vSMART](https://img.shields.io/badge/Vaillant-vSMART-007D71?style=for-the-badge)](#configuration)
[![Saunier Duval MiGo](https://img.shields.io/badge/Saunier_Duval-MiGo-B71C36?style=for-the-badge)](docs/MIGO.md)

Connect your **Vaillant vSMART** or **Saunier Duval MiGo** thermostat to Home Assistant.
Manage heating schedules and hot water, track energy use and check boiler diagnostics.
Available controls and sensors depend on your installation and the fields your account reports.

[Installation](#installation) · [Configuration](#configuration) · [MiGo support](docs/MIGO.md)

> [!IMPORTANT]
> **Breaking domain change from 0.2.0**
>
> Vaillant vSMART & MiGo NG uses the `vaillant_vsmart_ng` integration domain from version 0.2.0 onwards.
>
> Users of previous NG versions who wish to retain their existing configuration, entity IDs and history should refer to the [manual compatibility distribution](https://github.com/LEOSCHUMY/home-assistant-vaillant-vsmart-NG-manual).

> **Unofficial and independent:** this project is not affiliated with, authorized, sponsored or endorsed by Vaillant or Netatmo. It is a community-maintained integration distributed under the MIT License.

This community project builds on the original integration by Mislav Mandarić.

It uses the Vaillant cloud's `homestatus` endpoint to improve the synchronization of room temperature, target temperature, operating mode and heating activity, with a legacy fallback when needed.

## 0.4.1-beta.2 field test

This beta uses the published API 0.7.3. Normal polling stays unchanged. After
eligible gaps or conflicts, the integration can make one extra read per affected
home in a refresh. It waits five seconds and limits the request to two seconds
within the refresh budget. A recovered gateway can restore pressure and fault
indicators even while a signal remains disputed.

After installing the beta, restart Home Assistant and check the existing entities.
Monitor normal use for 48 hours without forced refreshes. Compare History with
`homestatus partial` and `homestatus recovery` messages. Record any remaining
unknown or unavailable readings, especially pressure, RF and Wi-Fi, and the time
until they recover. A partial warning can occur even if recovery succeeds.

Please share timestamps with time zone, sanitized warning categories and recovery
outcomes in [#58](https://github.com/LEOSCHUMY/home-assistant-vaillant-vsmart-NG/issues/58).
Remove identifiers and private details. See the [recovery guide](docs/MIGO.md#optional-recovery-with-api-073).

## Features

| Platform | Functionality |
| --- | --- |
| Climate | Room temperature, target temperature, heating status and thermostat controls |
| Number | Default setpoint duration, room temperature offset when reported |
| Select | Active heating schedule |
| Sensor | Battery, energy, duration, water pressure, room temperature and other reported measurements |
| Binary sensor | Boiler status, fault indicators and connectivity when reported |
| Switch | Heating schedules, hot water boost, heating anticipation when reported |
| Water heater | Domestic hot water monitoring and control |

Additional improvements include:

- Improved synchronization of heating status and target temperature.
- Multi-home command routing.
- Thermostat and gateway device hierarchy.
- Coexistence with the original Vaillant vSMART integration.

Polling occurs approximately every five minutes. Available entities and controls depend on your equipment and API capabilities.

### Boiler operating modes (0.2.3)

Use `water_heater.set_operation_mode` on the **water heater** entity to change the boiler's system mode.

| Operation | Boiler mode |
| --- | --- |
| `heating` | Winter (heating and domestic hot water) |
| `hot_water_only` | Summer (domestic hot water only) |
| `stand_by` | Frost protection |

The climate entity's `auto` and `heat` settings control the room schedule and manual setpoint separately. Changing the boiler mode can interrupt space heating. Check the result in the official app and allow time for the next poll. If the boiler reports no usable thermostat ID or multiple distinct thermostat IDs, the integration raises an error before sending a command.

### Sensors for reported fields (0.3.0)

These read-only entities are created only when the account's API responses contain their
field, for vSMART and MiGo alike. They need no additional cloud requests.

| Platform | Entities |
| --- | --- |
| Sensor | Water pressure, room temperature/humidity, heating power request, battery state, WiFi/RF signal, firmware |
| Binary sensor | Boiler, eBus, maintenance, water-pressure and internal errors, boiler status, reachability |
| MiGo only | Boiler mode, Away, scheduled hot water |

Gateway connectivity uses `homestatus` first and checks the matching gateway in
`homesdata` if needed. The thermostat has its own connectivity sensor. Battery state
labels are translated in English and Italian. Automations still use the raw state
(for example, `high`). Wi-Fi and RF values have no unit until their scale is verified.

See [docs/MIGO.md](docs/MIGO.md) for the source of each value and when an entity is
unavailable.

### Heating anticipation and temperature offset (0.4.0)

These two settings are created when `homesdata` reports them, for vSMART and MiGo alike:

- **Heating anticipation:** a switch for each home, on the gateway device.
- **Temperature offset:** a number in °C for each room, on the thermostat device. It
  corrects the measured room temperature. Each room waits
  two seconds after the last edit before sending the final offset. Edits during
  that window replace the pending value. Writes already in progress finish normally.

After a change, the integration reads the value back for up to about 20 seconds and shows
the new one only once the cloud reports it. If that takes longer, the action ends with an
error, although the cloud accepted the command: check the value after the next refresh
before repeating it. The offset accepts −5 to 5 °C in steps of 0.1 °C, like the official
vSMART and MiGo apps.

See [docs/MIGO.md](docs/MIGO.md#settings) for the details.

### Manual setpoint end time

Starting with version `0.2.2`, the climate entity exposes `setpoint_end_time`
as an ISO 8601 timestamp in UTC when the Vaillant cloud reports the end of a
manual temperature override. You can use it in a dashboard and convert it to
local time. The attribute is `None` when the thermostat follows its schedule
or when the cloud does not provide a usable deadline.

## Installation

### HACS / Marketplace — recommended

Vaillant vSMART & MiGo NG is available in the HACS default catalog.

[![Open Vaillant vSMART & MiGo NG in HACS or Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=LEOSCHUMY&repository=home-assistant-vaillant-vsmart-NG&category=integration)

1. Open HACS or Marketplace.
2. Search for **vSMART** or **MiGo**. Earlier versions appear as **Vaillant vSMART NG**.
3. Install the latest stable release.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services → Add integration**.
6. Select **Vaillant vSMART & MiGo NG** and complete the configuration.

### Manual compatibility installation

The [manual compatibility distribution](https://github.com/LEOSCHUMY/home-assistant-vaillant-vsmart-NG-manual) is available for existing NG users who wish to retain the `vaillant_vsmart` domain.

Existing configurations, entity IDs and automations are not automatically migrated between domains. When upgrading older NG installations, update the component and its Python library requirement together to ensure namespace compatibility.

## Configuration

The integration requires the following application and account credentials.

| Field | Vaillant vSMART | MiGo |
| --- | --- | --- |
| Client ID | `na_client_android_vaillant` | `na_client_android_sdbg` |
| Client secret | Application client secret | Application client secret |
| Username | vSMART account username | MiGo account username |
| Password | vSMART account password | MiGo account password |
| User prefix | `vaillant` | `sdbg` |
| App version | `1.0.4.0` | `1.3.0.4` |

Use matching application credentials for your device. The application client secret is distinct from your account password.

The App version refers to the application used for cloud authentication.

For further information, see the [Home Assistant community discussion](https://community.home-assistant.io/t/added-support-for-vaillant-thermostat-how-to-integrate-in-official-release/31858).

Keep your credentials, client secrets and authentication tokens private.

## Compatibility and verification

- **Minimum Home Assistant version:** 2024.5.
- Automated regression tests cover both minimum and current Home Assistant environments.
- Both integration variants use the same [Next-Gen Python library](https://github.com/LEOSCHUMY/vaillant-netatmo-api-NG).

A compatible account and internet connection are required. For MiGo account settings, see the [profile guide](docs/MIGO.md). Manual upgrades and rollback still need field verification.

## Documentation

- [Changelog](CHANGELOG.md)
- [Contributing guidelines](CONTRIBUTING.md)
- [AI contributor guidelines — AGENTS.md](AGENTS.md)
- [Security and dependency management](SECURITY.md)
- [Manual compatibility distribution](https://github.com/LEOSCHUMY/home-assistant-vaillant-vsmart-NG-manual)
- [Compatibility and verification report](docs/COEXISTENCE_TEST.md)
- [Reported fields and MiGo support](docs/MIGO.md)

## Contributing and maintenance

This project is maintained by **[LEOSCHUMY](https://github.com/LEOSCHUMY)**.

Bug reports, suggestions, testing and pull requests are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) before submitting changes.

AI-assisted development follows the guidelines in [AGENTS.md](AGENTS.md), including Conventional Commits, testing requirements and the release process.

ChatGPT (OpenAI) assists with development, code review and documentation. Project decisions and releases remain the responsibility of the maintainer.

## Support development

If you find this integration useful, consider supporting its development on [Ko-fi](https://ko-fi.com/LEOSCHUMY).

Contributions, testing and feedback are equally welcome.

## Contributors

Thanks to everyone who develops, tests and documents this NG fork.

<!-- ng-contributors:start -->
<table>
<tr><td align="center"><a href="https://github.com/dwaardenburg"><img src="https://github.com/dwaardenburg.png?size=128" width="60" height="60" alt="dwaardenburg"><br>dwaardenburg</a></td><td align="center"><a href="https://github.com/FabioCamin8"><img src="https://github.com/FabioCamin8.png?size=128" width="60" height="60" alt="FabioCamin8"><br>FabioCamin8</a></td><td align="center"><a href="https://github.com/LeoAlioth"><img src="https://github.com/LeoAlioth.png?size=128" width="60" height="60" alt="LeoAlioth"><br>LeoAlioth</a></td><td align="center"><a href="https://github.com/LEOSCHUMY"><img src="https://github.com/LEOSCHUMY.png?size=128" width="60" height="60" alt="LEOSCHUMY"><br>LEOSCHUMY</a></td></tr>
</table>
<!-- ng-contributors:end -->

GitHub Actions lists authors of merged pull requests in this fork. To credit testers
and other contributors without a pull request, add their GitHub username to
[`.github/contributors.json`](.github/contributors.json).

## Credits

Based on the original [Vaillant vSMART integration by Mislav Mandarić](https://github.com/MislavMandaric/home-assistant-vaillant-vsmart).

Special thanks to the original contributors and projects:

- [oncleben31](https://github.com/oncleben31/cookiecutter-homeassistant-custom-component) — Home Assistant Custom Component Cookiecutter.
- [Ludeeus](https://github.com/custom-components/integration_blueprint) — integration blueprint.
- [pjmaenh](https://github.com/pjmaenh/home-assistant-vaillant) — original Vaillant integration.
- [philippelt](https://github.com/philippelt), [jabesq](https://github.com/jabesq), [samueldumont](https://github.com/samueldumont) and [superbunika](https://github.com/superbunika) — contributions and API research.

## License

This project is distributed under the [MIT License](LICENSE).
