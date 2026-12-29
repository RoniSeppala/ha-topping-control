# Verification results

Use this when: checking what has been tested, how and with which revision, or recording a new test session. The procedures are in [hardware-testing.md](hardware-testing.md), and the evidence for single commands is in [control-protocol.md](control-protocol.md).

## Verification status

The safety-relevant column is the physical Home Assistant test. It includes test installations. What has not been tested in an installation in normal use is in [a separate list](untested.md).

| Feature | Direct BLE experiments (Windows) | Simulated Home Assistant tests | Physical Home Assistant test | Details |
| --- | --- | --- | --- | --- |
| Discovery and read-only status | Done | Done | Done (PR 11, firmware V2.63, exact route and commit unconfirmed); fresh polling retested after its v0.3.1 changes (bridge, PR 75) | [Results](#physical-home-assistant-verification) |
| Configurable polling and pause | Not applicable | Done | Done (bridge, PR 75) | [Results](#windows-bridge-session-pr-75) |
| Persistent monitoring | Done (including a 25-minute idle period) | Done | Done (v0.3.0: monitoring and recovery after a proxy power cycle; bridge, PR 75: 45-minute session and Reconnect; ESPHome proxy, v0.4.0 and v0.7.0: 45-minute sessions, and a proxy power cycle in v0.7.0) | [v0.4.0](#esphome-proxy-session-v040), [v0.7.0](#v070-acceptance-sessions), [Persistent BLE](persistent-ble.md) |
| Standby and wake notifications | Done | Done | Done (bridge, PR 75) | [Standby investigation](persistent-ble.md#standby-and-wake-investigation-pr-15) |
| Remaining status fields (read-only) | Recorded full status and supervised front-panel observations | Done | Yes (bridge, PR 75: stable values and front-panel changes; PR 96: compared with the official app, and roughly with the device menus) | [Entities](usage.md#entities) |
| Mute control (preview) | Done | Done | Done (v0.3.0, both modes; ESPHome proxy, v0.4.0, v0.5.0 and v0.6.1, persistent mode) | [Control protocol](control-protocol.md) |
| Power control (preview) | Done | Done | Done (v0.3.0; early wake and wake while muted fixed and retested, bridge, PR 75; ESPHome proxy, v0.5.0 and v0.6.1, persistent mode) | [Results](#windows-bridge-session-pr-75) |
| Volume control (preview) | Direct BLE and official-app endpoint and step tests | Done | Done (v0.3.0; rapid changes and limit handling fixed and retested, bridge, PR 75; ESPHome proxy, v0.4.0, v0.5.0 and v0.6.1, persistent mode) | [Results](#windows-bridge-session-pr-75) |
| Input and output control (preview) | Direct USB/OPT and HPA BAL/LO BAL round trips; all choices captured using the official app | Done | Done (v0.3.0, including muted routing, memory rules and fixed DAC; ESPHome proxy, v0.6.1, persistent mode: USB, OPT, HPA BAL and LO BAL; local adapter, v1.0.0: each choice) | [Results](#v030-control-acceptance-pr-53) |
| Headphone gain, volume step and balance control (preview) | All offered values sent directly, with full status after each | Done | Done (bridge, PR 87; local adapter, v1.0.0) | [Results](#control-acceptance-session-pr-87) |
| PEQ and crossfeed control (preview) | All offered values captured using the official app; representative values replayed | Done | Done (bridge, PR 87; local adapter, v1.0.0: each choice except most PEQ slots) | [Results](#control-acceptance-session-pr-87) |
| Display, VU meter, PCM filter and polarity control (preview) | All values captured using the official app; representative values replayed | Done | Done (bridge, PR 87; ESPHome proxy, v0.4.0: display brightness only; local adapter, v1.0.0: each choice) | [Results](#control-acceptance-session-pr-87) |
| Device setup control: language, inputs, remote, keys, triggers, Bluetooth audio, aptX, USB mode (preview) | All offered values captured using the official app and sent directly | Done | Done (bridge, PR 109; ESPHome proxy, v0.5.0: display language only; local adapter, v1.0.0: each choice) | [Results](#v050-acceptance-session-pr-109) |
| Enabled inputs, outputs and switching ranges (preview) | Each choice captured using the official app and sent directly | Done | Done (bridge, PR 109; local adapter, v1.0.0) | [Results](#v050-acceptance-session-pr-109) |
| PEQ slot, filters and boost (read-only) | Query sent directly; units compared with the official app for one slot | Done | Done (bridge, PR 109; ESPHome proxy, v0.5.0: slot and boost shown) | [Results](#v050-acceptance-session-pr-109) |
| Pending values, waiting requests and control state | Not applicable | Done | Done (bridge, PR 109) | [Results](#v050-acceptance-session-pr-109) |
| Volume, PEQ and crossfeed memory, line out mode, scenes and remote buttons (preview) | Captured using the official app and sent directly | Done | Done (bridge, PR 109; ESPHome proxy, v0.5.0: volume memory only; local adapter, v1.0.0) | [Results](#v050-acceptance-session-pr-109) |
| Control in fresh mode through an ESPHome proxy | Not applicable | Done | Done (v0.7.0). It had failed in v0.6.1, where about half of the changes were not sent in time | [Results](#v070-acceptance-sessions) |
| Dashboard card of v0.6.1 | Not applicable | Done, in a real browser | Done in persistent mode (ESPHome proxy, v0.6.1) | [Results](#esphome-proxy-session-v061) |
| Compact, medium and expanded cards | Not applicable | Done, in a real browser | Done in persistent mode (ESPHome proxy, v0.7.0) | [Results](#v070-acceptance-sessions) |
| Queue of changes, and volume without a status read before it | Not applicable | Done | Done (bridge, v0.7.0, both modes) | [Results](#v070-acceptance-sessions) |
| Bluetooth adapter connected directly | Not applicable | Done | Done with one adapter in WSL (v0.8.0 candidate, both modes) and another one in native Linux (v0.9.0, both modes). It had failed in v0.7.0 | [v0.8.0](#local-adapter-session-v080), [v0.9.0](#native-linux-session-v090) |
| Dial and remote cards, buttons A, B, C1 and C2 on the cards, names of PEQ profiles, and texts in other languages | Not applicable | Done, in real browsers | Done in a test installation (v0.9.0, local adapter). v0.9.0 shows names only with exactly seven profiles. That was fixed and tested again in v0.10.0 | [v0.9.0](#native-linux-session-v090), [v0.10.0](#final-session-v0100) |
| Changing PEQ filters and the preamp, with the option **Maximum PEQ boost** | Filter and gain commands sent directly and read back | Done | Done in a test installation (v0.10.0, local adapter in both modes, ESPHome proxy in persistent mode) | [Results](#final-session-v0100) |
| Input level | Stream recorded, and compared with tones | Done | Done in a test installation (v0.10.0, local adapter and ESPHome proxy). The display on the card was not compared with a tone | [Results](#final-session-v0100) |
| PEQ and settings cards | Not applicable | Done, in real browsers | Done in a test installation (v0.10.0, local adapter). Of the settings, only the display brightness was changed | [Results](#final-session-v0100) |
| Adding, importing, renaming and exporting PEQ profiles | Commands for adding and renaming sent directly and read back | Done | Done in a test installation (v1.0.0, local adapter in both modes, ESPHome proxy in persistent mode) | [Results](#acceptance-session-v100) |
| The nine cards of v1.0.0 | Not applicable | Done, in real browsers | Done in a test installation for the main controls (v1.0.0, local adapter, by touch on a phone) | [Results](#acceptance-session-v100) |
| Saving the scenes C1 and C2 | Captured using the official app and sent directly | Done | Done in a test installation (v1.1.0, local adapter, persistent mode) | [Results](#acceptance-session-v110) |
| Media control, with play/pause, next and previous track | Functions assigned and pressed directly, and the keys received by the computer | Done | Done in a test installation (v1.1.0, local adapter), except the keys on the cards | [Results](#acceptance-session-v110) |
| Shorter connection interval through a local adapter | Interval changed with a script, and replies compared | Done | Done in a test installation (v1.1.0, up to 10 minutes on one connection) | [Results](#acceptance-session-v110) |
| USB connection: settings, PEQ and input level, and the automatic change to Bluetooth and back | Each command compared with Bluetooth, sent directly | Done | Done in a test installation (v1.2.0, one DAC, up to a few hours) | [Results](#acceptance-session-v120) |
| Volume that follows a drag | Rate of changes measured over USB, an adapter and a proxy | Done | Done in a test installation (v1.3.0, USB and local adapter), up to -85 dB | [First results](#volume-while-a-control-is-dragged-290), [v1.3.0](#acceptance-session-v130) |
| Knob turned while Home Assistant changes the volume | Done with a test program | Done | Done in a test installation (v1.3.0, USB and local adapter) | [Results](#acceptance-session-v130) |
| PEQ preview over USB | Recorded from TOPPING's web tool, and sent directly | Done | Done in a test installation (v1.3.0), muted or at -90 dB | [Results](#peq-preview-of-the-integration-269) |
| New connection after an ESPHome proxy was lost for good | Not applicable | Done | Done in a test installation (v0.10.0) | [Results](#final-session-v0100) |
| Sensors and action for the enabled choices | Not applicable | Done | Done (bridge, v0.7.0, both modes; names compared with the menus of the device) | [Results](#v070-acceptance-sessions) |

"Bridge" means a real Home Assistant Core connected to the DX5 II through a private test bridge to a Windows Bluetooth adapter. It does not verify the Home Assistant local-adapter or ESPHome proxy route. "ESPHome proxy" means the maintainer's own Home Assistant with a proxy as its only Bluetooth adapter. A local adapter was tested in [v0.7.0](#native-adapter-session-v070), [v0.8.0](#local-adapter-session-v080), [v0.9.0](#native-linux-session-v090), [v0.10.0](#final-session-v0100), [v1.0.0](#acceptance-session-v100), [v1.1.0](#acceptance-session-v110), [v1.2.0](#acceptance-session-v120) and [v1.3.0](#acceptance-session-v130).

## Simulated and direct tests

The direct Windows Bleak experiments retrieved three identical complete status responses with numbered application-level fragments and observed command `413` messages. All four established connections released successfully. Discovery through an ESPHome proxy has also been demonstrated. The Home Assistant integration is tested with synthetic advertisements and simulated GATT connections, including successful repeated transactions, failures, recovery and release of simulated connection resources. The production assembler successfully replays the recorded numbered fragments. Simulated Home Assistant transactions exercise the recorded response through local and proxy discovery paths.

## Physical Home Assistant verification

The maintainer reported successful physical testing of [PR 11](https://github.com/RoniSeppala/ha-topping-control/pull/11) in the following environment.

| Component | Tested version |
| --- | --- |
| Home Assistant OS | 18.4 |
| Home Assistant Core | 2026.12.2 |
| Home Assistant Supervisor | 2026.12.4 |
| ESPHome Device Builder | 2026.12.1 |
| ESPHome Bluetooth proxy | 2026.12.1 |
| TOPPING DX5 II firmware | V2.63 |
| TOPPING Bluetooth firmware | 1.04 |
| Integration | PR 11 |

Automatic discovery, BLE connection and protocol communication succeeded. All seven entities present in PR 11 functioned and synchronised with the DX5 II. Monitoring worked during device sleep, recovered after Bluetooth obstruction and automatically resumed following a Home Assistant restart. Polling stopped after integration removal. No unexpected physical device state changes were observed.

The exact tested commit and active Bluetooth connection route remain unconfirmed. See [the recorded transaction measurements](protocol.md#home-assistant-transaction-evidence). PR 11 did not include the configurable polling intervals, pausing, the output entity, persistent mode or the manual buttons. The PR 53 sessions below covered part of persistent mode, the output entity with HPA BAL and LO BAL, and **Retrieve status** as recovery in fresh mode. The [Windows bridge session](#windows-bridge-session-pr-75) covered the polling intervals, pausing, **Reconnect** and changes made on the device itself.

### v0.3.0 control acceptance (PR 53)

On 21 December 2026 the maintainer supervised and performed the [acceptance procedure](hardware-testing.md#mute-control-acceptance-test-preview) for revision `78f484ddff63f27351d918dbb303a86b92b25133`, installed through HACS, in two sessions of about 15 and 30 minutes. Environment as above (Home Assistant Core 2026.12.2, Supervisor 2026.12.4, ESPHome 2026.12.1); the maintainer reported an ESP32 ESPHome Bluetooth proxy route, not independently confirmed. All outputs and triggers were disconnected and competing controllers closed. Results are the maintainer's observations of the display, the entities and the debug logs.

| Area | Fresh | Persistent |
| --- | --- | --- |
| Monitoring with control disabled | Pass | Pass |
| Mute on, off and repeated requests | Pass | Pass |
| Volume steps, configured and reduced maximums, rejection above the maximum | Pass | Pass |
| Volume unavailable while muted | Pass | Pass |
| Power off, retained settings, wake after 65 s | Pass | Pass (wake starts after about 2 s, status after about 5 s) |
| Wake while muted | Rejected as designed | Not repeated |
| Wake within about 25 s of an integration power-off | Not tested | **Defect:** `state_mismatch`, read-only recovery in about 1 s |
| 1 dB step and misaligned request rejection | Pass | Not repeated |
| Input USB/OPT, output HPA BAL/LO BAL, unset-limit rejection | Pass | Pass |
| Muted routing in all four directions | Pass | Not repeated |
| Follow Input and Follow Output rejections | Not repeated | Pass |
| Fixed DAC: volume unavailable, LO ALL and wake gated by 0 dB limits | Not tested | Pass (one wake hit the defect above) |
| Rapid volume changes | **Defect:** error popups; entities once became unavailable until Retrieve status | **Defect:** error popups; the final value applied |
| ESPHome proxy power-cycle | Not tested | Pass; an unresolved disconnect stayed fenced until released, then monitoring resumed |

Control latency was about 0.3–0.5 s to the device, with about 1 s (persistent) and 3–5 s (fresh) until Home Assistant showed the confirmed state, which the maintainer judged acceptable.

No unrequested change to volume, mute, gain, input or output was observed; level changes on volume-memory and DAC-to-PRE transitions were device restorations of stored levels.

A Developer tools action on the unavailable Volume entity showed no error because Home Assistant drops unavailable entities from entity actions.

The defects fail safely. PR 55 (v0.3.1) fixes clearing a limit in the options form (the previous value was restored), adds −50 dB default limits for new entries, shows the pending volume target, caps the slider at the active limit and removes the error popups for superseded volume requests. The [Windows bridge session](#windows-bridge-session-pr-75) retested these fixes, except the default limits of new entries, and resolved the wake defect, the fresh-mode unavailability and wake while muted ([issue 56](https://github.com/RoniSeppala/ha-topping-control/issues/56)).

### Windows bridge session (PR 75)

On 22 December 2026 the maintainer supervised a session with Home Assistant Core 2026.12.2 on Linux. A private test component forwarded its Bluetooth calls to a Windows adapter and allowed only the commands of the current step. The device reported raw firmware versions 611, 611 and 260. All outputs and triggers were disconnected and the volume stayed at −90 dB or quieter. These results do not verify the local-adapter or ESPHome proxy route, or real advertisement expiry.

The monitoring checks and diagnosis used revision `4133e2e`. The fixes were then retested with revision `6ec23ad`.

| Area | Result |
| --- | --- |
| Fresh polling at 15, 30 and 60 s | Pass: 3, 3 and 10 cycles, one status request each, every connection released |
| Pause while idle and during a request, resume, reload, restart while paused | Pass: no requests while paused |
| **Retrieve status** and **Reconnect** | Pass, including Reconnect during a request and during the retry delay |
| System polling disabled | Pass in both modes: no periodic requests |
| Persistent session | Pass: one connection for 46 minutes, then a clean disconnect |
| Lost connection | Pass: monitoring recovered after about 10 s. A connection lost during a mute request reported an error, recovered by reading and did not resend the command |
| Front-panel volume, mute, input, gain, standby and wake | Pass: entities and events agreed, confirmed by the next full status |
| Entry removal | Pass: connection released, no further requests |
| Volume limits and pending target | Pass: the range stops at the limit, louder and unlimited increases are rejected without a write, clearing a limit unsets it |
| Wake 2 and 10 s after power-off, persistent | Failed before the fix, passed after it |
| Wake while muted | Pass after the fix in both modes: awake and unmuted at the stored volume |
| Rapid volume changes | Persistent passed before the fixes. Fresh failed in one of three bursts before the fix and passed three of three after it, with one connection and one volume write each |
| Failed fresh-mode write | Before the fix, entities were still unavailable 25 s later. After it, one status read restored them within about 16 s |

One fresh-mode volume request expired because its connection took 8.2 s to open. Nothing was written and monitoring stayed available. This is a known limitation of fresh mode with a slow connection.

The final full status matched the initial status in all 49 fields.

### Control acceptance session (PR 87)

On 22 December 2026 the maintainer supervised a second session with the same bridge, Home Assistant version and device firmware. Volume Memory was Disabled, all outputs and triggers were disconnected, and the volume stayed at −90 dB or quieter. It used revision `f35fc1d` of `main`; the fix and the crossfeed preset controls were then tested with revision `795f141`. The same limits on what a bridge verifies apply.

| Area | Fresh | Persistent |
| --- | --- | --- |
| Nine display, PCM filter and polarity selectors: another value and back | Pass | Pass |
| Headphone gain high and low, with HPA BAL and with HPA ALL | Pass | Pass |
| Volume step 1 dB and back; refused at −90.5 dB | Pass | Pass |
| Balance 0.5, −0.5 and 0 dB; the offered maximum follows the offset | Pass | Pass |
| PEQ off and on, slot EQ2 and EQ1 | **Failed**, passed after the fix | Pass |
| Crossfeed off, C and S presets; C1, C2, S1 and S2; S preset under mute | Pass | Pass |
| Gain, PEQ, slot, crossfeed and balance without their limit | Refused, nothing sent | Refused, nothing sent |
| Repeated values that the status confirms | Nothing sent | Nothing sent |
| Mute, a display change while muted, volume, USB/OPT, HPA BAL/LO BAL, standby and wake | Pass | Pass |
| Mute directly after an output change | Pass | Pass |
| Reload | No setter sent | No setter sent |

- **Defect found and fixed**: in fresh mode, a command sent right after a PEQ slot change failed before it was written. The device sends a long message about 1.5 s after the change, the integration disconnected during it, and the rest arrived on the next connection. The integration now waits for that message, also after a volume step change. Six slot changes and four step changes in a row then passed in each mode.
- **Front panel, persistent mode**: PEQ on/off, PEQ slot, balance, crossfeed and gain changes were all reported, and the entities matched the device afterwards.
- Two fresh-mode requests expired because opening the connection took too long. Nothing was sent, and repeating the request worked.

All 49 status fields matched the initial status at the end, except the sampling code, which was not compared. PEQ was on with slot EQ1, as before.

### Status field comparison (PR 96)

On 22 December 2026 the full status was compared with the settings pages of the official app, and every value that the app shows matched. The maintainer also checked the device's own menus and reported that everything seemed to match. The menus are arranged differently, so that check was approximate and not made field by field, and the input switching mode was not found there. Eight settings were then changed at the front panel, and the device reported each one ([details](control-protocol.md#remaining-settings-pr-96)). This session used a direct Windows connection, not Home Assistant.

### ESPHome proxy session (v0.4.0)

On 22 December 2026 the maintainer checked revision `b8c9398` of `main` in their own Home Assistant, with an ESPHome 2026.12.2 Bluetooth proxy as its only Bluetooth adapter. All results are maintainer observations. All outputs and triggers were disconnected and the volume was −90 dB or quieter.

| Area, persistent mode with 60-second polling | Result |
| --- | --- |
| Power, mute, input, output and volume entities compared with the display | Pass |
| Mute on and off | Pass |
| Volume −90.5 dB and back to −90 dB | Pass |
| Display brightness changed and restored | Pass |
| 45 minutes without interaction | Pass: the power entity was never unavailable, and the device settings were unchanged |

The other controls, fresh mode and recovery after a lost connection were not repeated through the proxy. Selecting a previous value again very quickly was sometimes ignored; see the known limitation under [command execution](bluetooth.md#command-execution-and-recovery). PR 89 later changed only the options dialog and the grouping of entities.

### v0.5.0 acceptance session (PR 109)

On 23 December 2026 the maintainer supervised a third session with the same bridge and device firmware. All outputs and triggers were disconnected, so louder levels were recalled without anything connected. The baseline was USB, HPA BAL, PRE, low gain, 0.5 dB steps, −90 dB and volume memory Disabled. It started with revision `8807ef2`; the fixes were then tested with revisions `a2f7f01`, `c7447d3` and `1a9c5bd`. The same limits on what a bridge verifies apply.

| Area | Fresh | Persistent |
| --- | --- | --- |
| Every device setup selector and switch: another value and back, under mute except **Input switching** and **Remote mute** | Pass | Pass |
| One choice of each range off and on; the choice in use | Pass | Pass; refused, nothing sent |
| USB mode, then another control | Pass | **Failed**, passed after the fix |
| aptX off and on; controls available again after 23 to 26 s | Pass | Pass |
| PEQ and crossfeed memory, all settings | Pass | Pass |
| PEQ slots EQ1 to EQ7: boost, filters and offered maximum | Pass | Pass |
| Remote button A with mute and brightness; with PEQ | Pass | Pass; **slot not updated**, passed after the fix |
| Loud changes, only while muted: volume memory, both scenes | Pass | Pass; refused while unmuted, nothing sent |
| Loud changes within the limits: level above the limit | Pass | Pass: muted first, then left muted with an error |
| Loud changes within the limits: level below the limit | Pass | Pass: muted, changed and unmuted |
| Loud changes at any time | Pass | Pass: one command |
| DAC mode on LO BAL and back, then an output change | Pass | **Unexpected level**, passed after the fix |
| Quick re-selection, and mute during other changes | Pass | Pass |
| Standby and wake | **Wake expired** in 3 of 4 first tries; the second try passed | Pass |
| Volume, and reload without a setter | Pass | Pass |
| Basic controls, standby and wake with **Power trigger** 12V, **Trigger output** Follow Line Out and **Remote mute** Input-based | Not run | Pass |
| Crossfeed C preset under mute; wake from muted standby with input-based mute (revision `1a9c5bd`) | Not run | Pass; the wake unmuted at the stored −90 dB |
| Changes at the front panel while muted: language, volume memory, output, line out mode DAC and back | Not run | Pass: followed, nothing sent |
| Unmuted output change after the DAC visit at the front panel | Not run | Pass: refused, nothing sent |

- **Defects found and fixed**
    - After a quick reconnection, the device first sent the rest of an earlier reply, and the connection was closed. This rest is now skipped.
    - After a USB mode change, repeated sampling reports blocked the next controls for some seconds.
    - A remote button with the PEQ function selects the next slot. The old slot stayed in place, and with it the old boost in the volume limits.
    - The first input or output change after DAC mode recalled another level although volume memory was disabled. It now follows the option for loud changes.
- **Mute held** in every direct test: all four inputs and seven outputs with each volume memory setting, both input switching modes, and all recalls with input-based mute. It also held during the changes at the front panel, including the fixed 0 dB of DAC mode. The rules that refused these changes were removed.
- **Direct tests of the remote buttons**: all 13 functions with button A under mute, and brightness and mute with button B.
- **Known limitation, fresh mode**: after standby, the first new connection often took a little more than 10 seconds with this bridge, so the wake request expired before anything was sent. Repeating it worked. Other connections took 0.1 to 4 s. One unmute expired for the same reason. Persistent mode is not affected, because it stays connected.

### ESPHome proxy session (v0.5.0)

On 23 December 2026 the maintainer checked revision `2fd12cc` of `main` in their own Home Assistant, with an ESPHome 2026.12.2 Bluetooth proxy as its only Bluetooth adapter. All results are maintainer observations. All outputs and triggers were disconnected and the baseline was the one of the session above.

| Area, persistent mode | Result |
| --- | --- |
| Control state, and entities compared with the display | Pass |
| PEQ slot and maximum boost shown | Pass |
| Mute on and off; volume −90.5 dB and back to −90 dB | Pass |
| Display language changed and restored | Pass |
| Volume memory changed to Follow output while unmuted | Pass: refused |
| The same while muted, then back to Disabled | Pass: recalled −55 dB, stayed muted, then returned to −90 dB |
| Power off and on | Pass |
| 15 minutes without interaction | Pass: the entities stayed available, and the device settings were unchanged |

The other new controls, fresh mode and recovery after a lost connection were not repeated through the proxy. PR 113 later added two read-only sensors and moved four raw sensors to the diagnostic section, without changing what is sent.

### ESPHome proxy session (v0.6.1)

On 23 December 2026 the maintainer checked the published v0.6.1 (`a500b85`) in their own Home Assistant, with an ESPHome Bluetooth proxy as its only Bluetooth adapter. All results are maintainer observations. All outputs and triggers were disconnected, the baseline was the one of the sessions above, and all volume limits were −82 dB. The integration had been removed and installed again before the session, so this was not a test of an update.

| Area | Persistent | Fresh, 15-second polling |
| --- | --- | --- |
| Adding the card on a computer and showing it on a phone, with control turned off | Pass, before the mode was set | Not repeated |
| Card: mute, volume by steps and by dragging, input, output, power | Pass: all matched the display, and nothing was sent while dragging | **Failed**: about half of the changes ended with "Control authorisation ended", from the card and from the device page |
| Highest level that the card offered | −83.5 dB with a limit of −82 dB, because the active PEQ slot could add 1.3 dB | Not repeated |
| Changes made on the device: volume, mute, input, output, headphone gain, standby and wake | Pass: followed almost at once | Not run |
| Proxy without power, then back | Unavailable after 42 s, recovered 48 s after power returned | Unavailable after about 30 s, recovered after about 45 s |
| Settings of the device at the end | As at the start | As at the start |

- **Changes in fresh mode expired before they were sent.** The most likely cause, inferred from the code and earlier timings, is that a change had 10 seconds for waiting, connecting and reading the status. The message means that nothing was sent, and at the end the device showed the expected settings. Because of this, v0.6.1 stayed a pre-release.
- **Delay in persistent mode:** about one second from Home Assistant to the device.
- **Not completed:** the 45 minutes without interaction were ended early by agreement and are not a result. The tests through the Windows bridge and with a native Bluetooth adapter were moved to the next version.

### v0.7.0 acceptance sessions

On 23 December 2026 the maintainer supervised two sessions, with all outputs and triggers disconnected. The device had firmware V2.63 and started at the baseline of the earlier sessions: USB, HPA BAL, PRE, low gain, −90 dB, unmuted and volume memory Disabled.

**Through a direct connection from a Windows PC.** The code was identical to the release (`ce9af08`), with Home Assistant 2026.12.2 and a private test bridge that blocks everything outside the plan. All status values were compared with the start after every group of tests.

| Area | Persistent | Fresh |
| --- | --- | --- |
| Settings without an effect on the level, remote buttons, crossfeed, PEQ slot, aptX | Pass | Pass |
| Queue: five changes at once, dragging the volume, mute before waiting changes | Pass, 8.9 s for five | Pass, 24 s for five |
| Enabled choices with sensors and action, and refusal of the one in use | Pass | Pass |
| Headphone gain while only LO BAL is active: volume and mute unchanged | Pass | Pass |
| Louder levels: refused while unmuted, allowed while muted, and with limits | Pass | Pass |
| DAC mode while muted, and return to PRE | Pass | Pass |
| Changes without protection, first output change after DAC mode, USB mode, settings that once turned control off | Pass | Not run |
| Standby, wake and reload | Pass | Pass |
| Single changes confirmed, typical time | 114, 3.0 s | 98, 4.3 s |
| Requests that expired | 0 | 0 |

- **Volume in persistent mode** was sent 0.16 seconds after the request, and acknowledged after another 0.13 to 0.23 seconds.
- **Names of the enabled choices:** the action enabled USB and COAX, LO ALL, HPA BAL and LO SE, F-1, F-4 and F-6, EQ1, EQ4 and EQ9, and C2, S1 and S4. The maintainer saw exactly these in the menus of the device.
- One start failed because a scan of 8 seconds did not find the device. Nothing was connected or sent, and the next one worked.

**Through an ESPHome proxy.** The maintainer installed the published v0.7.0 in their own Home Assistant, as an update from v0.6.1. These are maintainer observations, without counts.

| Area | Result |
| --- | --- |
| Update: options kept | Pass. The cards appeared only after the page was reloaded, because the entry had been disabled during the restart |
| Fresh mode: single changes, and three at once | Pass, "worked perfectly" |
| New cards in persistent mode, on a computer and a phone, compared with the display | Pass, "worked flawlessly" |
| 45 minutes in persistent mode, from 17:54, with the controls in use during the first 15 minutes | Pass. **Power** was never unavailable in the history |
| Proxy without power, then back | Pass. The entities became unavailable after 16 seconds, and were available again 60 seconds after the proxy had power |

v0.7.0 stays a pre-release. v0.7.1 has the same code apart from the version number, with updated documentation.

**Not tested:** a new installation of v0.7.0, and a screen reader.

### Native adapter session (v0.7.0)

On 23 December 2026, from 19:18 to 20:08, the maintainer supervised a test without a proxy ([#155](https://github.com/RoniSeppala/ha-topping-control/issues/155)). All outputs and triggers were disconnected, and the device started at the usual baseline. The MediaTek RZ616 adapter of a Windows PC was passed to Linux in WSL (kernel 6.18.58.1), with BlueZ 5.85 and the Home Assistant 2026.12.2 container. Every connection was recorded with `btmon`. "Changed BlueZ" is the same version without its write to Client Supported Features.

| Area | BlueZ 5.85 | Changed BlueZ |
| --- | --- | --- |
| Adapter found, discovery of the device | Pass | Pass |
| Setup | **Fail**: `cannot_connect`, no answer after the write. The same in the [repeated test](#repeated-test-with-the-unchanged-bluez) without Home Assistant | Pass on the third attempt. The first two failed to connect |
| Status, compared with the baseline | Not reached | Pass, 4 of 4 in each mode |
| Mute, unmute, volume from −90 to −85 dB, USB and OPT, HPA BAL and LO BAL, standby and wake, with limits of −82 dB | Not reached | Pass, 11 of 11 in each mode. Persistent 0.1 to 5.4 s, fresh 8 to 21 s |
| Bluetooth service restarted in persistent mode | Not reached | Pass, full status after 13.4 s |
| 15 minutes in persistent mode, control off | Not reached | **Fail**: four connections ended after 50 seconds each, and most of the time there was none. The fifth lasted until the end of the test |

The maintainer confirmed that the display followed the changes and that nothing unexpected happened. At the end all status values were the same as at the start. The causes are described under [local adapters and BlueZ](bluetooth.md#local-adapters-and-bluez).

Between the two columns the device was turned off and on. It then answered neither the changed BlueZ nor the maintainer's own Home Assistant with its ESPHome proxy, until the TOPPING app had connected once. That is not related to the adapter, and was [explained later](control-protocol.md#authentication-after-a-power-cut-pr-226) for [#158](https://github.com/RoniSeppala/ha-topping-control/issues/158).

#### Repeated test with the unchanged BlueZ

The first attempt with the unchanged BlueZ could not rule out that the device was already silent for the reason in #158. The maintainer therefore supervised a second test on the same day, from 20:51 to 20:53, with the same adapter and with the outputs isolated. The device had not been without power since the TOPPING app last connected. A small read-only script connected with Bleak 3 times, without Home Assistant, and sent only the status request.

| Order | BlueZ | Result |
| --- | --- | --- |
| 1 | Changed | Pass, full status with 49 fields |
| 2 | 5.85 | **Fail**: no answer to the write to Client Supported Features, and subscribing failed. The status request was not sent |
| 3 | Changed | Pass, full status with 49 fields. The device had not been turned off |

Both status reads matched the baseline, apart from the sampling rate, which is not a setting. This confirms the write as the cause of the failed setup.

**Limits of both tests:** one adapter, inside WSL, and two attempts with the unchanged BlueZ, of which one was through Home Assistant. Home Assistant OS was not used.

### Local adapter session (v0.8.0)

On 23 December 2026, from 21:15 to 21:49, the maintainer supervised a test of the [new connection](bluetooth.md#local-adapters-and-bluez) through a local adapter ([#164](https://github.com/RoniSeppala/ha-topping-control/issues/164)). The adapter, Linux, the Home Assistant container and the isolated outputs were the same as in the [session with v0.7.0](#native-adapter-session-v070). BlueZ 5.85 was unchanged. The container had the permissions `NET_ADMIN` and `NET_RAW`. The results are for commit `00b3d0f`.

| Area | Result |
| --- | --- |
| Entry removed, and the device discovered and set up again | Pass, 22.9 s |
| Connection of an entry that was already set up | Pass, connected in 5.4 s |
| Status, compared with the baseline | Pass in both modes |
| Mute, unmute, volume from −90 to −85 dB, USB and OPT, HPA BAL and LO BAL, standby and wake, with limits of −82 dB | Pass, 11 of 11 in each mode. Persistent 0.2 to 6.2 s, fresh 10.5 to 28.5 s |
| Bluetooth service restarted in persistent mode | Pass, full status after 110 s. For about 90 s of that, Home Assistant's scanner found no device, until Home Assistant restarted it |
| 15 minutes in persistent mode, control off | Pass, one connection throughout, 53 of 53 statuses matched |
| Home Assistant restarted | Pass, the connection was released in about 2 s |

A script compared the full status after each change with the expected one, and at the end all values were the same as at the start. A recording with `btmon` covered every connection. The new client made 22 connections up to 21:33. In those the interval request of the device was never rejected, and nothing was written to Client Supported Features. In fresh mode every change waits for a connection of its own, which took up to 15.4 s of the 25 s allowed.

Two earlier runs on the same day led to this version. A read-only script proved the method first: it held a connection for 78 seconds. The first run in Home Assistant then used BlueZ by mistake, because the integration asked too early whether the adapter could see the device. A regression test covers that.

**Limits:** one adapter, inside WSL, with firmware V2.63. Not tested: Home Assistant OS, a Raspberry Pi or another adapter, a local adapter together with a proxy, several Bluetooth devices at once, and sessions longer than 15 minutes.

### Native Linux session (v0.9.0)

On 24 December 2026, in the evening, the maintainer supervised a test of v0.9.0 ([#222](https://github.com/RoniSeppala/ha-topping-control/issues/222)) in a test Home Assistant that existed only for this session. It ran in the Home Assistant 2026.12.2 container on Fedora 45 with BlueZ 5.88 and an Intel AX211 adapter, with the permissions `NET_ADMIN` and `NET_RAW`. Only power and USB were connected to the DX5 II (firmware V2.63). It was at −90 dB, USB and HPA BAL, and the limits were −82 dB. The cards ran in a real browser.

| Area | Result |
| --- | --- |
| Setup with v0.8.0, then update to v0.9.0 | Pass. Setup took 13.5 s. The update kept all entities and options |
| Automation with an option value of v0.9.0 | Pass. The same automation with the old value changed nothing |
| Volume, mute, and refusal of a volume above the limit | Pass in persistent and fresh mode |
| Buttons A and B on the remote card, set to mute | Pass. The card showed the change after about 5.3 s |
| Scenes C1 and C2 while not muted | Refused with a message, as intended |
| Options, cards and an error message in English, Finnish and Arabic | Pass, with decimal commas in Finnish, and from right to left in Arabic |
| Knob turned down while the dial was held, and while a slider was held | Pass. Both followed the device, and nothing was sent when they were released |
| 15 minutes in persistent mode | Pass, one connection throughout |
| Names of the PEQ profiles | Pass with seven profiles: the names were in the order EQ1 to EQ7. **Fail** with eight: no names were shown |
| PEQ slot EQ8 chosen on the device | **Fail**: the filters of EQ8 were read, but **PEQ slot** was unknown |

The two failures change no setting, and are to be fixed for v0.10.0 ([#223](https://github.com/RoniSeppala/ha-topping-control/issues/223)). The maintainer compared the display with Home Assistant during the test, and nothing unexpected happened. At the end the status and the filters of EQ1 to EQ7 were the same as in a backup from the start.

The same session recorded the [PEQ edits](control-protocol.md#peq-edits-pr-226), the [live meter stream](protocol.md#live-meter-stream) and the [authentication after a power cut](control-protocol.md#authentication-after-a-power-cut-pr-226) without Home Assistant, over a direct connection and an ESPHome proxy.

**Limits:** one adapter, one computer, and a test installation. Not tested: Home Assistant with the ESPHome proxy, a new name in Home Assistant after a profile was renamed, the messages under **Repairs**, and the recovery from an internal error.

### Final session (v0.10.0)

In the night from 24 to 25 December 2026 the maintainer supervised a test of the features for v0.10.0 before they were merged. The test Home Assistant, computer, adapter and device were the same as in the [session before](#native-linux-session-v090), and an ESP32 with ESPHome served as a Bluetooth proxy for a part of it. Only power and USB were connected, at −90 dB, USB and HPA BAL. All edits went to PEQ profiles that were made for the test. The cards ran in Chromium.

The code was a local combination of the three pull requests: [PR 228](https://github.com/RoniSeppala/ha-topping-control/pull/228) at `e3fee52`, [PR 229](https://github.com/RoniSeppala/ha-topping-control/pull/229) at `ec78ee5` and the settings card of [PR 230](https://github.com/RoniSeppala/ha-topping-control/pull/230) at `80a4e99`. Two defects were found, fixed in `99c7a89` and `c7ccc19`, and tested again in the same session. The merged code of the integration and the cards is the same as what was tested at the end. After the fixes, the cards were not used with the device again.

| Area | Result |
| --- | --- |
| 28 edits in persistent mode: every filter type, the limits of gain, frequency and Q, filter on and off, and the preamp | Pass. The whole slot was read back as calculated, after about 5 s each |
| Left and right channel separately, an edit while muted, during a volume change and during a change of the profile | Pass |
| 21 edits that must be refused, for example above **Maximum PEQ boost** | Pass. Nothing changed, and the Bluetooth recording shows no command that changes a setting |
| 4 edits and a refusal in fresh mode | Pass, 11 to 18 s for each edit |
| Reload during an edit | **Fail**, then pass: the caller got no answer. With the fix it gets an error. The filter had either its old or its new values |
| 7 edits and a refusal through the ESPHome proxy | Pass |
| Network of the proxy cut during an edit, three times | Pass. A timeout was reported, the filter had either its old or its new values, and nothing else changed |
| Proxy lost for good, with the local adapter as the other way | **Fail**, then pass: there was no new connection within 4.5 minutes. With the fix, the integration was connected again after about 160 s |
| Profile deleted in the TOPPING app, so that the next one moved from EQ9 to EQ8 | Pass. An edit for the old number was refused, and one for the new number was read back as calculated |
| Input level with one and two viewers | Pass, 12.5 to 13 values per second. Tones of −40 dBFS on the right channel were shown there |
| PEQ card: typed values, slider, filter type, filter off and on, and a refused boost | Pass. Each change sent one command, and looking or dragging sent none |
| Knob turned while the volume dial and slider were held, and a filter changed elsewhere while its slider was held | Pass. The control let go, and nothing was sent on release |
| Settings card: all four tabs, and the display brightness | Pass. Each list showed a value, and looking at the tabs sent nothing |

At the end the status, the seven profiles of the maintainer and their names were the same as in a backup from the start, and the maintainer compared the display. Volume, mute, gain, input and output never changed unexpectedly.

**Limits:** a test installation, one computer, one adapter and one proxy. Not tested: EQ10, other settings than the display brightness through the settings card, the input level on the card against a tone, the calculated curve of low-pass and high-pass filters against the device, Firefox, Safari, a phone or tablet, and a second connection while a lost proxy still holds the device.

### Profile commands and power cut (PR 251)

On 26 December 2026 the maintainer supervised a test of the commands for adding and renaming PEQ profiles ([results](control-protocol.md#peq-profiles-add-and-rename-pr-251)), and of the steps after a power cut. The computer, adapter and device were the same as in the session before. Only power and USB were connected, at −90 dB, USB and HPA BAL.

For the power cut, the code of [PR 245](https://github.com/RoniSeppala/ha-topping-control/pull/245) at `1032273` ran in a test installation of Home Assistant 2026.12.2, in persistent mode with **Device control** off. The DAC was without power for 15 seconds. The steps in [After the DAC was without power](usage.md#after-the-dac-was-without-power) were followed as they are written.

| Step | Result |
| --- | --- |
| Setup under the new name TOPPING Control, with the local adapter | Pass. The DAC was discovered, and volume, input, output and mute were as on the display |
| Power cut | The values became unavailable. Afterwards the DAC accepted connections and answered no read |
| Message under **Repairs** | Pass. It appeared after three unanswered reads, about 3 minutes after the values became unavailable |
| Connect once with the TOPPING app, and close it | Pass |
| Home Assistant reads the DAC again by itself, without a reload | Pass, 8 s after the app was closed, because the next attempt was due. The longest wait between attempts was not tried |
| Message under **Repairs** disappears | Pass |
| Settings and profiles | The same as in a backup from the start |

The app was first closed before it had connected, by a mistake of the test script. Home Assistant stayed without values, and the step was repeated.

**Limits:** a test installation, one computer and one adapter, and a DAC that had been without power before the session as well. Not tested: a proxy, fresh mode, and **Turn off Monitoring enabled** for an app that cannot connect.

### Acceptance session (v1.0.0)

On 27 December 2026 the maintainer supervised a test of the merged code for v1.0.0, `main` at `70166f6`. The release pull request changes no other code after it. The test Home Assistant (2026.12.2), computer, adapter and device (firmware V2.63) were the same as in the [final session of v0.10.0](#final-session-v0100), and an ESP32 with ESPHome served as a Bluetooth proxy for a part of it. Only power and USB were connected, at −90 dB, USB and HPA BAL, and the limits were −82 dB. The cards were used by touch in Chrome on an unfolded folding phone with Android. Test profiles were only written to free slots and deleted in the TOPPING app.

The DAC had been without power before. It answered the first reads only after the TOPPING app had connected once, as [described](usage.md#after-the-dac-was-without-power).

| Area | Result |
| --- | --- |
| Update from v0.11.0 | Pass. The entry, 144 entity IDs, 12 options and all settings of the device stayed the same |
| Every choice of every setting: inputs, outputs, gain, step, balance, crossfeed, display, language, keys, remote control, triggers, Bluetooth audio, USB mode, PCM filter, polarity, and PEQ and crossfeed memory | Pass, about 140 changes. Each was confirmed by the device, and nothing else changed. −82 dB was allowed and −81.5 dB refused, also when only the balance would exceed the limit |
| Lists of enabled inputs, outputs, filters, PEQ slots and crossfeed presets | Pass |
| Volume memory with each choice, while muted | Pass. The stored levels appeared, and the device stayed muted |
| Auto Detect at high gain with volume memory, in both orders | Refused with a message, as intended. Nothing changed |
| Input change at high gain while muted | Refused with a message, as intended. Nothing changed |
| Adding, importing, renaming and exporting PEQ profiles: persistent mode, fresh mode, and through the ESPHome proxy | Pass. Adding took 8 to 14 s and renaming 6 to 9 s. Each profile was read back, and the export had the same filters as the import. The other profiles and all settings stayed the same |
| 5 invalid requests for a profile, and an eleventh profile | Refused with a message. Nothing changed |
| PEQ card on the phone: import, rename and export | Pass. With ten profiles, it offered no new one |
| Cards on the phone: volume slider, dial, − and +, mute, input, output, PEQ on and off, PEQ slot | Pass |
| Knob turned while the slider and the dial were held on the phone, by touch events of the test tool | Pass. Both let go and followed the device. Nothing was sent, also not on release |
| Standby through Home Assistant and wake at the device, twice | Pass. The full status followed about 3 s after the wake, and no setting changed |
| Scenes C1 and C2 while muted | Pass. The device stayed muted, and unmuting was refused at their stored levels of −55 and −35 dB |
| DAC mode while muted, with LO BAL | Refused with limits of −82 dB. With 0 dB for the line outputs: pass. Leaving it recalled −35 dB, and the device stayed muted |
| Input changed at the device after DAC mode, while muted | Pass. The device did not report the recalled level, and Home Assistant read a new status about 1.5 s after the change |
| Input changed at the device without DAC mode before it, four times | Pass. Each input was shown, at an unchanged level |
| Remote buttons A and B, with the functions PEQ, Dim screen and Mute | Pass. The dimmed display was not confirmed by eye |
| Volume through the ESPHome proxy | Pass. The local adapter was off in Home Assistant, and its recording shows no traffic |

At the end all settings, the seven profiles of the maintainer and their names were the same as in a backup from the start, and the maintainer compared the display. The device never became louder or unmuted unexpectedly.

**Limits:** a test installation, one computer, one adapter, one proxy and one phone. Not tested: everyday use, the update through the Marketplace, filter changes by touch, an input change at the device at high gain with volume memory on, Safari, an iPhone or iPad, and the Home Assistant apps.

### Acceptance session (v1.1.0)

On 27 December 2026 the maintainer supervised a test of the code for v1.1.0 before the last two pull requests were merged: `main` at `bb078b6`, with [PR 271](https://github.com/RoniSeppala/ha-topping-control/pull/271) at `79250ff` and [PR 273](https://github.com/RoniSeppala/ha-topping-control/pull/273) at `472cad9`. After the test, both changed only documents, tests and one comment, and the release pull request changes no other code. The test Home Assistant (2026.12.2) ran in a container on Fedora 45 with Linux 7.3 and a local adapter, in persistent mode. The device had firmware V2.63, only power and USB were connected, and it was muted except for the wake at −90 dB. The limits were −82 dB.

After each step, all settings were read [over USB](usb-protocol.md), independently of Home Assistant. The computer at the USB port logged the media keys that it received, and the traffic of the adapter was recorded.

| Area | Result |
| --- | --- |
| Media control with remote buttons A and B: single presses, 5 and 10 quick ones, and a mix of 6 | Pass. All 50 keys arrived in the right order, and no press reported an error. The original function came back every time, no other setting changed, and the select kept showing the original function |
| Time until the key arrived | 0.16 to 0.23 s with the shorter interval, and about 0.1 s for each further key. The first key after a reload took 0.87 and 1.15 s, because the interval was not yet shorter |
| Remote button A permanently on Play/Pause | Pass. 3 of 3 keys arrived, and the function stayed |
| Home Assistant killed at the first of ten keys | Pass. Button A was left on Next Track. Its original function was back 10 s after the kill, and nothing else had changed |
| Saving C1 with another display brightness | Pass. Saving changed no setting, and the next recall showed the new brightness and no other difference |
| Saving C1 and C2 with their own content | Pass. Each recall gave the same settings as before the test. The device stayed muted |
| Standby for 20 s and wake through Home Assistant | Pass. The connection stayed open, and no setting changed. Waking ended mute, as expected |
| Shorter connection interval | Pass on all six persistent connections: 45 ms with a latency of 0, about 8 to 11 s after connecting. Before that, the device had asked for 105 ms with a latency of 4 on five of them |
| Longest connection | 10 minutes and 28 seconds, with the standby, all scene commands and a status every minute. It kept 45 ms, and the test ended it. No connection ended by itself |

At the end all settings, the seven profiles of the maintainer and their names were the same as in a backup from the start, and the maintainer compared the display. The device never became louder or unmuted unexpectedly.

**Limits:** a test installation, one computer and one adapter. Not tested: everyday use, fresh mode, an ESPHome proxy, the media keys on the cards with the real device, a connection that is lost during a press, a function that is changed at the device just before a press, and hours on one connection. The device never asked for its own interval after the integration had asked for the shorter one, so that this is accepted is still inferred.

### Acceptance session (v1.2.0)

On 28 December 2026 the maintainer supervised a test of the code for v1.2.0 before the last pull requests were merged: `main` at `be43230` or later with the open pull requests for USB in the morning, and in the evening the tree of [#285](https://github.com/RoniSeppala/ha-topping-control/pull/285) and [#286](https://github.com/RoniSeppala/ha-topping-control/pull/286) together. The test Home Assistant (2026.12.3) ran in a container on Fedora 45 with Linux 7.3 and a local adapter, in persistent mode, with the DAC connected over USB and Bluetooth. The device had firmware V2.63, only power and USB were connected, and it was muted or at -82 dB or lower. The limits were -82 dB. While the cable was in, the settings were read over USB after each step, independently of Home Assistant.

| Area | Result |
| --- | --- |
| Update from v1.1.0, then USB added to the existing DAC | Pass. The entry, 144 entity IDs, 13 options and all settings stayed the same. The serial number of the DAC was not found in the log, the diagnostics or the stored data |
| Volume card on the phone, mute and input by touch over USB | Pass |
| Knob turned at the DAC, 4 steps down and up | Pass. Each step was shown and is in the history |
| Cable pulled while idle | Pass. On Bluetooth after 6.7 s, back on USB 63 s after the cable was in again. The same entities, no setting changed |
| Cable pulled during a volume change | Pass. The step that was interrupted was applied once and reported as an error, and nothing was repeated. On Bluetooth after 4.6 s |
| Every choice of every setting in this test over USB | Pass, about 130 changes, 0.6 s on average. One defect was found and fixed: Bluetooth audio could not be changed, because the DAC reports a restart of its Bluetooth |
| The same over Bluetooth | Pass, 3.1 s on average. One change was refused before it was written, because the DAC reported its PEQ by itself at that moment. It worked when it was repeated, and in 4 more attempts |
| Volume over USB, up to -82 dB | Pass, 0.5 s on average. -81.5 dB was refused |
| All 4 inputs and 7 outputs over USB, muted | Pass |
| USB mode over USB | 35 changes passed: back after 13.5 to 13.9 s in UAC 1.0 and 3.4 to 3.7 s in UAC 2.0. **After one earlier change to UAC 1.0, USB stayed away** until the mode was set over Bluetooth. Home Assistant said so and used Bluetooth meanwhile |
| PEQ over USB: select, on and off, filters, preamp, import, export, rename also with accents, refusals | Pass, 3.5 s on average for an edit. Only the test profile changed |
| PEQ values written during an upload of the profiles | 2 of 100 were lost in each of 4 rounds, and none in 4 rounds without an upload. [#285](https://github.com/RoniSeppala/ha-topping-control/pull/285) now waits for the end of an upload. In the evening every value of 6 edits and one new profile during uploads was stored |
| Volume, inputs and outputs over Bluetooth | Pass. Volume 1.6 s on average, -81.5 dB refused by the limit; inputs and outputs 4.5 s on average, 5.5 s at most. The volume step was refused once before it was written, because a status read over USB by the test program made the DAC report its PEQ (12 of 12 reads) |
| 12 V trigger, gain, volume memory and line out mode, over USB and over Bluetooth | Pass. 1.8 s on average over USB, 3.8 s over Bluetooth |
| Scenes C1 and C2 recalled and saved, and the input level, over USB | Pass |
| Media keys, also from the card on the phone, and standby and wake | Pass |
| DAC set up with only USB | Pass. Two changes, unavailable with the cable out, back 0.7 s after it was in |
| Choice of only Bluetooth, then automatic | Pass. 5.3 s and 2.8 s |
| PEQ over USB: select, on and off, edits, export, rename, a new profile, edits during an upload | Pass. 3.2 s on average, 5.0 s during uploads, 8.2 s at most, and every value was stored. The own profiles were unchanged after every step |
| 5 restarts of Home Assistant | The same entity IDs and settings. In 2 of 5 it started on Bluetooth and was on USB only after 70 to 79 s, because reports of the DAC were lost while Home Assistant started. [#286](https://github.com/RoniSeppala/ha-topping-control/pull/286) now asks again. With that change 5 of 5 starts used USB, although reports were lost in every one |

**Lost PEQ profiles, once:** after the USB mode change after which USB stayed away, the DAC went into standby by itself and was woken over Bluetooth. Then it had its five factory presets instead of its nine profiles, and the double-press function of the knob had changed. All other readable settings were the same. The profiles were put back from a backup, value by value. The loss did not happen again with standby and wake alone (with 5, 7 and 9 profiles), after PEQ edits, or after 24 more USB mode changes, so the cause is unknown. In a later test, invalid values that a test script wrote by mistake also led to the factory presets after a standby. The integration refuses such values, and none were written before the first loss.

**Volume memory:** after the scenes, a change from **Follow output** to **Disabled** took the volume from -90 to -99 dB while muted. Home Assistant showed it. Earlier in the session the same change had left the volume as it was.

**The TOPPING app:** after a program has read the PEQ profiles over USB, the app locks its PEQ page and asks to close the TOPPING software on the computer. With the app left open, the page was still locked 8.5 minutes after the last read. When the app was closed and opened again, the page was locked about 2 minutes after a read, and usable after about 4 and 9 minutes. A status read did not lock it.

**Limits:** Muted, or -82 dB or lower. One DAC, one computer, and a test Home Assistant in a container. Not tested: everyday use, **Only USB** as a choice, more than a few hours on one connection, and Home Assistant OS.

At the end all readable settings were the same as at the start, the volume at -90 dB, and the seven profiles of the maintainer were equal to a backup from before the evening. The three test profiles were deleted with the TOPPING app.

### Volume while a control is dragged (#290)

On 29 December 2026 the maintainer supervised measurements for [#290](https://github.com/RoniSeppala/ha-topping-control/issues/290), before the feature was written. A script on the computer at the USB port changed the volume of the DX5 II directly, without Home Assistant: HPA BAL, low gain, not muted, playback paused, 0.5 dB steps, and never above -90 dB. The firmware was V2.63 the day before and was not read again.

| Test | Result |
| --- | --- |
| 100 changes between -95 and -90 dB, in groups of 10 | Every one was reported, in the right order, after 61 to 77 ms. The last value always matched the full status, and no other setting changed |
| 3, 5 and 8 changes a second | No difference |
| Each change after the report of the one before | About 15 changes a second |
| Each change after a full status | About 3.2 changes a second |
| 19 changes at 5 a second while the knob was turned down | 18 were reported exactly. The end was 0.5 dB below the last value, as the knob had been turned |
| The same with 38 changes, and every report kept | 33 were reported exactly, within 118 ms. The other 5 came once, combined with one step of the knob. The last report always matched the status |

At the end of the measurements the volume was at -95.5 dB, and no other setting had changed.

**With the finished feature**, the maintainer supervised a second session on the same day. A temporary Home Assistant 2026.12.4 in a container controlled the DX5 II over USB only, with every volume limit at -85 dB: HPA BAL, low gain, not muted, playback paused, 0.5 dB steps. A separate program only recorded what the DAC reported. The drags came from Chrome on a computer (mouse events of a script) and from the maintainer's finger in Chrome on a Galaxy Z Fold.

| Test | Result |
| --- | --- |
| Slider and dial, slowly up and down, with the script and the finger | The DAC followed in steps of 0.5 to 1 dB. The maintainer saw it follow smoothly |
| 316 changes in the whole session | A reply after 60 to 78 ms for 95 % of them (median 68 ms). One step got no report while the knob was turned, and the full status decided after 0.5 s |
| Fast swipe up from -97 dB and let go | At most 1 dB for each step while the finger was down, then one step to the level of the finger, at most -85 dB |
| Knob turned while the finger was on the slider | The next step was refused and the card let go. Nothing more was written, also not on the release, and the level of the knob stayed |
| A drag while the periodic status was due | **Failed at first:** with the PEQ, the reading took 1.7 s, a step waited for 1 s, and the card let go. After the fix, a drag of 12 s passed this time without a gap, and one status followed 0.5 s after the last step |
| USB cable pulled during a drag | The last write was 0.4 s before the loss was noticed, and none followed. The display still showed the last reported level, -87.5 dB, after the cable was plugged in again |

The highest level reported was -85.0 dB. No mute, input, output or gain change was reported. At the end the maintainer set the start level of -97 dB with the knob.

**Limits:** one DAC, one computer, one phone, and only quiet levels. Not measured: audible clicks, levels above -85 dB, a finger in Firefox or Safari, and the return to USB after the cable was plugged in, because the access of the test installation to the DAC ended with the unplugging.

### PEQ preview and the rate of volume changes (#269, #303, #304)

On 29 December 2026 the DX5 II (firmware V2.63) was measured with a test program, over its USB port, a local Bluetooth adapter and an ESP32 as ESPHome proxy. **Home Assistant did not run**, so nothing here says how the integration behaves. USB input, HPA BAL, low gain, headphones and outputs disconnected, levels of -99 to -90 dB, and muted at -90 dB for the previews.

**Supervision:** the maintainer supervised the first part, with the volume, the knob, the changes at the DAC and the recording of the web tool. They authorised the rest, most of the previews, without being present. That was an exception: tests with the device are normally supervised. The rule in the [guide](hardware-testing.md#prepare-the-isolated-test-device) is about new revisions of the integration, and none was tested here. The device was isolated as the guide describes. The program allowed only the intended commands and stopped at anything unexpected.

| Test | Result |
| --- | --- |
| Volume changes over the adapter and the proxy, 100 on each | All answered in order, and the last level was right. [Times](bluetooth.md#rate-of-volume-changes): 134 ms (median) through the adapter and 626 ms through the proxy, when each change waited for the reply |
| Knob turned for 40 s while the program changed the volume over Bluetooth | 44 of 44 changes answered through the adapter, 30 of 30 through the proxy. In an earlier run through the adapter, before the shorter connection interval, 26 of 26, but [about ten times slower](bluetooth.md#rate-of-volume-changes) (recorded) |
| The same over USB | Of 46 changes, 8 were not reported with their own value within 1 s, because the knob had already moved on. The full status was complete each time |
| Input and output changed at the DAC | Reported over USB and Bluetooth, with [other settings](usb-protocol.md#what-the-device-reports-after-a-change). One output that was selected for only 0.7 s was not reported over Bluetooth. The statuses were equal afterwards |
| USB interface opened 20 times | 20 complete statuses, after 232 ms (median) and 354 ms at most |
| Preview of TOPPING's web tool 1.19.0 | Recorded. It ran for 7.2 s and stored nothing |
| Previews of the program on a test profile | [What starts and ends them](usb-protocol.md#peq-preview). The stored profiles stayed the same, except in the first run |

**A mistake in the first run:** the preview had ended by itself after 2.04 s, because its second start frames were missing. The program went on and sent the values, and **they went into the stored test profile**. No other profile changed, and the test profile was put back. After that, the program checked before every value that the preview was still running.

At the end the seven profiles of the maintainer and all settings except volume and mute were the same as at the start. The device was left muted at -90 dB instead of unmuted at -95 dB, and the test profile was still there. The display was not compared.

**Limits:** one device, one firmware, one computer and one proxy, and only quiet levels. Not tested: Home Assistant, what a preview sounds like, and a preview during a pulled cable, a power cut, a change of the USB mode, input or output, a scene, or a turn of the knob.

### PEQ preview of the integration (#269)

On 29 December 2026 the preview was tested with the same DX5 II (firmware V2.63) over USB, muted or at -90 dB, with Home Assistant 2026.12.4 and a test profile. No other profile changed.

| Test | Result |
| --- | --- |
| Start with 104 values, without the eleventh filter (revision `fe40f83`) | **Failed, 4 of 4.** The integration reported that the preview was playing, but the device had not accepted the second start. It ended each preview about 2.04 s after the first start |
| The same with the eleventh filter, off, so 114 values (a trial change of that revision) | Pass, twice, once muted and once unmuted: start, 5 changes, cancel, start, 5 changes, save. Only the test profile changed |
| Changes in the card on a phone (the trial change, as in all rows below) | Pass. After **Cancel** the card showed the stored value again, and no stored value differed. After **Save** exactly the one changed value was stored |
| USB cable pulled during a change | The card was told that the connection was lost and that the profile may have been changed. Bluetooth took over after 4.8 s and refused a PEQ change. With the cable in again, the preview was ended, and no stored profile differed |
| Knob turned during a preview, between -91.5 and -90 dB | The preview went on, and changes still worked |
| Another slot, PEQ off, card closed, browser closed | Each ended the preview. Volume and mute did not |
| A second card, and a stored change, during a preview | Refused |
| Standby soon after a change | Ended after 3.6 s, and no stored profile differed. The level was the same after waking |
| A gain of +3 dB with a **Maximum PEQ boost** of 0 dB | Refused. Nothing was sent, and the preview went on |
| No sign of the card | Ended 30 s after the last one. With a sign every 10 s it still played after 40 s |
| Home Assistant killed during a preview | The device went on playing it. It was ended after the restart, 16 s after the kill, and no stored profile differed |
| Times | A start took 3.6 s muted and 4.8 s unmuted. The second start came 0.84 s after the first, and the unmute 0.57 s after that. A change took 0.13 s on average and 0.15 s at most |

After that, the integration was changed to wait until the device has accepted the second start. **That final code** (revision `2f694e8`) passed the test of the second row again with the device and Home Assistant 2027.1.0.dev202612290223, muted and unmuted, with the same times. Standby soon after a change passed again, too. The other rows were not repeated with it. Not tested: what a preview sounds like, a power cut, a change of the USB mode, input or output, scenes, new and renamed profiles, and a preview of a second program.

### Acceptance session (v1.3.0)

On 29 December 2026 the maintainer supervised a test of the code for v1.3.0 before the last pull request was merged. The test Home Assistant ran in a container on Linux, in persistent mode, with a local adapter and USB. The DX5 II had firmware V2.63: USB input, HPA BAL, low gain, headphones and outputs disconnected, and muted or at most at -85 dB. The cards were used in Chrome on a Galaxy Z Fold.

**Code:** the first two tables ran on merges of `main` with the open pull requests [#309](https://github.com/RoniSeppala/ha-topping-control/pull/309) and [#312](https://github.com/RoniSeppala/ha-topping-control/pull/312), and with Home Assistant 2026.12.4. The nightly was tested with revision `2f694e8`, whose integration code is the same as on `main` at `11874ea`. After that, [#318](https://github.com/RoniSeppala/ha-topping-control/pull/318) added one error message, which was not tested with the device. The [PEQ preview](#peq-preview-of-the-integration-269) was tested in the same session and has its own section.

| Area | Result |
| --- | --- |
| DAC set up over Bluetooth in v1.2.0, then USB added | Pass, 12.1 s and 1.7 s. The same entry and IDs, and no serial number in the diagnostics |
| Update from v1.2.0 | Pass. 145 entities and 14 options, all IDs and settings kept. The files were copied by hand |
| Finger on the slider and the dial over Bluetooth | Pass. 155 and 136 levels between -98.5 and -86 dB, each step answered after about 0.125 s. 6 steps were refused because the status was read after a pause. The maintainer found it smooth |
| Finger held still for 1 s and 3 s (simulated touch) over Bluetooth | Pass. The volume went on following, and nothing was refused |
| Knob turned during a drag over Bluetooth, 4 times | Pass. The card let go, the level of the knob stayed, and so did the connection |
| Drag by a script from -99 to -85 and to -90 dB | Pass. USB: 22 steps, median 101 ms, longest 408 ms. Bluetooth: 21 steps, median 135 ms, longest 410 ms |
| USB cable pulled during a drag, twice | Pass. The drag stopped, and nothing was sent by itself. On Bluetooth after 4.1 and 4.6 s, where a new drag worked at once. Back on USB 64 s after the cable was in again. Only the volume differed at the end |

**Knob turned without a pause while Home Assistant set volumes** ([#303](https://github.com/RoniSeppala/ha-topping-control/issues/303)):

| Connection | Done | Refused with “The device has changed since the request” | Refused with “Volume request invalidated” | Connection lost |
| --- | ---: | ---: | ---: | ---: |
| USB | 21 | 44 | 1 | 0 |
| Bluetooth, local adapter | 8 | 36 | 0 | 0 |

So the connection stays, but most changes are refused while the knob keeps turning. [#316](https://github.com/RoniSeppala/ha-topping-control/issues/316) is about that.

**Home Assistant 2027.1.0.dev202612290223**, a nightly development version and not the beta, started with the data of 2026.12.4:

| Area | Result |
| --- | --- |
| Local adapter | Pass. Connected, without a warning or error of the integration in the log |
| Settings over Bluetooth, muted at -90 dB | Pass. 123 changes, none refused, 3.04 s on average and 5.68 s at most. Each changed only its own setting. Input, output, gain, line out mode, active profile and volume were left out on purpose |
| Change to USB with the option **Connection** | Pass, 2.9 s |
| Restart | Pass. On USB after 3.2 s, with the same entity IDs and settings |

At the end every setting was the same as at the start, and the display matched, although it shows no level while muted. The test profile was deleted in the TOPPING app. The seven profiles of the maintainer had not changed.

**Limits:** one DAC, one computer, one adapter, one phone, and only quiet levels. Not tested: everyday use, what is heard, a mute with the remote control during a drag or a preview, a power cut, and going back to v1.2.0. With the nightly, also not tested: the discovery of a DAC that was first seen under the name of its Bluetooth chip, a finger on a card, and the update of Home Assistant in an installation in normal use.
