# Bluetooth operation and control

Use this when: working on discovery, the config flow, polling, the connection lifecycle or how control requests are checked and sent. Entities, options, volume limits and troubleshooting are described for users in [usage.md](usage.md), which is also the reference for their behaviour. Protocol details are in [protocol.md](protocol.md), and test results in [verification.md](verification.md). Home Assistant 2026.12.2 is the targeted version.

## Device selection and validation

Use Home Assistant 2026.12.2 or newer with Bluetooth configured and at least one adapter capable of active BLE GATT connections. A compatible ESPHome Bluetooth proxy with active connections enabled provides this capability. A local adapter on Linux works as well, through [a separate client](#local-adapters-and-bluez). Passive-only scanners cannot retrieve status. Ensure the DX5 II is powered, Bluetooth is available and the device is within range.

Home Assistant automatically offers connectable advertisements with the names `DX5 II`, `DX5 2`, `TOPPING DX5 II` or `TOPPING DX5 2`. Open **Settings → Devices & services** and confirm the discovered device. Discovery itself does not connect or send a status request. For manual discovery, select **Add integration → TOPPING Control → Bluetooth** and choose the intended DX5 II from the displayed addresses. Manual selection recognises the same name forms case-insensitively after removing non-alphanumeric characters. Advertisements from multiple scanners for the same address are deduplicated. Compare the displayed address with the intended device before confirming.

**Passive scanning can delay the discovery.** Since version 2026.6, the default scanning mode of Home Assistant for adapters and ESPHome proxies is **Auto**, which mostly listens passively ([release notes](https://www.home-assistant.io/blog/2026/06/03/release-20266/)). In one test with a new ESPHome proxy and Home Assistant 2026.12.3, the DX5 II was not discovered in that mode, and was discovered after the mode of the proxy was set to **Active** (`recorded`, once). In the installed `habluetooth`, the automatic mode scans actively about 4 minutes after the start for 15 seconds, and then every 12 hours (read in the source). How to change the mode is described in [the documentation of ESPHome](https://www.home-assistant.io/integrations/esphome/#bluetooth-proxy-scanning-mode).

The advertised name is a discovery hint. Just after power-on the device was seen as `QCC5125` for about two seconds, the default name of its Bluetooth chip, and then as `DX5 II` (`recorded`, once, firmware V2.63). Home Assistant 2026.12 (habluetooth 7.2.1) can keep the longer of two names for an address, so the right name does not come back while it remembers the device. It forgets a device 195 seconds after the last advertisement, and a quick restart does not change that, because it restores what it remembered (read in the source). In the development version of 2027.1 (habluetooth 10.0.1), a new name replaces the old one unless it is only a shortened form of it, so the device is offered as soon as it advertises `DX5 II` (`verified (simulated)`). In both, a device that was already offered can still be confirmed, because the confirmation checks only that its address is connectable. `QCC5125` alone is not offered, because other products can use the same chip. Configuration requires a successful read-only transaction with the expected control service, characteristic properties, write capacity and the observed device-reported model `DX5 II`. The selected address becomes the configuration entry's unique ID, unless Bluetooth is added to an entry that was created over USB. The protocol provides no cryptographic device authentication. See [the protocol evidence and limitations](protocol.md).

## Competing Bluetooth connections

The upstream [DX5 II BLE client](https://github.com/facemanfacey/dx5ii-ble-control/blob/main/src/dx5_ble.py) reports that the DAC accepts one BLE central connection at a time. TOPPING's [official troubleshooting guide](https://toppingaudio.com/faq-item/dx5-ii) also identifies an existing Bluetooth connection as a possible cause of pairing failure. The exact concurrent BLE connection limit on the tested firmware has not been measured. Classic Audio and BLE are distinct Bluetooth transports, as described in the [Bluetooth SIG technology overview](https://www.bluetooth.com/learn-about-Bluetooth/tech-overview/). The [persistent connection investigation](persistent-ble.md#bluetooth-audio-coexistence) demonstrated coexistence of phone Bluetooth audio playback and Windows BLE status requests, including a fresh BLE connection during playback. Other backends and audible continuity require further physical verification.

Before a supervised test, close competing TOPPING control applications and disconnect any active DX5 II Bluetooth audio or control connections on PCs and phones. Preserve existing pairings. A stored pairing alone does not establish that a device is actively connected. Confirm the intended ESPHome proxy supports active GATT connections and has a free slot, as described in the [ESPHome Bluetooth proxy documentation](https://esphome.io/components/bluetooth_proxy/). A free proxy slot does not establish that the DAC can accept another connection.

Use the transaction diagnostics to identify the failing stage. Discovery and connection failures can be consistent with a competing connection. Receipt of an invalid sequence followed by `unsupported_sequence` establishes that the transaction reached the response parser. The receiver supports the recorded Windows numbered response and reports `incomplete_fragments` if a numbered assembly remains incomplete at the response deadline. See [recorded application-level fragmentation](protocol.md#recorded-application-level-fragmentation).

Establishing the concurrent BLE connection limit would require a separately authorised experiment with two independent centrals. Verify a successful single-central baseline, then test with a known competing BLE GATT connection and confirm recovery after releasing it. Keep the device isolated and settings constant, and use only the verified status request for application writes.

## Local adapters and BlueZ

The GATT client of BlueZ, which Home Assistant normally uses for a local adapter, does not work with this device. Two separate problems were found ([session](verification.md#native-adapter-session-v070), BlueZ 5.85, firmware V2.63).

1. **Setup fails.** After discovery BlueZ writes `05` to the Client Supported Features characteristic (`0x2b29`). The device answered neither this write nor anything else on that connection, so subscribing to notifications failed (`recorded`, in both attempts). The second attempt was made directly between two successful status reads with the BlueZ build described below. The device answered the next connection without being turned off, so the effect does not last. The upstream project [reports the same](https://github.com/facemanfacey/dx5ii-ble-control). With a BlueZ build that leaves out only this write, status and control worked. BlueZ 5.85 has no setting that turns off only this write, and it happens before the integration gets the connection. A [proposed change to BlueZ](https://github.com/bluez/bluez/pull/3075) skips it for listed devices, but only on Bluetooth Classic connections, which this device does not use for control.
2. **Persistent connections end after 50 seconds**, also without that write. About 0.2 seconds after connecting, the device usually asks for a connection interval of 90 to 110 ms. Home Assistant sets a maximum of 7.5 ms for local adapters while it connects, and Linux rejects every request above the maximum. All four connections with a rejected request that were kept open ended after 50.2 seconds with a connection timeout. The three connections of more than 50 seconds without a rejected request did not (`recorded`). The likely mechanism is the 40-second limit for an unfinished link-layer request, followed by the supervision timeout of 10 seconds (`inferred`). Fresh connections are too short to be affected.

[`local_adapter.py`](../custom_components/topping_control/local_adapter.py) therefore connects through the kernel client of `habluetooth`, the Bluetooth library of Home Assistant. BlueZ still scans, but its GATT client takes no part in the connection. The [session with it](verification.md#local-adapter-session-v080) had neither problem.

- **Path:** Home Assistant still chooses between adapters and proxies, counts connection slots and disconnects when an adapter is removed. Only the client for a local adapter is replaced. An ESPHome proxy avoids both problems, and its connections do not change.
- **Interval:** a maximum of 125 ms is loaded before the connection, instead of 7.5 ms, so the kernel accepts the request of the device.
- **Faster replies:** a persistent connection asks for a [shorter interval](#shorter-connection-interval) once it is open.
- **Requests of the device:** the device is a GATT client as well. It asks for the MTU and the services of Home Assistant while Home Assistant asks for its own. The kernel client does not expect that, so the integration answers: MTU 263, which a whole [PEQ profile](control-protocol.md#peq-profiles-add-and-rename-pr-251) needs, and "request not supported" for everything else.
- **Discovery:** only the control service is read. Reading all services took about 6 seconds, because each request takes about 250 to 550 ms. Connecting can also wait up to about 10 seconds for a running scan to end.
- **Pairing:** never requested.
- **Fallback:** Home Assistant does not use this client itself yet, and its interface is not declared stable. If it is missing or Home Assistant lacks the permissions `NET_ADMIN` and `NET_RAW`, the connection goes through BlueZ as before, and the log says why. The same happens if a part of it that the integration needs to connect was renamed, removed or changed: the attempt ends before anything is written to the device, and the next one goes through BlueZ. Missing permissions also appear under **Repairs** in Home Assistant. The integration tests use the real library with a simulated kernel, so run them for every Home Assistant update.

### Shorter connection interval

On a persistent connection through a local adapter, the integration asks the kernel once for an interval of 30 to 50 ms with a latency of 0, 5 seconds after the connection is ready ([#272](https://github.com/RoniSeppala/ha-topping-control/issues/272)). A latency of 4 lets the device skip four of five chances to listen, so it may hear a command only after about half a second.

| `recorded`, 27 December 2026 | As the device asks | Shorter |
| --- | --- | --- |
| Interval and latency | 105 ms, 4 | 45 ms, 0 |
| Reply to a command | 0.21 to 0.74 s, mostly 0.63 s | 0.09 to 0.31 s |
| Full status | about 1.35 s | about 1.35 s |

**Conditions:** one DX5 II with firmware V2.63, one adapter and Linux 7.3, with a script that used the same kernel client, not with Home Assistant. The connection was watched for 68 seconds after the change and did not drop. The supervision timeout was 4 seconds there. The integration keeps the 10 seconds from before the connection, so that a short disturbance ends no connection.

**In Home Assistant** the change was then tested under supervision, also on 27 December 2026, with the same device model and firmware, a test installation of Home Assistant 2026.12.2 in a container on Fedora 45, Linux 7.3, one Intel adapter and persistent mode. The adapter was recorded (`verified (hardware)`):

- All six connections changed to 45 ms with a latency of 0, about 8 to 11 seconds after connecting. They were opened after a change of the options, a restart or a kill of Home Assistant. Before, they had 105 ms with a latency of 4, or still the 120 ms from the start if the device had not asked.
- The longest connection lasted 10 minutes and 28 seconds, with 20 seconds of standby, waking, a scene, other commands and a status every minute. It stayed at 45 ms until the test ended it. Neither the device nor a timeout ended any connection.
- A media key ([#270](https://github.com/RoniSeppala/ha-topping-control/issues/270)), which is an assignment and a press, took 0.16 to 0.23 s. Before the change of the interval it took 0.87 and 1.15 s. Each further key took about 0.1 s.

- **The device can still ask for its own interval.** This matters because a refused request ends the connection. Linux compares the request with the maximum that it stored for the connection when it was made, here 125 ms (`hci_le_remote_conn_param_req_evt` in [`hci_event.c`](https://github.com/torvalds/linux/blob/v7.3/net/bluetooth/hci_event.c), set in `hci_le_create_conn_sync`, and in `hci_conn.c` in old versions). Loading other values later does not change it (`load_conn_param` in [`mgmt.c`](https://github.com/torvalds/linux/blob/v7.3/net/bluetooth/mgmt.c)). Requests over L2CAP are not compared with it at all (`l2cap_conn_param_update_req`). Linux before 6.8 did not compare it, but later releases of the 5.10, 5.15, 6.1 and 6.6 series do. This was read in the source of these series and of 6.12, 6.18, 7.0 and 7.3. That it holds with the device is `inferred`, because the device never asked after the integration in the test.
- **Once per connection.** If the device asks again, its interval applies until the next connection, and replies are as slow as before. The integration does not notice this and does not ask again, so the two cannot compete. In the test the device asked at most once per connection, always before the integration, and not after standby and waking. Whether it ever asks again is `unknown`.
- **Fixed wait.** The device usually asks 0.2 to 1.7 seconds after connecting (`recorded`). The kernel reports this, but `habluetooth` drops the report, so the integration waits instead of watching for it.
- **Older kernels:** Linux changes an open connection since 6.11 (`conn_update_sync` in `mgmt.c`). Older versions, including the 5.10 to 6.6 series, only store the values, and the next connection loads its own first. Everything then works as before.
- **Failure:** without the permissions, the function or the kernel socket, the connection stays as it is, and the integration writes one line to the debug log. If the kernel refuses the values later, only `habluetooth` logs it.
- **Several Bluetooth devices:** if another device connects through the same adapter for the first time in the seconds before the request, Linux can drop the stored values of the DAC (`hci_conn_params_clear_disabled`). The request then only stores them again, and the replies stay slow until the next connection (`inferred`). This does not affect the stability.
- **Fresh connections** do not ask, because they end after a few seconds.
- **ESPHome proxies do not change, because the device refuses.** `habluetooth` 7.2.1 and `bleak-esphome` 4.0.0 have `set_connection_params` for an open connection. We measured it with 16 changes in each case, through an ESP32 with ESPHome 2026.12.2 (`recorded`, 27 December 2026, firmware V2.63, [#274](https://github.com/RoniSeppala/ha-topping-control/issues/274)):
    - The median time of a change was 4.42 s without a request, and 4.58 s with a request for a shorter interval.
    - The proxy already asks for 8.75 to 11.25 ms itself after every connection. The device refuses that, and the log of the proxy shows `status=14`. Then the device sets 105 ms with a latency of 4.
    - It refused later requests as well: the same range again, and six others between 20 and 125 ms, all with a latency of 0. A status always took about 2.1 s.
    - The values at the moment of connecting were not tested, because an ESPHome proxy has no option for them.
- **Cost:** the adapter uses more radio time for the connection, which other Bluetooth devices share. This was not measured.

Not tested: hours on one connection, long standby, other adapters and kernels, several Bluetooth devices on one adapter, and everyday use.

`habluetooth` also loads values directly after connecting, for which the integration uses the wide range of 30 to 125 ms with a latency of 0. This does not make replies faster: in the test, the connection had 105 ms with a latency of 4 after the device had asked, until the shorter interval (`recorded`).

### Rate of volume changes

How fast the device answers volume changes was measured on 29 December 2026 for [#304](https://github.com/RoniSeppala/ha-topping-control/issues/304) (`verified (hardware)`). A script sent half-decibel steps between -99 and -95.5 dB and noted the time until each reply:

| Connection | Next change | Changes | Median | 95 % | Changes per second |
| --- | --- | ---: | ---: | ---: | ---: |
| Local adapter | After the reply | 40 | 134 ms | 181 ms | 7.3 |
| | Every 0.2 s | 20 | 117 ms | 216 ms | |
| | Every 0.1 s | 20 | 183 ms | 316 ms | 9.8 |
| | After the reply, with the input level | 20 | 134 ms | 181 ms | |
| ESPHome proxy | After the reply | 40 | 626 ms | 1189 ms | 1.6 |
| | Every 0.2 s | 20 | 434 ms | 871 ms | |
| | Every 0.1 s | 20 | 249 ms | 385 ms | 9.7 |
| | After the reply, with the input level | 20 | 361 ms | 629 ms | 2.8 |

- No change was lost, the replies came in order, and the last level was right.
- **While the knob was turned,** every change was answered too. In the first of these runs it moved only briefly:

| Connection | Interval and latency | Changes | Median | Longest |
| --- | --- | ---: | ---: | ---: |
| Local adapter, as the device asks (`recorded`) | 105 ms, 4 | 26 | 1.49 s | 1.70 s |
| Local adapter, shorter | 45 ms, 0 | 44 | 141 ms | 455 ms |
| ESPHome proxy | Not recorded | 30 | 395 ms | 990 ms |

- **So the rate through an adapter depends on the shorter interval.** Some changes of the knob test directly followed a status request, so its times are not those of a change alone.
- **Conditions:** one DX5 II with firmware V2.63, one adapter and one ESP32 as proxy, and a test program in the container image of Home Assistant 2026.12.4. Home Assistant itself did not run. All rates through the adapter were measured with the [shorter interval](#shorter-connection-interval), 45 ms with a latency of 0. It was requested through the proxy too, but the device refused it there in earlier tests.
- **Not tested:** Home Assistant, other adapters and proxies, a weak signal, and more than about 25 s without a break.

### Volume while a control is dragged

Through a local adapter, the volume can follow a control that is dragged, with [the rules for USB](usb-connection.md#volume-while-a-control-is-dragged) ([#304](https://github.com/RoniSeppala/ha-topping-control/issues/304)). Each step is written only after the reply to the one before, so the [time of a reply](#rate-of-volume-changes) decides how well it follows: 134 ms (median) through an adapter with the shorter interval, and 626 ms through an ESPHome proxy.

**Without the shorter interval,** at 105 ms, a local adapter took 1.49 s for the same volume changes (`recorded`, median of 26, some of them directly after a status request).

- **ESPHome proxies are left out.** A step is at most 1 dB louder, so the volume would rise by only 1 to 2 dB a second and jump the rest on release. The device [refuses a shorter interval](#shorter-connection-interval) there.
- **Which connection:** the kind of the client in use decides, not the name of the adapter. `follows_drag` becomes true 5 s after the kernel was asked for the shorter interval, which is about 10 s after connecting. A connection through BlueZ, a proxy or fresh mode never asks. If the connection changes, `follows_drag` is false at once, and a step is refused.
- **An adapter that is slow nevertheless:** nothing reports whether the shorter interval is in use. Linux before 6.11 accepts it without using it, and the device can ask for its own again. So after three volume changes in a row with a reply later than 0.35 s, `follows_drag` is false until three in a row are answered faster. This limit is a design value between the times with and without the shorter interval.
- **Only with a recent status.** A step can use the last full status for the polling interval and 12 s more. After that it would need a new one first, which takes longer than a step may wait. So `follows_drag` is false until the next status, and the volume changes once on release. This happens if polling is disabled in Home Assistant, in a drag that lasts longer than 12 s or more, because the periodic status waits for its end, and for about two seconds after a mute ended or the device reported something that needs a new status. An ordinary volume change also renews the status.
- **No old values wait.** One step at a time is sent, and one that waited for 1 s is refused.
- **The status** follows 1.5 s after the last step, not 0.5 s as over USB. It takes about 1.3 s here, and a step that comes at its beginning would wait too long and be refused. So a short pause with the finger on the slider does not end the drag. After a longer one it can, and the user has to drag again.
- **The reply names its request,** so a turn of the knob is never taken for one. The step is refused if the knob was turned before the reply, and the level of the knob stays.
- **Without a reply** within 10 s, the result is uncertain. The connection ends and nothing is repeated, as with every volume change over Bluetooth.

With Home Assistant and the cards, this was tested only in simulation so far.

## Connection lifecycle and polling

The integration uses Home Assistant to resolve the device address and select the available connection path. Each connection is established through `bleak-retry-connector`, validates the GATT layout and capacity, subscribes to notifications and transmits the verified status request using write without response, beginning with the 74-byte session-one frame. It assembles and validates the reply before publishing state. Connection ownership includes notification callbacks, pending backend operations and disconnection. Only one connection owner per address can run at a time.

| Operation | Deadline or interval |
| --- | ---: |
| Connection establishment, including retries | 25 seconds |
| Write capacity negotiation | 2 seconds |
| Notification subscription | 5 seconds |
| Status or PEQ request transmission | 5 seconds |
| Status or PEQ response | 10 seconds |
| Notification cleanup | 5 seconds |
| Disconnection | 10 seconds |
| Normal polling | 15, 30 or 60 seconds (default 60) |
| Fresh-mode consecutive failure backoff | 60, 120, 240, then 300 seconds maximum |
| Persistent-mode reconnect backoff | 5, 15, 30, 60, 120, then 300 seconds maximum |

In the TOPPING Control configuration entry options under **Settings > Devices & services**, select **Connection mode**, **Polling interval** or clear **Monitoring enabled**. New entries store the persistent mode. Entries that never stored a mode are from before v0.7.0 and use fresh connections. The other defaults are 60-second polling and enabled monitoring. Settings persist across restarts.

| Mode | Monitoring behaviour | Device-page button |
| --- | --- | --- |
| Fresh connection | Establish, subscribe, retrieve, unsubscribe and disconnect for every poll. Schedule the next poll approximately one selected interval after cleanup, with Home Assistant's normal scheduling stagger. | Retrieve status |
| Persistent connection (default for new entries since v0.7.0) | Establish and subscribe once, obtain a validated full status, then publish verified unsolicited events and periodically reconcile full status on the same connection. | Reconnect |

Persistent mode occupies an active Bluetooth connection slot throughout monitoring. Other BLE devices or TOPPING control applications may contend for connection slots or access to the DAC. The 42-minute direct Windows session and the recorded notifications support this design (see the [persistent BLE investigation](persistent-ble.md)). Persistent monitoring and recovery after a proxy power cycle worked in the [v0.3.0 acceptance sessions](verification.md#v030-control-acceptance-pr-53). Sessions of 45 minutes passed [through a Windows bridge](verification.md#windows-bridge-session-pr-75) and [through an ESPHome proxy](verification.md#esphome-proxy-session-v040); longer sessions are unverified.

### Persistent updates and recovery

Validated power, volume, mute, known input and known gain events update monitoring entities immediately. Duplicate values do not produce another publication.

Power changes also schedule full status reconciliation, since associated settings can change without separate notifications. The [standby and wake investigation](persistent-ble.md#standby-and-wake-investigation-pr-15) confirmed power events and successful status retrieval on retained connections throughout standby. After a wake at the device, this status is read 1.5 seconds after the event, because the device ends mute without an event and can still report the old value before that.

An input change schedules a full status refresh if it can recall a volume: with input-based or unknown volume memory, after DAC mode, or at high gain unless volume memory is disabled. Output changes schedule a full status refresh because the output selection can also change volume without a separate notification. While output reconciliation is pending, the previous coherent output/volume pair is retained, including when a volume notification arrives.

PEQ-index events and unrecognised input or gain codes also cause reconciliation. Independent events arriving during a request are retained when a response could otherwise overwrite them, with a follow-up refresh for ambiguous ordering. The full response remains the source for unreported changes.

Refresh triggers are coalesced with a 500 ms debounce and a maximum two-second debounce window, with at least two seconds between a completed request and the next request.

Periodic status reconciliation uses the selected interval after completion and continues independently of ordinary unsolicited events.

Communication and partial assembly deadlines are bounded. The direct Windows experiment measured status response latency around 1-2 seconds. Home Assistant notification delivery and refresh latency depend on the adapter or proxy and require measurement.

A lost, timed-out or invalid session makes monitoring entities unavailable promptly. The last validated snapshot is retained internally. The integration retries with delays of 5, 15, 30, 60, 120 and 300 seconds, capped at 300 seconds until a connection succeeds. An unexpected internal error is handled in the same way, except during the first connection, where it fails the setup and Home Assistant tries again. A control command is never sent again.

A full valid status restores availability; 60 seconds of stable operation resets the backoff. Each new session resolves the current connection path and validates the device again.

If notification delivery or the link silently fails, periodic status retrieval detects failed communication. Home Assistant's system polling preference suppresses periodic retrieval in both modes. Persistent notifications, event-triggered reconciliation, manual requests and reconnects continue, but silent failure detection may be delayed while periodic requests are disabled.

### Manual refresh and connection release

**Retrieve status** starts one immediate read-only fresh transaction when idle. **Reconnect** releases the persistent session and establishes a new one, including full initial status validation. Both buttons retain their identifiers.

Only the button for the selected mode is available, even if the corresponding monitoring entities are unavailable. Repeated presses and native update requests are coalesced or discarded while communication is in progress.

A reconnect press during the automatic retry delay can expedite one attempt per recovery episode without resetting the automatic backoff. Home Assistant's native `homeassistant.update_entity` and `homeassistant.reload_config_entry` actions remain available.

Enabled entry setup requires a successful status retrieval and uses Home Assistant's configuration entry retry handling on temporary errors. Option changes reload the entry.

Pause, unload, reload, shutdown, connection-mode changes and manual reconnect all stop new requests and fence old callbacks before waiting for pending operations, unsubscribing and disconnecting. Pausing retains the device, every entity as unavailable. Resuming establishes communication in the selected mode.

If an operation exceeds its deadline, the integration cancels it and waits within the cleanup budget for the backend to settle. If the operation or disconnection remains unresolved, cleanup-only retries continue with bounded backoff, even while monitoring is paused or the entry has been unloaded. The previous owner must resolve before another connection can start. At Home Assistant shutdown the integration makes a bounded final cleanup attempt.

The integration communicates only with the selected address. It uses a status query and a PEQ query, both with an empty data object, and a distinct positive session identifier for each request on a retained connection. There is no automatic pairing, request splitting or fallback to a different write method. Neither button changes device settings.

## Status values

- Power and mute interpret 0 as off and 1 as on. Other codes are shown as unknown. Input and output labels use the [verified code mappings](protocol.md#status-interpretation). Unknown codes remain visible in the corresponding diagnostic sensor or its `code` attribute.
- Volume step, volume memory and output mode use the read semantics recorded in [additional supervised status observations](control-protocol.md#additional-supervised-status-observations) on firmware V2.63. Sampling rate uses the [measured codes](protocol.md#sampling-codes).
- The labels of 28 diagnostic sensors come from the [documented codes](control-protocol.md#setters-for-the-remaining-settings-pr-77). Other raw values have no assigned unit or conversion, and the firmware fields are not converted to version strings.
- A field that is missing or carries a non-integer value is shown as unknown. The device name field is not exposed.

## PEQ query

The full status does not hold the PEQ, so the integration reads it with a second query after connecting and with every regular status read, only while the device is awake and has the [verified firmware](usage.md#control-state). The query changes nothing on the device. The reply does not say whether PEQ is on. The only known way to read that is to send a setting again, and the integration never sends settings by itself.

- Three kinds of changes need the PEQ: a PEQ range, because the slot in use must stay enabled, a change of a filter or the preamp, and the selection of EQ8 to EQ10, because an added profile can have been deleted. Every other change waits at most two seconds for a query that is not answered. If mute or standby overtakes the query that one of these three needs, that change is rejected.

## Control checks

The [usage reference](usage.md#device-control) lists the rules that users see. They reflect the supervised [direct BLE and official-app control evidence](control-protocol.md).

- Control requires DX5 II firmware with raw versions 611, 611 and 260, known input/output, gain, volume step, balance, memory, power trigger, trigger output and remote mute codes. All controls except power require awake status.
- PRE volume uses −99 to 0 dB at the active 0.5 or 1 dB step, with exact validation and no rounding toward a louder output. Volume adjustment under mute is rejected because the verified BLE behaviour cancels mute.
- Except for a mute change in persistent mode and changes that can recall a louder level, which are described below, each change reads the full status before and after, and fails if the setting is not confirmed or if volume, mute, gain, input, output or another safety setting changed. Unexpected volume, step or gain changes in the acknowledgement or full status invalidate the connection for read-only recovery. Apart from the temporary mute for changes that can recall a louder level, no change introduces an automatic mute, unmute, gain or volume adjustment.
- In persistent mode the display mode and VU reference level follow front-panel changes at once from recorded notifications; the other display, filter and polarity settings follow at the next status read at the latest.
- A volume step change takes about two seconds longer than other changes, because the device then sends an extra status that must arrive first. At a half-decibel level the device would report the next louder whole decibel after a change to 1 dB steps, so that change is rejected.
- A PEQ slot change also takes about two seconds longer, because the device then sends the filters of the new slot, which must arrive before the next command. Because the reported PEQ state is not reliable, a PEQ command is always sent, even when the value looks unchanged.
- After an aptX change the device accepts the command and then stops answering. The change is never sent again. If the status does not confirm it, control stays closed for up to 30 seconds after the change, and the switch then shows the reported state. In persistent mode, one more status is read at the end of that time. There, a failure of Bluetooth in the first 60 seconds after the change is expected, also if only Bluetooth is used: the integration tries again every 5 seconds and shows nothing under Repairs.
- Only PEQ slots that exist on the device can be selected, at most EQ1 to EQ10. A range is stored as a whole, so a request is rejected if the range changed on the device since the last status.
- With balance off centre, waking while muted and routing while muted are rejected because they have not been tested.
- Mute was observed to hold for every input and output with low gain, 0.5 dB steps, centred balance and PRE mode, with each volume memory setting. Waking the device from muted standby also unmutes it (see [control protocol](control-protocol.md#home-assistant-acceptance-observations-pr-53)); a wake while muted completes only when full status reports the device awake and unmuted.
- Fixed DAC line-level operation is supported for the measured USB/OPT and LO BAL/LO ALL configuration. It requires disabled memory, low gain and the 0.5 dB setting as measured, and explicit 0 dB limits for all affected physical line outputs.

## Command execution and recovery

An unsent control request expires 10 seconds after admission in persistent mode, and 30 seconds after it in fresh mode. In fresh mode this includes waiting for a poll in progress, opening the connection and reading the PEQ and the status, so a very slow connection can still expire a request before anything is written. The request then reports an error, the status just read is published and the setting is unchanged. In persistent mode, a clean session whose last complete status retrieval remains within its monotonic freshness bound (`interval + 12 s`) can send mute, unmute and volume without another full status read before them. Unmute and volume are still checked against the limit of the active output. Mute and unmute publish the result on a matching acknowledgement, followed by a debounced background status reconciliation. Volume is confirmed with a full status read, as every other change.

This relies on the [events](persistent-ble.md) with which the device reports a changed volume, mute or output. Such an event makes the baseline dirty at once, and an unsent request is then checked again or rejected. A change at the device in the moment before the command arrives cannot be excluded, with or without a read before it.

Dirty or expired baselines and an unmute following an unconfirmed mute require a full status read before sending.

A change that can recall a louder level reads the full status before the first command, after the temporary mute, and after the change. The sequence has 30 seconds, and the controls are busy until it ends.

Routing, power and all other settings, and volume on a dirty or expired baseline, obtain full current status for safety before sending, and reject a prepared safety snapshot older than two seconds at transmission.

Fresh mode opens one temporary connection and reads full status before and after each changed setter; mute publishes the acknowledged change immediately while that same connection confirms full status, and a pre-write rejection publishes the freshly read status without disconnecting monitoring. Power may need repeated read-only queries for up to 15 seconds after acknowledgement to confirm a deferred transition.

Saving a scene is the exception: it changes no setting, so the status is read only before it, and the reply of the device is the only confirmation. A change made at the device during a save is shown at the next event or poll.

Rapid absolute volume requests coalesce for 150 ms, retaining at most one submitted request and the newest unsent request. Any change that waited for another one can reuse the full status that confirmed it for up to 500 ms on the same clean persistent session.

A newer invalid request reaching the integration invalidates earlier unsent volume requests. In fresh mode, the connection already being opened for a volume request carries the newest requested value. A volume request replaced by a newer volume request before its setter was written finishes without an error, and the newest request reports the outcome. Invalidation for any other reason is reported as an error.

Mute, standby, external changes, invalidated sessions, option changes and lifecycle interruption discard pending volume. The deadline and authorisation are checked immediately before handing a setter to the Bluetooth backend.

While a control is running, up to eight other requests wait, and are sent in the order in which they were made:

- **The same setting twice in a row:** only the newest value is kept. The replaced request ends without an error. If the running request already sets that value, nothing more is sent, and both report the same result. With another setting in between, both values are sent, because their order can matter: a lower volume before a change of output must not move behind it.
- **Mute:** goes before every other waiting request and is never refused because of the limit of eight. It cancels unsent volume changes, unmutes and wakes, because each of them would end the mute, and everything that was requested after such a change. Volume is refused while mute is requested. A temporary mute from a [change that can recall a louder level](usage.md#changes-that-can-recall-a-louder-level) then stays on.
- **Standby:** cancels every other unsent volume change and every waiting request except mute.
- **A failed, expired or cancelled request** cancels everything that was requested after it, except mute, because later requests may rely on it.
- **Scenes and remote buttons** never wait, and nothing except mute waits for them, because their result is not known in advance. The same applies to saving a scene, so that it never stores what another change is still doing, such as a temporary mute. The request is rejected with an error.
- **Media keys** wait for the running change, and then go before the waiting ones. The other changes wait until the function of the remote button is restored, and only mute goes in between. At most ten media keys wait at the same time. One that was not sent within 20 seconds is dropped.

A request waits for at most 30 seconds, and a mute for at most 40. In fresh mode both have 20 seconds more. It is checked against the status at the time when it is sent, including the volume limit of the output that is then active. A request that can make the sound louder is rejected if anything relevant changed on the device since the request was made. Nothing is sent if the connection was lost, the options changed or the integration was unloaded while it waited.

If a control request fails or is cancelled in fresh mode and leaves the entities unavailable, the integration reads the status once, 5 seconds later, instead of waiting for the next poll. This recovery read sends no setter and never repeats the failed request.

**If the volume is changed at the device during a volume change,** the full status decides. If only the volume differs, the change is refused and the session stays, as [over USB](usb-connection.md#a-turn-of-the-knob-during-a-volume-change).

**A report just before the write** can take away the basis of a change. If it is about the volume or the PEQ, repeats what the status shows, or is unknown to the integration, the change is refused, the status is read and the session stays, because nothing was written. A report that PEQ is on or off, with the value that is already known, is ignored, also after the write. In fresh mode, the integration does not know this value over Bluetooth, so such a report still refuses the change before the write, and makes it uncertain after it. The device sends it when a program [reads the status over USB](usb-protocol.md#together-with-bluetooth-and-audio). A conflicting report of another setting still ends the session.

Other uncertain submitted writes invalidate the session. A backend may complete a previously submitted write after cancellation; the existing cleanup fence prevents replacement communication until that operation settles.

A deferred power or aptX command remains fenced across entry reload within the Home Assistant process until fresh full status confirms the requested setting and unchanged safety settings, or until a full status read is taken more than 30 seconds after the command was submitted. The 30-second window is a design bound (twice the 15-second transition wait), not a measured device limit; a wake completing later than this is unverified.

After the window, every further command validates against that fresh status and the configured limits. Until then, keep equipment isolated and reconcile the physical settings before attempting further control. Restarting Home Assistant alone cannot establish that an operation submitted to the device completed. Commands are never automatically retransmitted.

Follow the [supervised acceptance procedures](hardware-testing.md) when testing a change with physical hardware.

## Transaction messages

Enable the [debug log](usage.md#diagnostic-logging) before confirming the device or activating an existing entry. For a test involving a restart, use the YAML configuration to retain the level across startup, and restore the previous level after the test. See the [logger documentation](https://www.home-assistant.io/integrations/logger/).

Transaction numbers identify a connection and its cleanup retries within one running process.

Debug messages identify resolution, connection, GATT checks, initial and final reported write capacity, subscription, request transmission, response parsing, cleanup and elapsed times. A completed write is a backend operation outcome; a validated status is the protocol outcome.

A failed connection reports its stage and reason with the number of notifications and bytes received and the first frame header, as sequence and declared body length. These are untrusted metadata.

For example, the following synthetic excerpts describe an unexpected numbered sequence followed by a failed disconnect:

```text
Transaction 12: failed stage=response reason=unsupported_sequence notifications=1 bytes=70 first_header=0x0001/64
Transaction 12: disconnect outcome=backend_failure ...
Transaction 12: cleanup success=False resolved=False ...
Transaction 12: connection cleanup remains unresolved
```

The configuration flow reports cleanup failure when retrieval and cleanup both fail. The debug output preserves both causes.

A failed unsubscribe followed by successful disconnection is reported as unsuccessful cleanup with resolved resources. A retained unresolved transaction blocks new connections and subsequent attempts retry cleanup first.

Successful normal transactions and persistent status validation produce debug messages. Persistent failures record the sanitised reason and retry delay. In both connection modes, one message without debug logging says that the device became unavailable, and one that it is back. Failed attempts in between are not repeated there. An unexpected internal error in persistent mode is logged as an error with its traceback. Unresolved cleanup generates a warning once per retained transaction.

Integration messages exclude device addresses, names, private backend exception text and raw payloads. The traceback of an unexpected internal error is not sanitised, so check it before sharing. Keep logging scoped to the integration. Broader Home Assistant, Bluetooth and dependency logs may contain private identifiers or payloads. Review and sanitise all excerpts before sharing, and keep original material in ignored local directories. See [the contribution and hardware safety guidance](../CONTRIBUTING.md) before physical verification.

The [diagnostics download](usage.md#diagnostics-download) reads only in-memory entry, coordinator and last validated status state. It opens no Bluetooth connection, sends no status request or control command, and does not wait on in-flight transactions. It redacts the Bluetooth address, `device_name`, configuration entry title and unique ID, and excludes raw BLE payloads, backend exception text and adapter or proxy identifiers. Firmware version fields and status setting codes are included as raw protocol values, or `status` is `null` when no validated status has been received yet.

### Failure reasons

| Symptom | Check |
| --- | --- |
| No connectable DX5 II devices | Device power, BLE range, the Bluetooth discovery cache and release of any competing Bluetooth connections. A passive advertisement alone is insufficient. |
| Incompatible device | The model, GATT service and characteristics, and effective write capacity. The request requires a single 74-byte write without response. |
| Bluetooth communication failed | The failing stage in the debug log, device reachability, available proxy slots and competing BLE clients. |
| Response timeout | Whether notifications arrived, whether the header or body remained incomplete, or whether only unrelated responses arrived. |
| Unsupported protocol sequence | BLE communication reached the response parser. The assembler rejects unexpected sequence transitions, including orphan terminal markers and overlapping assemblies. Stop a supervised test and retain the sequence and length metadata. |
| Invalid response | The reported validation reason, such as checksum, compression, envelope, fields or receive limits. |
| Bluetooth cleanup failed | Notification cleanup, pending operation settlement and disconnect outcomes. Stop supervised testing pending investigation. |
| Cleanup remains unresolved | Adapter or proxy connectivity. The integration retries cleanup with bounded backoff, including while paused or unloaded, and blocks further connections until resolved. |
