# Dependency maintenance and security

## Runtime versus development

Home Assistant installs the integration requirement from custom_components/vaillant_vsmart_ng/manifest.json. requirements.txt describes a separate development/regression environment and does not upgrade or downgrade the user's Home Assistant. Keep the published library requirement aligned with the manifest; CI checks this. A library change must be released before the integration can adopt a new version.

The current regression environment follows the pins in requirements.txt on Python 3.14. The maintained tests use a small real-HA fixture with a mocked cloud client. They test coordinator/entity behavior, not integration config-entry loading, real authentication or every device control. No third-party HA test harness or resolver overrides are needed.

requirements-compat.txt is an isolated HA 2024.5.0 / Python 3.12 compatibility environment. Its historic core dependencies can have known vulnerabilities: passing those tests establishes API compatibility only. Do not deploy it as a security baseline or use its package versions to downgrade a running HA installation. Dependabot excludes this file from scheduled version updates. Security alerts can still appear. Review test tooling separately and keep it patched without raising the HA compatibility baseline. The minimum in hacs.json is unchanged and does not certify that old HA releases are secure.

## Compatibility alert review

The compatibility tests construct a Home Assistant instance in a temporary directory and mock the cloud client. The current suite does not start onboarding or the HTTP server, render Map or Statistics Graph cards, load Downloader or Konnected, or enable IPP discovery via Zeroconf. Reassess the relevant HA advisories if the fixture, enabled components, network exposure or runner isolation changes. Limit any risk acceptance to the reviewed alert and this test manifest.

## Audits and updates

Home Assistant 2026.12.2 [redirects `orjson` imports to the patched `meteorjson` implementation](https://github.com/home-assistant/core/pull/197772) and retains the installed `orjson==3.13.0` distribution for dependency compatibility. The audit checks installed distributions and still reports advisories for that version.

The Dependency security workflow scans every installed distribution in the current test environment using a separate pip-audit environment. It runs on PRs, pushes, weekly and on demand. Download the dependency-audit artifact within 30 days for the complete inventory and unfiltered JSON. The summary counts repeated records by package, version and advisory ID. Missing or skipped packages, scanner errors and unreviewed findings fail the job. A passing job can include warnings. The historic compatibility environment is outside this audit.

### Temporary CI decisions reviewed 2027-01-01

Both decisions expire at 00:00 UTC on 2027-01-31 and apply only with Home Assistant 2026.12.4. They do not change installations or suppress Dependabot alerts.

- **orjson 3.13.0** — PYSEC-2026-4403, PYSEC-2026-4404, PYSEC-2026-4405 and PYSEC-2026-4406. Require meteorjson 3.13.0 and meteorjson-orjson 0.1.0. Verify module identity, loads, dumps and a round trip in the HA interpreter. This checks ordinary imports only. The flagged distribution remains installed. See the [HA security update](https://www.home-assistant.io/blog/2026/12/11/critical-security-update-in-home-assistant-2026-12-2).
- **Pillow 13.0.0** — [CVE-2026-137940](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9). Accept the residual low-severity denial-of-service risk only for isolated CI. The regression suite does not process untrusted images with ImageMath. A source scan for ImageMath in HA, the API package, integration, scripts and tests invalidates this decision on a match. Static checks cannot rule out indirect use. Review when input handling changes and remove the exception when HA adopts a fixed version.

Before expiry, review upstream releases, run the full workflow and remove obsolete decisions. Any extension requires an explicit reviewed change to the policy and this rationale. Never override HA pins to make the check pass.

Dependabot groups Python and GitHub Actions version updates weekly. It does not merge or publish. Review HA/library compatibility and run the tests before accepting an update. Do not add global dependency overrides to the integration to bypass HA's package constraints.

On a GitHub fork, explicitly enable Dependabot version updates in Settings > Advanced Security (wording may vary), plus the dependency graph, alerts and security updates. A committed dependabot.yml alone is not proof that these settings are enabled.

For a production installation, collect package version metadata read-only and audit it in a separate environment. Never install development requirements or an audit scanner into the production HA container.
