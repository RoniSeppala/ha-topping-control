# Review against the guidelines of Home Assistant

Use this when: adding a platform, an option or a dependency, or checking whether the integration still follows the guidelines of Home Assistant.

Reviewed on 28 December 2026 for v1.2.0, against the [integration quality scale](https://contributors.home-assistant.io/core/quality-scale/) with its 54 rules and the [Marketplace requirements](https://contributors.home-assistant.io/marketplace/reference/repository-structure/). This is our own review. Home Assistant gives the levels of the scale only to integrations in its core, so do not claim a level.

**Result:** 45 rules are done and 9 do not apply. The scale still has the same rules as at the first review on 24 December 2026 for v0.9.0. Since then, the connection over USB has changed how some of them are met, and `reconfiguration-flow` now applies and is done. The [settled decisions](roadmap.md#settled-decisions) were checked against the rules at the first review, and none of them breaks one.

A rule about documentation counts as done when the README or a document in this folder covers it, because this integration has no page on the website of Home Assistant.

## Bronze

| Rule | Status | How, or why not |
| --- | --- | --- |
| `action-setup` | Done | `async_setup` registers the actions, independently of the entries |
| `appropriate-polling` | Done | Every 15, 30 or 60 seconds, as the user chooses. The device reports most changes itself in persistent mode |
| `brands` | Done | `brand/icon.png` and `icon@2x.png` in the integration |
| `common-modules` | Done | `coordinator.py` and `entity.py` |
| `config-flow` | Done | Every field has a description. What identifies the DAC is in the data of the entry: the Bluetooth address, a fingerprint of the serial number for USB, or both. Everything else is in its options |
| `config-flow-test-coverage` | Done | `tests/integration/test_config_flow.py` and `test_usb_setup.py`, including failures and another attempt after them |
| `dependency-transparency` | Does not apply | No requirements. The protocol is part of the integration. Core would expect it as a library of its own |
| `docs-actions` | Done | [Enabled choices](usage.md#enabled-choices), [PEQ](usage.md#change-the-peq), [PEQ profiles](usage.md#add-rename-import-and-export-peq-profiles) and [scenes](usage.md#save-a-scene) |
| `docs-conditions` | Does not apply | No conditions |
| `docs-high-level-description` | Done | [README](../README.md) |
| `docs-installation-instructions` | Done | [README](../README.md#installation) |
| `docs-removal-instructions` | Done | [README](../README.md#updating-and-removing) |
| `docs-triggers` | Does not apply | No triggers |
| `entity-event-setup` | Done | `CoordinatorEntity` subscribes and unsubscribes |
| `entity-unique-id` | Done | The unique ID of the entry and a key. A test fixes the list |
| `has-entity-name` | Done | `entity.py` |
| `runtime-data` | Done | `ToppingConfigEntry` |
| `test-before-configure` | Done | The setup reads the status once, over the connection that is being set up or added |
| `test-before-setup` | Done | The first status read decides, unless monitoring is off |
| `unique-config-entry` | Done | The unique ID is the Bluetooth address or the fingerprint for USB, depending on how the entry was created. One DAC can still get two entries, one for each connection, because Bluetooth does not tell the serial number. The setup [warns about this](usage.md#set-up-usb) if a DAC is discovered over Bluetooth |

## Silver

| Rule | Status | How, or why not |
| --- | --- | --- |
| `action-exceptions` | Done | A refused or failed change raises an error. Wrong input raises `ServiceValidationError` |
| `config-entry-unloading` | Done | Waits until every connection over Bluetooth and USB is closed |
| `docs-configuration-parameters` | Done | [Options](usage.md#options) |
| `docs-installation-parameters` | Done | [README](../README.md#setup) and [USB](usage.md#set-up-usb). The only field is the device, and USB has none |
| `entity-unavailable` | Done | Also immediately after a lost connection in persistent mode |
| `integration-owner` | Done | `codeowners` in the manifest |
| `log-when-unavailable` | Done | One message when the connection is lost and one when it is back, in both connection modes. Fresh mode logs an unreachable device as information and another failure as an error |
| `parallel-updates` | Done | `PARALLEL_UPDATES = 0` on every platform, see [below](#why-there-is-no-limit-for-parallel-updates) |
| `reauthentication-flow` | Does not apply | No account and no password |
| `test-coverage` | Done | More than 95 % in every module, with unit and integration tests [measured together](development.md#home-assistant-integration-tests-linux) |

## Gold

| Rule | Status | How, or why not |
| --- | --- | --- |
| `devices` | Done | One device per entry |
| `diagnostics` | Done | Without addresses, serial numbers, fingerprints and names |
| `discovery` | Done | Over Bluetooth. Not over USB: the integration looks for a DAC there only when the user adds one, as [described](usage.md#connection-over-usb) |
| `discovery-update-info` | Does not apply | The Bluetooth address or the serial number is the identity, and there is no network address that could change |
| `docs-data-update` | Done | [Connection modes](usage.md#connection-modes) |
| `docs-examples` | Done | [README](../README.md#automation-examples) |
| `docs-known-limitations` | Done | [README](../README.md#known-limitations) |
| `docs-supported-devices` | Done | [README](../README.md#what-you-need) |
| `docs-supported-functions` | Done | [Entities](usage.md#entities) |
| `docs-troubleshooting` | Done | [Troubleshooting](usage.md#troubleshooting) |
| `docs-use-cases` | Done | [Features](../README.md#features) and [examples](../README.md#automation-examples) |
| `dynamic-devices` | Does not apply | An entry is one device |
| `entity-category` | Done | Settings are configuration, codes and versions are diagnostic |
| `entity-device-class` | Done | Where one fits. There is none for a relative volume in dB |
| `entity-disabled-by-default` | Done | Raw codes and the switches for enabled choices |
| `entity-translations` | Done | [65 languages](translations.md) |
| `exception-translations` | Done | `errors.py` |
| `icon-translations` | Done | `icons.json`. A test requires an icon for every new entity |
| `reconfiguration-flow` | Done | Adds the other connection to an entry, or removes it again. The connection with which the entry was created is the identity of the device and cannot be changed |
| `repair-issues` | Done | `issues.py`, for the three problems that the user can solve: a DAC that does not answer, missing permissions for the Bluetooth adapter, and missing access to the USB connection |
| `stale-devices` | Does not apply | An entry is one device, and removing the entry removes it |

## Platinum

| Rule | Status | How, or why not |
| --- | --- | --- |
| `async-dependency` | Does not apply | No library of its own. All Bluetooth work is asynchronous, and USB is read and written in threads of its own |
| `inject-websession` | Does not apply | No web requests |
| `strict-typing` | Done | mypy in strict mode for the integration and its tests, in CI |

## Why there is no limit for parallel updates

`PARALLEL_UPDATES` with a value above 0 lets Home Assistant itself hold back changes: with 1, a second switch waits until the first one has finished. **Mute** would then wait too, although it has to [go before every waiting change](usage.md#device-control). The coordinator already sends one change at a time and knows which one is urgent, so the limit must stay at 0. A test turns a switch while another one is waiting, and checks that mute is sent first.

## Marketplace

| Requirement | Status |
| --- | --- |
| Public repository with a description, topics and issues | Done |
| `hacs.json` with a name and the lowest version of Home Assistant | Done |
| README, with the installation steps marked as not needed in the Marketplace | Done |
| Links that open the repository and the setup in the user's own Home Assistant | Done |
| One integration in `custom_components/`, with everything it needs inside, including the cards | Done |
| `manifest.json` with `version`, `documentation`, `issue_tracker`, `codeowners` and `name` | Done |
| Cards: `frontend` and `http` as dependencies, and a new address for every version | Done |
| Icon in `brand/` | Done |
| GitHub releases, with at least one that is not a pre-release | Done, since v0.7.1 |
| Validation by HACS and Hassfest without ignored checks | Done, for every pull request |
| Entry in the catalogue | Open, and possible since v0.7.1. The [maintainer submits it](roadmap.md#marketplace-catalogue) |
