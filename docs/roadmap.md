# Development roadmap

Use this when: choosing what to work on next, planning a task, or preparing a release. It says what comes next, in which order and why. **How far a release is, shows its [milestone](https://github.com/RoniSeppala/ha-topping-control/milestones)**, which is always up to date. Finished work is only [noted at the end](#done). Protocol facts, test results and safety rules are in the documents it links to.

## End goal

A Home Assistant integration for TOPPING audio devices that can be controlled over BLE. The DX5 II is the first device, and at present the only one available for testing. Other models follow [later](#more-topping-models), when the DX5 II is complete:

- Every setting that the official TOPPING Home app exposes over BLE is monitored, and controllable where control is verified on hardware ([capability inventory](control-protocol.md#capability-inventory-for-maintainer-review)). Firmware update, factory reset, clearing Bluetooth pairings and changing DC protection are [excluded by decision](control-protocol.md#excluded-by-decision).
- Every feature has simulated Home Assistant tests and supervised physical Home Assistant verification, recorded in the [verification results](verification.md).
- Dashboard cards ship with the integration and work with its entities.
- Installation and updates work through the Home Assistant Marketplace, and the documentation matches the behaviour.

Until then, do not describe the integration as one for the DX5 II only, and keep names, codes and ranges that belong to this model apart from what may be common to several devices. Do not build a general device layer before there is evidence from a second device.

## How to update this file

Only two kinds of PRs edit this file: [release PRs](releases.md#prepare-the-release), and tasks about the roadmap itself. Other PRs [leave it alone](agents/parallel-work.md#6-handoff), because otherwise they all conflict here.

- **The roadmap has the plan, the milestones have the state.** Goals, order, reasons and decisions belong here. Tasks, their steps and their progress belong in the issues of the [milestone](agents/parallel-work.md#milestones). Do not repeat them here.
- **The phases follow the releases.** Phase 1 is the next planned release, and the others follow in order. Each has a milestone. The maintainer decides the content.
- **In the release PR,** move the closed issues of the milestone to [Done](#done), and make the next release phase 1. Compare the phase with its milestone, so that both name the same tasks.
- **A task in phase 1** has one line with its goal and a link to its issue. Later phases may have plans without an issue. They get one when the work comes closer.
- **Hardware** means a supervised session with the DX5 II ([hardware testing](agents/parallel-work.md#5-hardware-testing)).
- Link evidence instead of repeating it. Progress, commands and blockers belong in the issue or PR.

## Next steps

The maintainer decided this order on 27 December 2026. v1.1.0 to v1.3.0 came before the test in everyday use, because each version contains the earlier ones, so one test covers v1.0.0 to v1.3.0.

1. **Test v1.3.0 in the maintainer's own Home Assistant**, starting with v0.8.1 and the [move to the new name](usage.md#move-from-topping-ble), and **use it every day for a few weeks**. The [list of what was not tested](untested.md) says what to look at. The older pre-releases need no test of their own and stay pre-releases.
2. **Make v1.3.x the regular release**, as [releases.md](releases.md) describes: v1.3.0, or v1.3.1 if a defect has to be fixed first. From then on, names, options, entities, actions and card options change only with a new major version.
3. **Submit it to the [Marketplace catalogue](#marketplace-catalogue).** Not earlier: v0.9.0 changed the values that automations use, v0.11.0 the name, and v1.0.0 the cards. New users should start with none of the old ones.

## Phase 1: v1.4.0

[Open and finished tasks](https://github.com/RoniSeppala/ha-topping-control/milestone/10). It builds on v1.3.0 and keeps names and options.

- **Set a volume while somebody turns the knob** ([#316](https://github.com/RoniSeppala/ha-topping-control/issues/316)): today such a change is mostly refused, and an automation stops with an error. A volume that is set should wait until the knob has been still for a moment, and then apply. Louder stays refused while the knob is moving. **Hardware** at the end.

## Without a fixed version

[Open and finished tasks](https://github.com/RoniSeppala/ha-topping-control/milestone/6). The maintainer decides which version, and when:

- **Home Assistant 2027.1** ([#263](https://github.com/RoniSeppala/ha-topping-control/issues/263)): test the integration with a beta and with the final version, and update the pinned versions. It brings new versions of the Bluetooth libraries, and the code for direct adapters uses private parts of one of them. A first check found one defect, which v1.1.0 fixes ([PR 265](https://github.com/RoniSeppala/ha-topping-control/pull/265)). With a nightly development version of 2027.1 from 29 December 2026, all simulated tests of that time passed ([PR 306](https://github.com/RoniSeppala/ha-topping-control/pull/306)), and so did a [supervised test](verification.md#acceptance-session-v130) with the DX5 II. The beta and the final version are still to be tested.
- **Working after a power cut without the TOPPING app** ([#158](https://github.com/RoniSeppala/ha-topping-control/issues/158)). The cause is known: the DAC waits for an authentication. The maintainer decides later whether the integration should do this. Until then, the [workaround](usage.md#after-the-dac-was-without-power) stays.
- **Other firmware versions** ([#150](https://github.com/RoniSeppala/ha-topping-control/issues/150)): control is allowed only with V2.63, as a precaution, because nothing else was tested. Compare what users report, and decide how a version is added: after a supervised test, or with an option that states the risk.

## Later: v2.0.0

[Open and finished tasks](https://github.com/RoniSeppala/ha-topping-control/milestone/4). The helper program is planned. The rest are ideas for much later that are not decided, and each needs answers before it becomes a task.

### Helper program for USB

In many homes the USB port of the DAC is connected to a PC or streamer for music, not to the computer that runs Home Assistant. That needs a small helper program on the other computer. It is a sister project with a repository of its own, and this integration can support it now that direct control works ([#241](https://github.com/RoniSeppala/ha-topping-control/issues/241)).

### More TOPPING models

Ask users of other models with Bluetooth control for the advertised name and a sanitised status, and start with reading only. Control of a model needs its own evidence and supervised tests, as it did for the DX5 II. The first candidate is the E50 II, which the official app also controls over Bluetooth. Asking owners can start earlier ([#150](https://github.com/RoniSeppala/ha-topping-control/issues/150)). Do not claim support from a simulation, because it can only repeat what was recorded from a DX5 II.

Other models can perhaps also be reached over USB: TOPPING's [browser tool](https://www.toppingaudio.com/download/topping-home-web-web-control-center) lists the DX1 II, DX5 II, E50 II, DX9 Discrete and D900. Each needs its own evidence and an owner who can test.

Then separate what is specific to a model (names, codes, ranges, features, tested firmware) from the common protocol, and offer only the entities that a model has. The name, domain and cards already fit several models, also devices that are not DACs.

### Home Assistant core

Perhaps. The integration would then come with Home Assistant. It would need the protocol as a separate library on PyPI, and the cards in a repository of their own. That is more to maintain and to release, and core has its own reviews and release dates. Until this is decided, everything stays in this repository.

## Independent of a release

- **Marketplace catalogue:** see [below](#marketplace-catalogue). After the regular release in the [next steps](#next-steps).
- **Bluetooth adapters connected directly:** collect the [reports of users](https://github.com/RoniSeppala/ha-topping-control/issues/new?template=direct-adapter.yml). Home Assistant OS, other adapters, and an adapter together with a proxy are untested. When Home Assistant uses the kernel client of its Bluetooth library itself, check whether [our own part](bluetooth.md#local-adapters-and-bluez) is still needed. Proposing the two missing pieces there would help (maintainer decision).
- **Languages:** use the corrections of native speakers. No translation was checked by one.
- **orjson advisories** ([#22](https://github.com/RoniSeppala/ha-topping-control/issues/22), blocked: no fixed release): update in a PR of its own when a fixed release fits Home Assistant. Home Assistant already imports a patched fork instead. Its support ends on 31 May 2027, so check the issue again before then and with each Home Assistant update.
- **Pillow advisory** ([#195](https://github.com/RoniSeppala/ha-topping-control/issues/195), blocked: no fixed release): update when Home Assistant uses a fixed version. Only the test environment contains Pillow.

### Marketplace catalogue

Goal: people find the integration by searching in the Home Assistant Marketplace, without adding the repository by its address. The Marketplace is the former HACS, and its catalogue is the repository [hacs/default](https://github.com/hacs/default). The review can take months. It needs a regular release, not a pre-release.

1. Check the [requirements](https://www.hacs.xyz/docs/publish/include/) again. They were met on 24 December 2026 ([review](quality-scale.md#marketplace)). The checks of HACS and hassfest must have passed before the release.
2. The maintainer submits the pull request, from a personal fork and a new branch, with `RoniSeppala/ha-topping-control` added in alphabetical order to the file `integration`. Only the owner or a major contributor may do this. An agent can prepare the text.
3. After it is merged, change the installation steps in the README.

## Settled decisions

The maintainer decided these from 24 to 26 December 2026. Do not plan or propose them again without new evidence. None of them breaks a rule of the Marketplace or of the [quality scale](quality-scale.md).

- **New installations keep the present default options.** This includes those that affect safety: control is off, and the volume limits start at −50 dB. Existing installations keep their settings.
- **The power and mute sensors stay**, although the control switches show the same state. The sensors also work while control is off, and removing them would break automations.
- **Reconfigure only adds or removes the second connection.** Since v1.2.0, USB can be added to a DAC that was set up over Bluetooth, and the other way round. The connection with which the entry was created identifies the device, so it cannot be changed: another Bluetooth address is another device.
- **No entity overrides in the cards.** A card is set up by its device.
- **The protocol and the cards are part of the integration**, so that one installation and one release cover everything. This rules out Home Assistant core, which is [perhaps a later goal](#home-assistant-core).
- **No cloud presets for the PEQ.** They do not fit a local integration.
- **No Auto EQ.** It was never captured, and it may need TOPPING's online service. Profiles of AutoEq can be imported as text instead.
- **PEQ profiles are deleted only in the TOPPING app.** A deleted profile is lost, and the later ones move to other slots.
- **The README stays in English** ([#237](https://github.com/RoniSeppala/ha-topping-control/issues/237)). An outdated translation of the safety advice is worse than none.
- **Returning from DAC mode with Auto Detect on is not refused.** Whoever uses Auto Detect takes this risk, and the [documentation](usage.md#changes-that-can-recall-a-louder-level) names it.
- **The name is TOPPING Control** (`topping_control`, [#232](https://github.com/RoniSeppala/ha-topping-control/issues/232)). It names neither a connection type nor a kind of device, so control over USB and other devices fit. There is no automatic transfer from TOPPING BLE.

## Done

By release. The [release notes](https://github.com/RoniSeppala/ha-topping-control/releases) say what changed for users, and [verification.md](verification.md) has the test results. Up to v0.10.0 the integration was called TOPPING BLE.

- **[v1.3.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v1.3.0):** PEQ changes that can be heard before they are stored, over USB ([#269](https://github.com/RoniSeppala/ha-topping-control/issues/269)), volume that follows a drag over USB ([#290](https://github.com/RoniSeppala/ha-topping-control/issues/290)) and through a local Bluetooth adapter ([#304](https://github.com/RoniSeppala/ha-topping-control/issues/304)), and a connection that stays when the knob is turned during a volume change ([#303](https://github.com/RoniSeppala/ha-topping-control/issues/303)). Also fixes from a review of the code ([#291](https://github.com/RoniSeppala/ha-topping-control/issues/291)), better accessibility of the cards and corrected translations ([#297](https://github.com/RoniSeppala/ha-topping-control/issues/297), [#298](https://github.com/RoniSeppala/ha-topping-control/issues/298), [#305](https://github.com/RoniSeppala/ha-topping-control/issues/305)), a warning before a second entry for the same DAC ([#300](https://github.com/RoniSeppala/ha-topping-control/issues/300)), and more reliable tests ([#293](https://github.com/RoniSeppala/ha-topping-control/issues/293), [#310](https://github.com/RoniSeppala/ha-topping-control/issues/310), [#313](https://github.com/RoniSeppala/ha-topping-control/issues/313)). Through an ESPHome proxy the replies are too slow for a drag, so the volume still changes there when the control is released.
- **[v1.2.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v1.2.0):** the DX5 II over USB with the same features as over Bluetooth ([#234](https://github.com/RoniSeppala/ha-topping-control/issues/234), [#276](https://github.com/RoniSeppala/ha-topping-control/issues/276), [#268](https://github.com/RoniSeppala/ha-topping-control/issues/268)), and automatic use of the other connection when one is lost ([#277](https://github.com/RoniSeppala/ha-topping-control/issues/277)). A shorter interval through an ESPHome proxy was measured and brought no gain, so it is not included ([#274](https://github.com/RoniSeppala/ha-topping-control/issues/274)).
- **[v1.1.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v1.1.0):** an action that saves the scenes C1 and C2 ([#262](https://github.com/RoniSeppala/ha-topping-control/issues/262)), media control for the player at the USB port ([#270](https://github.com/RoniSeppala/ha-topping-control/issues/270)), faster replies through a local Bluetooth adapter ([#272](https://github.com/RoniSeppala/ha-topping-control/issues/272)), a fix for an adapter or proxy that is removed during a connection ([PR 265](https://github.com/RoniSeppala/ha-topping-control/pull/265)), and the [evidence](usb-protocol.md) for reading the DX5 II over USB ([PR 267](https://github.com/RoniSeppala/ha-topping-control/pull/267)).
- **[v1.0.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v1.0.0):** a consolidated set of nine cards ([#231](https://github.com/RoniSeppala/ha-topping-control/issues/231)), actions and forms to add, rename, import and export PEQ profiles ([#238](https://github.com/RoniSeppala/ha-topping-control/issues/238)), a review of the whole repository with fixes ([#233](https://github.com/RoniSeppala/ha-topping-control/issues/233)), the decision about the README in other languages ([#237](https://github.com/RoniSeppala/ha-topping-control/issues/237)), tests against Home Assistant 2026.12.3 ([#252](https://github.com/RoniSeppala/ha-topping-control/issues/252)), and a browser test that works with Podman ([#240](https://github.com/RoniSeppala/ha-topping-control/issues/240)).
- **[v0.11.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.11.0):** the new name, TOPPING Control ([#232](https://github.com/RoniSeppala/ha-topping-control/issues/232), [#242](https://github.com/RoniSeppala/ha-topping-control/issues/242)), and an answer for a status read that a reload interrupts ([#239](https://github.com/RoniSeppala/ha-topping-control/issues/239)).
- **[v0.10.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.10.0):** a supervised test of v0.9.0 ([#222](https://github.com/RoniSeppala/ha-topping-control/issues/222)), changes of the PEQ filters with an option that limits the boost ([#223](https://github.com/RoniSeppala/ha-topping-control/issues/223)), the input level ([#224](https://github.com/RoniSeppala/ha-topping-control/issues/224)), a PEQ card, sliders that let go and the number format of the user ([#225](https://github.com/RoniSeppala/ha-topping-control/issues/225)), and a card for the settings ([#227](https://github.com/RoniSeppala/ha-topping-control/issues/227)).
- **[v0.9.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.9.0):** all languages of Home Assistant for the integration and the cards ([#175](https://github.com/RoniSeppala/ha-topping-control/issues/175), [#183](https://github.com/RoniSeppala/ha-topping-control/issues/183)), fixed option values and translated error messages ([#174](https://github.com/RoniSeppala/ha-topping-control/issues/174), [#176](https://github.com/RoniSeppala/ha-topping-control/issues/176)), a dial and a remote card with the buttons A, B, C1 and C2 ([#152](https://github.com/RoniSeppala/ha-topping-control/issues/152)), one design for all cards ([PR 189](https://github.com/RoniSeppala/ha-topping-control/pull/189)), names of the PEQ profiles ([#154](https://github.com/RoniSeppala/ha-topping-control/issues/154), [#206](https://github.com/RoniSeppala/ha-topping-control/issues/206)), recovery from internal errors ([#170](https://github.com/RoniSeppala/ha-topping-control/issues/170)), a fix for the volume dial ([#205](https://github.com/RoniSeppala/ha-topping-control/issues/205)), messages under **Repairs** ([#213](https://github.com/RoniSeppala/ha-topping-control/issues/213)), a form for mistakes in a language ([#207](https://github.com/RoniSeppala/ha-topping-control/issues/207)), a review against the [quality scale](quality-scale.md) and the Marketplace requirements ([#211](https://github.com/RoniSeppala/ha-topping-control/issues/211)), tests of every language in a browser ([#215](https://github.com/RoniSeppala/ha-topping-control/issues/215)), and fewer CI runs with a milestone for each release ([#221](https://github.com/RoniSeppala/ha-topping-control/issues/221)).
- **[v0.8.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.8.0):** Bluetooth adapters connected directly, without the GATT client of BlueZ ([#164](https://github.com/RoniSeppala/ha-topping-control/issues/164), [#155](https://github.com/RoniSeppala/ha-topping-control/issues/155)), help for a DAC that does not answer after it was without power ([PR 161](https://github.com/RoniSeppala/ha-topping-control/pull/161)), and the [list of what was not tested](untested.md) ([PR 167](https://github.com/RoniSeppala/ha-topping-control/pull/167)).
- **[v0.7.1](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.7.1):** the first regular release, with the [recorded results](verification.md#v070-acceptance-sessions) of v0.7.0 ([PR 156](https://github.com/RoniSeppala/ha-topping-control/pull/156)).
- **[v0.7.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.7.0):** compact, medium and expanded cards ([PR 146](https://github.com/RoniSeppala/ha-topping-control/pull/146)), changes that wait for each other ([PR 142](https://github.com/RoniSeppala/ha-topping-control/pull/142)), sensors and an action for the enabled choices ([PR 145](https://github.com/RoniSeppala/ha-topping-control/pull/145)), and the persistent mode as default ([PR 149](https://github.com/RoniSeppala/ha-topping-control/pull/149)).
- **[v0.6.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.6.0) and [v0.6.1](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.6.1):** the first dashboard card with its editor ([#67](https://github.com/RoniSeppala/ha-topping-control/issues/67), [PR 116](https://github.com/RoniSeppala/ha-topping-control/pull/116), [PR 120](https://github.com/RoniSeppala/ha-topping-control/pull/120), [PR 121](https://github.com/RoniSeppala/ha-topping-control/pull/121)), its test in a real browser ([PR 123](https://github.com/RoniSeppala/ha-topping-control/pull/123)), documentation for users ([PR 117](https://github.com/RoniSeppala/ha-topping-control/pull/117), [PR 127](https://github.com/RoniSeppala/ha-topping-control/pull/127)), and the icon ([PR 129](https://github.com/RoniSeppala/ha-topping-control/pull/129)).
- **[v0.5.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.5.0):** controls for the remaining settings, memory, scenes and remote buttons ([PR 99](https://github.com/RoniSeppala/ha-topping-control/pull/99), [PR 101](https://github.com/RoniSeppala/ha-topping-control/pull/101), [PR 103](https://github.com/RoniSeppala/ha-topping-control/pull/103)), the PEQ slot and filters read from the device ([PR 105](https://github.com/RoniSeppala/ha-topping-control/pull/105)), **Control state** and pending changes ([PR 107](https://github.com/RoniSeppala/ha-topping-control/pull/107)), and readable sensors ([PR 97](https://github.com/RoniSeppala/ha-topping-control/pull/97), [PR 113](https://github.com/RoniSeppala/ha-topping-control/pull/113)).
- **[v0.4.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.4.0):** display, filter, gain, balance, PEQ and crossfeed controls ([PR 81](https://github.com/RoniSeppala/ha-topping-control/pull/81), [PR 83](https://github.com/RoniSeppala/ha-topping-control/pull/83), [PR 85](https://github.com/RoniSeppala/ha-topping-control/pull/85)), the diagnostics download ([PR 66](https://github.com/RoniSeppala/ha-topping-control/pull/66)), and the captured commands for the remaining settings ([PR 77](https://github.com/RoniSeppala/ha-topping-control/pull/77), [PR 96](https://github.com/RoniSeppala/ha-topping-control/pull/96)).
- **[v0.3.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.3.0) and [v0.3.1](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.3.1):** power, volume, input and output control ([PR 31](https://github.com/RoniSeppala/ha-topping-control/pull/31), [PR 53](https://github.com/RoniSeppala/ha-topping-control/pull/53), [PR 55](https://github.com/RoniSeppala/ha-topping-control/pull/55)).
- **[v0.2.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.2.0):** mute control ([PR 17](https://github.com/RoniSeppala/ha-topping-control/pull/17), [PR 18](https://github.com/RoniSeppala/ha-topping-control/pull/18)).
- **[v0.1.0](https://github.com/RoniSeppala/ha-topping-control/releases/tag/v0.1.0):** discovery, status, polling and persistent monitoring ([PR 8](https://github.com/RoniSeppala/ha-topping-control/pull/8), [PR 12](https://github.com/RoniSeppala/ha-topping-control/pull/12), [PR 14](https://github.com/RoniSeppala/ha-topping-control/pull/14), [PR 15](https://github.com/RoniSeppala/ha-topping-control/pull/15)).
