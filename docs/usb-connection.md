# Connection over USB

Use this when: working on USB support ([#234](https://github.com/RoniSeppala/ha-topping-control/issues/234), [#276](https://github.com/RoniSeppala/ha-topping-control/issues/276), [#277](https://github.com/RoniSeppala/ha-topping-control/issues/277), [#268](https://github.com/RoniSeppala/ha-topping-control/issues/268)). Evidence labels: **verified (hardware)**, **verified (simulated)**, **recorded**, **inferred**, **unknown**. Facts that were only read in a source are labelled **read, not tested**.

An entry can use USB alone or together with Bluetooth. How a user sets that up is in [usage.md](usage.md#connection-over-usb). It was tested with a real DX5 II (V2.63) in a test installation of Home Assistant on Linux, in a container. What the device sends is in [usb-protocol.md](usb-protocol.md).

## Goal

The DX5 II can be read and controlled over USB, next to Bluetooth. One DAC stays one device in Home Assistant. If one connection is lost, the other one takes over.

## Layers

| Layer | Task | State |
| --- | --- | --- |
| `usb_protocol.py` | Reports to status and events, and changes to frames, without Home Assistant and without a device | Exists |
| `usb_link.py` | Finds and opens the DAC, reads and writes | Exists |
| Shared session in `transport.py` | Everything that protects volume and mute. It exists once, for both connections | Exists |
| `connection.py`, `persistent.py` | Which connections an entry has, and which one is used now | Exists |
| `coordinator.py` | Does not know which connection is used, except to show it | Exists |
| `config_flow.py` | Adds and removes a connection | Exists |

## Rules for USB

- **Finding the DAC:** through `/sys/class/hidraw`, with vendor `152a`, product `8750`, the product name exactly `DX5 II`, and interface 2. Other models share the ID, so the name is required. No new dependency.
- **Noticing a new connection:** a DAC that is pulled out and plugged in again quickly can get the same `hidraw` number. `busnum` and `devnum` of the USB device tell the two connections apart, because Linux counts `devnum` up (read, not tested). If they cannot be read, the DAC is still found, but a quick reconnection can stay unnoticed there.
- **Reading:** a thread reads the device and drops the empty reports, about 500 a second, so that the event loop never sees them. It ends quickly and with certainty when the session closes or the cable is pulled.
- **After opening:** reports can be old changes. They are dropped until the first complete reply to our own request.
- **Changes:** one is done only after the reply of the DAC **and** a full status that matches. Mute and unmute are the exception, as over Bluetooth: they are done after the reply, and the full status follows. The same applies to the volume [while a control is dragged](#volume-while-a-control-is-dragged). Only registers that a supervised test has changed may be written in a release.
- **PEQ and input level:** available, with the same limits as over Bluetooth. [Details](#peq).

## Connection

[usb_link.py](../custom_components/topping_control/usb_link.py) has three parts: the search, the link to one opened device, and `UsbSession`, which connects the link to the shared session.

- **The search** reads only the files of Linux about the interface, the two USB numbers and the product name. It never reads those with the serial number, and it opens no device. What cannot be read is skipped.
- **After opening**, the numbers of the opened file are compared with those of the device, and the device is looked up again. Otherwise another device that has got the same name meanwhile could receive a request.
- **The right DAC** is known only from the serial number in its first status, so every connection begins with one. With several, each one is asked until the right one is found. The others are closed again and get no change.
- **Two threads for each connection.** One only reads. The other opens, writes and closes, strictly one after the other. So a device whose opening was cancelled is still closed, and no file is closed while something is written to it. A write that blocks does not stop the event loop. If the time limit has passed, a write that has not begun is dropped.
- **The reading thread** wakes about 100 times a second instead of 500, because it lets reports collect for 10 ms. It drops the empty ones and passes the others on in order. More than 2048 waiting reports end the session.
- **Lost reports:** the driver drops reports silently if the thread is late. When it finds as many as the driver can keep, some may be missing after them. Then a reply that is expected or arriving is not used, also if only its end can be missing, and is requested again after 0.1 s. For the PEQ profiles, this waits until the rest of the damaged upload has arrived. The time limit of the first request stays. A change is never repeated. If reports are lost while a setting or the PEQ is changed, the result is uncertain. A recalled scene is confirmed by the full status after its settle time, so a loss before that status does no harm. After a loss during it, the recall fails and a temporary mute stays. Where only the reply counts, as for the media keys, a loss after the reply changes nothing. The full status is read before the next change.
- **Reports are lost when Home Assistant starts**, because its event loop and threads are busy then. In 3 of 7 observed restarts, the reading thread was 0.09 to 0.15 s late, records of the first status were missing, and Home Assistant used Bluetooth for 70 to 80 s (recorded, V2.63). With the status requested again, 5 of 5 starts used USB, although reports were lost in each of them (verified (hardware), V2.63, 28 December 2026). The same for the profiles is verified (simulated).
- **Before a write**, everything that has already arrived is handled first, so that the last checks know it.
- **The reply to a change** is the first report after the write of that register with the requested value. Another value is a change that somebody else made, and makes the result uncertain, except for the [volume](#a-turn-of-the-knob-during-a-volume-change). If the change was refused at the last moment, or nobody waits for the reply any more, the report counts as a change like any other. The reply to a new input or output has no volume, unlike over Bluetooth. The full status shows it.
- **Without a report:** [a few changes have none](usb-protocol.md#what-the-device-reports-after-a-change). For these the session waits 0.25 s, and then only the full status decides. After saving a scene or pressing a button, it shows that the device still answers. A saved scene must also have changed nothing.
- **Related reports:** the registers that the device is known to report together with a change do not make it uncertain (`SIDE_REPORTS`). For a new input, those of the PEQ count only if the PEQ memory follows the input (inferred). The sampling rate never makes a change uncertain, because it depends on the music. Every other unexpected report does.
- **Volume and mute:** when somebody turns the knob, the device reports the end of the mute first and the volume 0.15 s later. The first report alone is enough to stop a change that relies on the mute, or to make its result uncertain. This includes a change of the volume, also if the status then shows only another volume, because the integration cannot know who ended the mute. The integration then does not unmute, and reads the full status before the next change. **A change that is written in the moments before the first report is not stopped**, only recognised as uncertain, as over Bluetooth.
- **A lost cable, a failed or blocked write, or a missing reply** ends the session. The change is then uncertain, and never repeated.

### A turn of the knob during a volume change

Somebody can turn the knob while Home Assistant changes the volume, which is no fault of the connection ([#303](https://github.com/RoniSeppala/ha-topping-control/issues/303)). The same rules apply over Bluetooth:

- **A full status decides.** The device can combine our change with a step of the knob, and [reports only the sum](usb-protocol.md#what-the-device-reports-after-a-change). So the session waits only 0.5 s for the report. If the volume is reported again while the status is read, the status is read once more.
- **If the status shows another volume,** the change is refused, and the connection stays. The entities and the cards show the volume of the device at once. Our change is never repeated, and the volume changes that waited for it are dropped, because they relied on it.
- **Only the volume may differ.** Another output, input, gain, mute, volume step, mode or memory setting still makes the result uncertain and ends the session.
- **A status that cannot be read** still ends the session.

Over Bluetooth, the reply names its request. A missing one, or one with another volume, still ends the session there.

These rules are verified (simulated) over both connections. With a DX5 II, the connection stayed in a [test with the knob](verification.md#acceptance-session-v130) over each of them (verified (hardware), V2.63). That the device reports the sum is recorded over USB with V2.63.

### Volume while a control is dragged

The cards send each step with the WebSocket command `topping_control/move_volume`, with the level that they show (`from`) and the next one (`to`). The integration decides about each step ([#290](https://github.com/RoniSeppala/ha-topping-control/issues/290)):

- **Only from the level that the user has seen.** If the device is at another one, the step is refused and the card lets go. A step is also refused while another change is running, and never repeated.
- **Louder by at most 1 dB for each step and 10 dB a second.** The integration makes a louder step wait until its time has come, and checks everything after that. The limits and checks of an ordinary change apply too.
- **The report of the device confirms a step.** The full status follows 0.5 s after the last one. If it shows something else, the session ends, as after a mute.
- **The periodic status waits for the end of a drag,** and the status after the last step does not read the PEQ. Together they took 1.7 s at the device, but a step waits for 1 s at most and is then refused. A drag that begins during such a reading can still be refused. Then the card lets go, and the user has to drag again.
- **If the knob is turned meanwhile,** the device can combine one of our steps with one of the knob, and [reports only the sum](usb-protocol.md#what-the-device-reports-after-a-change). So the session waits only 0.5 s for the report of a step. Without one, or after any other volume, a full status decides. If it does not show our value, the step is refused and the connection stays, also while the knob keeps turning. The same applies to [an ordinary volume change](#a-turn-of-the-knob-during-a-volume-change).
- **Mute at the device:** a volume that is written in the moment before the device reports a mute [ends that mute](#connection), as with every change. A drag writes up to 10 times a second, so this is more likely during one. The step is then refused, but the device stays unmuted.
- **The release is an ordinary change** with a full status. The card sends it only after the last step has succeeded.

Over Bluetooth, the same rules apply through a local adapter, with [a few differences](bluetooth.md#volume-while-a-control-is-dragged). Through an ESPHome proxy and with fresh connections, `follows_drag` is false and the command is refused.

`async_identify` reads the only DAC once and returns the fingerprint of its serial number. The key for that is created once and kept in the storage of Home Assistant (`topping_control.usb`). If this file is lost or damaged, a new key is created, and the DAC has to be connected again. The integration cannot recognise the DAC of the old entry then. **Before** you connect it again, delete the entry if it was created over USB. If it was created over Bluetooth, remove USB with **Reconfigure** and add it to the same entry again. Otherwise the DAC could get a second entry with its own volume limits.

## PEQ

All rules of the shared session apply: the boost limit is checked before the first write, and the profiles are read before and after every edit. These points are different from Bluetooth:

- **Reading** always gives all profiles. An upload is complete or there is none: count, order and number of the reports must be right. Otherwise the session ends with an error. The active profile is the one that the device reported last.
- **Uploads for another program**, for example TOPPING's web tool, also arrive here. They are dropped. If one was arriving when we asked, its end cannot be told from ours, so the profiles are requested again, within the same time limit.
- **An edit writes all values of the filter or preamp**, also those that stay the same, and the on value of each channel last. So a value that another program has left there cannot take effect together with ours.
- **What is held for another filter or the preamp** did not take effect in [one test of each case](usb-protocol.md#editing-a-profile). As a precaution, the connection still remembers every filter and preamp of which it has written or seen a value without the on value, also after a new connection. The next edit of that channel first writes their present values again. If that is the eleventh filter, the edit is refused. This memory ends when Home Assistant stops.
- **The report of a value never confirms an edit**, because the device [reports what it only holds](usb-protocol.md#editing-a-profile). Only the profiles that are read afterwards do. If the report is missing, they decide too.
- **An edit, a name or a new profile is never written during an upload that the connection knows of**, because the device [loses values then](usb-protocol.md#writing-while-the-profiles-are-sent), although it reports them. This also applies to an upload that another program asked for, and to one that was requested here and is no longer wanted. Before it reads the status, the connection waits for the end for up to 4 s. If an upload begins after that, it waits once more, but only while the status is new enough. When the time is up, the change is refused before anything is written, and the connection stays. If nothing of an upload arrives for 2 s, it counts as over. Mute and standby do not wait: a change that still waits is given up for them. Commands of one frame, such as selecting a profile, do not wait either.
- **The frames of one edit are written without a break.** If the change is cancelled meanwhile, the rest is still written, so that no value stays held. If the connection is lost in between, the result is uncertain, and the profiles are read before the next change.
- **Left and right have their own registers.** So no channel is selected first (`342` over Bluetooth). An edit of one channel leaves the other one alone, also while both are edited together (verified (hardware)). Whether they are cannot be read over USB, and `1112` is never written.
- **An eleventh filter** in use, or a filter of unknown type, leaves the profile readable. Its boost is unknown, and it cannot be edited.
- **Names:** the same characters are allowed as over Bluetooth, but a name must also fit in 15 bytes of UTF-8, where a letter with an accent takes 2. A longer one is refused before anything is sent. Of the letters with an accent only `ä` was tested, and only for another name, not for a new profile.
- **A selection by another program** is known from the report of the selection alone. The active profile [may not follow](usb-protocol.md#what-the-device-reports-after-a-change-of-the-peq), and changes nothing more if it does.
- **A repeated report of the active profile** can be the beginning of an upload, or a program that has replaced the profile. The connection waits 0.05 s for the upload, and otherwise takes it for a change.
- **Remaining risk:** the registers of an edit have no number of a profile. If somebody selects another profile in the few milliseconds before the write, the edit reaches that one. This is recognised afterwards, but not prevented.
- **The same applies to an upload that begins during the write**, or whose first report has not arrived yet. An edit then shows an error, and can be repeated. **After an error with a new profile, the profile can still be in the device and selected**, with some wrong values. The integration cannot delete it. Check it, and delete it in the TOPPING app.

**After a new name or a new profile**, the device [may report the active profile](usb-protocol.md#what-the-device-reports-after-a-change-of-the-peq). The connection waits for that for up to 0.25 s after a name and 2 s after a new profile. Then it reads the profiles in any case, and only they confirm the change. If the report comes later and disturbs the reading, they are read once more.

### Preview of the PEQ

The [preview](usb-protocol.md#peq-preview) plays changes before they are stored. The device can end one at any moment, and then stores the same writes, or it goes on after its program is gone. These rules follow from that. The frames and what the device does were [verified with a DX5 II](usb-protocol.md#peq-preview). Tests of the integration with a real device are in the [verification record](verification.md#peq-preview-of-the-integration-269).

- **Who may start one:** only the PEQ card, only over USB with the persistent connection and **Device control**, and only while PEQ is on. Each value has the same checks as a stored change, also the limit **Maximum PEQ boost**.
- **The start is muted.** Whether the device first plays what an earlier preview has left there is unknown. So the device is muted, the preview is started, all filters and preamps of the stored profile are written, with an eleventh filter that is off, and only then it is unmuted. For that, the preview must still be ours, and the volume, the input, the output and the gain must be as before. A device that was muted before stays muted. **Every other end of the start leaves the device muted**, and the error says so. Later changes do not mute. If unmuting would not be permitted, for example without a volume limit, nothing is started.
- **The start is sent twice**, before and after the filters and preamps, because the device otherwise ends the preview after 2.04 s. The device accepted the second start only with the eleventh filter, too. The values are written as fast as was tested, and all of them must have been reported. The second start must be sent within 1.5 s of the first one. Otherwise the preview is ended, the device stays muted, and the error is shown. **The preview counts as running only when the device has [accepted](usb-protocol.md#start-values-and-end) the second start.** If that is not reported within 1 s, the preview is ended in the same way.
- **PEQ must be on**, also directly before the first frame. The device would otherwise turn it on for the preview, which can change the level.
- **Before each filter** the device is asked, and it must say that our preview is active, with our marks, source and slot. Every single value waits for the report of the one before. Reports arrive in order, so an end that was reported before that is known, and nothing more is written. The value that makes a filter take effect comes last. **A gap of some milliseconds remains** between the end in the device and its report. A value that is sent in it can be stored. During the start, these are the values that are stored already, and at most the eleventh filter, which is off and without gain. When something else is the cause, for example the remote control, the report came up to 142 ms later, and that of standby 760 ms after the command (the end of the preview itself after 2.7 s). Before every change of this integration that ends a preview, except standby, the preview is therefore ended first, and its report awaited.
- **After an end during a change**, the profiles are read and compared with those from before the preview. If the stored profile has changed, or cannot be read, the card says so. If something else than this integration ends the preview up to 1 s after a change, the card says without a comparison that the stored profile may have changed. The integration does not change it back.
- **The profiles are read during a preview, too.** The device then sends the stored ones, and the preview goes on.
- **When it ends:** on **Save** and **Cancel**, when the editor closes, when the card has not been heard of for 30 s, when the entry unloads and when Home Assistant stops. After a lost connection or a crash, it is ended after the next connection. For that, the integration recognises its own marks, which differ for each installation. If the end fails, it is tried again after 10 s. The device itself ends a preview in standby.
- **A preview with other marks is never ended or changed.** While it plays, changes of the filters, the preamp and the profiles are refused, and so are selecting a slot and turning PEQ on. Turning PEQ off and standby are permitted, although the device then ends that preview. **PEQ maximum boost** still describes the stored profile, and its attribute `preview` is `other`. The same applies if the state cannot be understood.
- **Mute and standby never wait for a preview.** They are sent first, and a step of the preview that is running is given up. In standby, the device ends the preview, and the integration checks it. Mute, volume, balance and settings that have nothing to do with the PEQ leave it running.
- **Unmuting waits for the end of an unfinished preview**, for example after the cable was lost during the start. Nobody knows which filters would be heard then. If it cannot be ended, the unmute is refused. This applies only to changes from Home Assistant, not to the knob or the remote control.
- **Everything else ends our preview first**, for example another slot, PEQ on or off, another input or output, a scene and a remote button. If it cannot be ended, that change is refused. Other changes of the PEQ are refused until the preview is saved or cancelled.
- **Save** first ends the preview, and then stores what was heard as one ordinary change with all its checks. If that fails, the values that were heard are lost.
- **If USB is lost and Bluetooth takes over**, an unfinished preview cannot be ended there. Changes of the PEQ and unmuting are refused until the device was connected over USB again. After a restart of Home Assistant, that is not known over Bluetooth, because it does not report previews.

## Input level

The connection writes the heartbeat every 5 s, only while an entity shows the level and no change is running. The reading thread keeps only the newest complete group and passes on at most one every 0.08 s, so the 480 reports a second never reach the event loop and do not delay a reply. An incomplete group is dropped. Levels are never logged.

## Decoder

- **A status is complete or there is none.** All 70 records must arrive in the recorded order. A missing or misplaced record gives no status, and most of them end the decoder with an error. The same goes for a repeated one, except that one of `713e` to `7141` and `7132` cannot be told from a report of a change with a known value. After an error, the decoder has to be replaced together with the connection. That is also necessary if a reply does not arrive in time: a reply does not say which request it answers.
- **It passes the validation of a Bluetooth status**, and the checks before a change use the same function for both.
- **A change during a reply makes it worthless** (`SupersededReply`), because some records can be older than the change and others newer. So does a change since the last reply that the new one contradicts. The caller requests the status again, and must limit how often, because a device that keeps reporting changes would never give a status. A repeated report with the known value does not count.
- **`convolution` and `simple`** come from [one bit each](usb-protocol.md#records-of-register-710c). If there is not exactly one known bit, the field is missing. That is how the integration already represents an unknown setting: the entities show it as unknown, and a change of it is refused.
- **Changes** become events only for registers with enough evidence. The table `CHANGES` has the register, the field and the label of each one:

| Label in `CHANGES` | Meaning | Result |
| --- | --- | --- |
| Verified (hardware) | Compared with the same setting over Bluetooth on our device, for a change over Bluetooth or USB | Event with the value. For `7105`, `711e`, `7121`, `713f`, `7140` and `7141` it also asks for a full status. A setting that has no event over Bluetooth has none here either, and is treated like an inferred one. The line mode (`710e`) has one that only adds caution, because a short visit to DAC mode changes which volume is recalled later |
| Inferred | Only the name in [toppingctl](https://github.com/gjcourt/toppingctl/blob/main/vendor_commands.py) | `UnrecognisedEvent` |

- **`UnrecognisedEvent`** makes the persistent connection read the full status before the next change, as for an unknown message over Bluetooth. So a missing name costs time, but a wrong one cannot show a wrong value. Unknown registers and unknown values are treated in the same way.
- **Ignored:** the [input levels](usb-protocol.md#input-level) `7130` and `7131`, which do not reach the decoder, the request for them, `7138` outside its place in a reply, which [belongs to a restart of Bluetooth](usb-protocol.md#bluetooth-restart), and unchanged values of the registers at the end of a reply. Otherwise two programs that read the same DAC would keep causing requests of each other.
- **Writing:** the table `WRITABLE` has the registers and values [with evidence](usb-protocol.md#changing-a-setting). Everything else is refused. For a setting, `Capabilities.commands` says so before anything is sent. A value is checked directly before the write. Volume, balance and masks have the range of Bluetooth, and all limits of the shared session apply before it.

## Identity

- An entry keeps the unique ID it was created with. For Bluetooth that is the address. For an entry that is created over USB it is a keyed hash of the serial number (HMAC-SHA-256).
- **The serial number is private.** It is never stored, logged, shown, or part of an error. The key belongs to the Home Assistant installation, so nobody can find the number by trying all of them.
- Entity IDs, history, limits and options never change when a connection is added or used.
- To add the other connection, the user confirms that it is the same DAC, both statuses must match, and exactly one DX5 II is connected over USB.

## Choice of the connection

- The option **Connection** has the values automatic, only Bluetooth and only USB. Existing entries stay on only Bluetooth.
- Only one connection is open at a time. USB is preferred.
- **DAC mode** follows the same rules on both connections. That it was left is remembered for the device and not for the connection. So the next change of input or output counts as one with an unknown level, also if the connection was switched in between (**verified (simulated)**).
- An interrupted change is never repeated on the other connection. It is uncertain, as after any lost connection, and waiting changes are dropped.
- After every switch comes a full status, and only then a change.
- **aptX** restarts only the Bluetooth of the device. USB stays in use, and the full status over USB confirms the change. Bluetooth is not tried for 15 s after it, the time that it also gets after a change over Bluetooth. [It can take longer, and be lost once more](usb-protocol.md#aptx), so for 60 s a failure of Bluetooth is expected: it does not count, and causes no message under Repairs.
- The integration returns to the preferred connection only when that one has been stable for a while and no change runs or waits.
- **Directly after the DAC appears on USB**, Linux does not let it be opened for about 0.1 s. A refusal in the first 3 s is therefore no failure, and the next attempt follows after 2 s. A later one is a real problem with the access.
- Entries that use a fresh connection for each request stay on Bluetooth and work as before.
- **USB mode** (`7109`) ends the connection over which it is changed, because [the device restarts its USB interface](usb-protocol.md#usb-mode):
    - The device does not report the change, so it counts as sent when the interface disappears. It is confirmed only by the first full status after that, and never sent again. Until then no other change is accepted, for at most 30 s after the change was sent if a status shows the old mode. One more status is then read.
    - The restart is no failure. The interface is opened again as soon as Linux shows a new connection (`busnum` and `devnum`). The old one is not opened meanwhile, only after 20 s if it is still there. When the new one appears, it has 10 s to answer, and attempts that fail in that time do not count either. One that lasts longer is an ordinary failure.
    - Bluetooth is used only if USB stays away or does not answer in that time. If it stays away, a warning in the log says so.
    - **The device keeps its product ID and name.** If it had others after the change, it would not be found on USB and never opened (**verified (simulated)**). The entry would then use Bluetooth, or be unavailable with only USB, until the mode is changed back.

## Access to the device

Linux shows the control interface as `/dev/hidraw<N>`. Everything in this section was **read on 27 December 2026, not tested**, unless it says otherwise.

| Where Home Assistant runs | Can it open the device? |
| --- | --- |
| Home Assistant OS | Probably, without any setup |
| Container on Linux | Probably with the documented `--privileged`. After plugging in again, the container may need a restart |
| Linux without a container, for development | As root. Other users need a udev rule |
| Windows, macOS | Not directly. Home Assistant OS in a virtual machine needs the DAC passed through to it |

- **Home Assistant OS:** its [kernel configuration](https://github.com/home-assistant/operating-system/blob/dev/buildroot-external/kernel/v6.18.y/haos.config) has `CONFIG_HIDRAW=y`. The Supervisor starts Home Assistant [as a privileged container with `/dev`](https://github.com/home-assistant/supervisor/blob/main/supervisor/docker/homeassistant.py), and its [device rules](https://github.com/home-assistant/supervisor/blob/main/supervisor/hardware/policy.py) include `hidraw`. `/dev` is [mounted read-only](https://github.com/home-assistant/supervisor/blob/main/supervisor/docker/const.py), which should not prevent writing to a device in it (inferred).
- **Container:** the [installation guide](https://www.home-assistant.io/installation/linux/) uses `--privileged`, which gives access to the devices of the host. Without it, [`--device`](https://docs.docker.com/reference/cli/docker/container/run/#device) adds a single one. Docker [assigns the devices when the container is created](https://docs.docker.com/reference/cli/docker/container/run/#device-cgroup-rule). A DAC that is plugged in later, or gets another number, is therefore probably missing until a restart. Mounting `/dev` should avoid that (inferred).
- **Linux without a container:** a new device node belongs to root with [mode 0600](https://github.com/torvalds/linux/blob/master/drivers/base/devtmpfs.c), and the [default rules of systemd](https://github.com/systemd/systemd/blob/main/rules.d/50-udev-default.rules.in) set no group for `hidraw`. HIDAPI has an [example of a udev rule](https://github.com/libusb/hidapi/blob/master/udev/69-hid.rules). This is no longer an [installation type](https://www.home-assistant.io/installation/how-home-assistant-runs/#installation-types) of Home Assistant.
- **Windows and macOS:** `hidraw` is a [driver of the Linux kernel](https://docs.kernel.org/hid/hidraw.html), so it does not exist there. Home Assistant [runs there in a virtual machine](https://www.home-assistant.io/installation/how-home-assistant-runs/), and its container guide excludes Docker Desktop. While the DAC is passed through to the virtual machine, the computer itself probably cannot play music through it (inferred). For Windows, [usbipd-win](https://learn.microsoft.com/en-us/windows/wsl/connect-usb) can connect a USB device to WSL.
- **A DAC on another computer** needs a helper program there ([#241](https://github.com/RoniSeppala/ha-topping-control/issues/241)).

Two properties of the [kernel driver](https://github.com/torvalds/linux/blob/master/drivers/hid/hidraw.c) matter here:

- It keeps [64 reports](https://github.com/torvalds/linux/blob/master/include/uapi/linux/hidraw.h) for each program and silently drops further ones. At 500 reports a second that is about 0.13 s. A thread that is delayed for longer loses records, and the decoder then gives no status.
- Every program that opens the device receives every report, including replies to requests of the others. A reply that another program asked for can therefore be taken for our own. It is just as complete, but can be a fraction of a second older than our request.

## Open questions

These need a supervised test with a DX5 II:

1. Does the device accept more samples of volume, balance and enabled choices?
2. When is the content of a reply fixed: at the request, or for each record as it is sent?
3. Do `710f` and `712a` belong to the sampling rate and DC detection?
4. Does the DAC report a volume that an input or output recalls?
5. Can the end of an old reply arrive after opening?
6. PEQ: does the device accept other letters than `ä` in a name, and `ä` in the name of a new profile? When does it report the active profile after a new name? How long is a value held? What does the device do with a request for the profiles while it sends them, and what does a new profile contain in the place of a lost value?
7. Preview of the PEQ: does it go on while the cable is out? What do another USB mode, another input or output, a new or renamed profile and a factory scene do to it?
