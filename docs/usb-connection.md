# Connection over USB

Use this when: working on USB support ([#234](https://github.com/RoniSeppala/ha-topping-control/issues/234), [#276](https://github.com/RoniSeppala/ha-topping-control/issues/276), [#277](https://github.com/RoniSeppala/ha-topping-control/issues/277)). Evidence labels: **verified (hardware)**, **verified (simulated)**, **recorded**, **inferred**, **unknown**. Facts that were only read in a source are labelled **read, not tested**.

An entry can use USB alone or together with Bluetooth. How a user sets that up is in [usage.md](usage.md#connection-over-usb). It is tested with a simulated device only: no real DAC has been used over USB in Home Assistant yet. What the device sends is in [usb-protocol.md](usb-protocol.md).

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
- **Changes:** one is done only after the reply of the DAC **and** a full status that matches. Mute and unmute are the exception, as over Bluetooth: they are done after the reply, and the full status follows. Only registers that a supervised test has changed can be written.
- **PEQ:** unavailable while USB is in use, until there is evidence for it.

## Connection

[usb_link.py](../custom_components/topping_control/usb_link.py) has three parts: the search, the link to one opened device, and `UsbSession`, which connects the link to the shared session.

- **The search** reads only the files of Linux about the interface, the two USB numbers and the product name. It never reads those with the serial number, and it opens no device. What cannot be read is skipped.
- **After opening**, the numbers of the opened file are compared with those of the device, and the device is looked up again. Otherwise another device that has got the same name meanwhile could receive a request.
- **The right DAC** is known only from the serial number in its first status, so every connection begins with one. With several, each one is asked until the right one is found. The others are closed again and get no change.
- **Two threads for each connection.** One only reads. The other opens, writes and closes, strictly one after the other. So a device whose opening was cancelled is still closed, and no file is closed while something is written to it. A write that blocks does not stop the event loop. If the time limit has passed, a write that has not begun is dropped.
- **The reading thread** wakes about 100 times a second instead of 500, because it lets reports collect for 10 ms. It drops the empty ones and passes the others on in order. More than 2048 waiting reports end the session.
- **Lost reports:** the driver drops reports silently if the thread is late. When it finds as many as the driver can keep, some may be missing. Then a reply that is arriving is requested again, and the full status is read before the next change.
- **Before a write**, everything that has already arrived is handled first, so that the last checks know it.
- **The reply to a change** is the first report after the write of that register with the requested value. Another value is a change that somebody else made, and makes the result uncertain. If the change was refused at the last moment, or nobody waits for the reply any more, the report counts as a change like any other. The reply to a new input or output has no volume, unlike over Bluetooth. The full status shows it.
- **Without a report:** [a few changes have none](usb-protocol.md#what-the-device-reports-after-a-change). For these the session waits 0.25 s, and then only the full status decides. After saving a scene or pressing a button, it shows that the device still answers. A saved scene must also have changed nothing.
- **Related reports:** the registers that the device is known to report together with a change do not make it uncertain (`SIDE_REPORTS`). For a new input, those of the PEQ count only if the PEQ memory follows the input (inferred). The sampling rate never makes a change uncertain, because it depends on the music. Every other unexpected report does.
- **Volume and mute:** when somebody turns the knob, the device reports the end of the mute first and the volume 0.15 s later. The first report alone is enough to stop a change that relies on the mute, or to make its result uncertain. The integration then does not unmute, and reads the full status before the next change. **A change that is written in the moments before the first report is not stopped**, only recognised as uncertain, as over Bluetooth.
- **A lost cable, a failed or blocked write, or a missing reply** ends the session. The change is then uncertain, and never repeated.

`async_identify` reads the only DAC once and returns the fingerprint of its serial number. The key for that is created once and kept in the storage of Home Assistant (`topping_control.usb`). If this file is lost or damaged, a new key is created, and the DAC has to be connected again.

## Decoder

- **A status is complete or there is none.** All 70 records must arrive in the recorded order. A missing or misplaced record gives no status, and most of them end the decoder with an error. The same goes for a repeated one, except that one of `713e` to `7141` and `7132` cannot be told from a report of a change with a known value. After an error, the decoder has to be replaced together with the connection. That is also necessary if a reply does not arrive in time: a reply does not say which request it answers.
- **It passes the validation of a Bluetooth status**, and the checks before a change use the same function for both.
- **A change during a reply makes it worthless** (`SupersededReply`), because some records can be older than the change and others newer. So does a change since the last reply that the new one contradicts. The caller requests the status again, and must limit how often, because a device that keeps reporting changes would never give a status. A repeated report with the known value does not count.
- **`convolution` and `simple`** come from [one bit each](usb-protocol.md#records-of-register-710c). If there is not exactly one known bit, the field is missing. That is how the integration already represents an unknown setting: the entities show it as unknown, and a change of it is refused.
- **Changes** become events only for registers with enough evidence. The table `CHANGES` has the register, the field and the label of each one:

| Label in `CHANGES` | Meaning | Result |
| --- | --- | --- |
| Verified (hardware) | Compared with the same setting over Bluetooth on our device, for a change over Bluetooth or USB | Event with the value. For `7105`, `711e`, `7121`, `713f`, `7140` and `7141` it also asks for a full status. A setting that has no event over Bluetooth has none here either, and is treated like an inferred one |
| Inferred | Only the name in [toppingctl](https://github.com/gjcourt/toppingctl/blob/main/vendor_commands.py) | `UnrecognisedEvent`, except for the line mode (`710e`): its event only adds caution, because a short visit to DAC mode changes which volume is recalled later |

- **`UnrecognisedEvent`** makes the persistent connection read the full status before the next change, as for an unknown message over Bluetooth. So a missing name costs time, but a wrong one cannot show a wrong value. Unknown registers and unknown values are treated in the same way.
- **Ignored:** `7130` and `7131`, which are [input levels](https://github.com/gjcourt/lab/blob/main/01-audio-midi/_reference/topping-dx5ii-hid-protocol.md) (notes of the author of toppingctl), and unchanged values of the registers at the end of a reply. Otherwise two programs that read the same DAC would keep causing requests of each other.
- **Writing:** the table `WRITABLE` has the registers and values [with evidence](usb-protocol.md#changing-a-setting). Everything else is refused. For a setting, `Capabilities.commands` says so before anything is sent. A value is checked directly before the write. Volume, balance and masks have the range of Bluetooth, and all limits of the shared session apply before it.

## Identity

- An entry keeps the unique ID it was created with. For Bluetooth that is the address. For an entry that is created over USB it is a keyed hash of the serial number (HMAC-SHA-256).
- **The serial number is private.** It is never stored, logged, shown, or part of an error. The key belongs to the Home Assistant installation, so nobody can find the number by trying all of them.
- Entity IDs, history, limits and options never change when a connection is added or used.
- To add the other connection, the user confirms that it is the same DAC, both statuses must match, and exactly one DX5 II is connected over USB.

## Choice of the connection

- The option **Connection** has the values automatic, only Bluetooth and only USB. Existing entries stay on only Bluetooth.
- Only one connection is open at a time. USB is preferred.
- An interrupted change is never repeated on the other connection. It is uncertain, as after any lost connection, and waiting changes are dropped.
- After every switch comes a full status, and only then a change.
- The integration returns to the preferred connection only when that one has been stable for a while and no change runs or waits.
- Entries that use a fresh connection for each request stay on Bluetooth and work as before.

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

1. Does the device accept more samples of volume, balance and enabled choices? And how does it react to `7106`, `7107`, `7109`, `710e` and 12 V for the trigger?
2. When is the content of a reply fixed: at the request, or for each record as it is sent?
3. Do `7109`, `710e`, `710f` and `712a` belong to the USB mode, line out mode, sampling rate and DC detection?
4. Does the DAC report a volume that an input or output recalls?
5. Can the end of an old reply arrive after opening?
