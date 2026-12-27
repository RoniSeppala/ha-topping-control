# Connection over USB

Use this when: working on USB support ([#234](https://github.com/RoniSeppala/ha-topping-control/issues/234), [#276](https://github.com/RoniSeppala/ha-topping-control/issues/276), [#277](https://github.com/RoniSeppala/ha-topping-control/issues/277)). Evidence labels: **verified (hardware)**, **verified (simulated)**, **recorded**, **inferred**, **unknown**. Facts that were only read in a source are labelled **read, not tested**.

**This is a plan. The integration does not use USB yet.** Only the decoder [usb_protocol.py](../custom_components/topping_control/usb_protocol.py) exists, and nothing calls it. What the device sends is in [usb-protocol.md](usb-protocol.md).

## Goal

The DX5 II can be read and controlled over USB, next to Bluetooth. One DAC stays one device in Home Assistant. If one connection is lost, the other one takes over.

## Layers

| Layer | Task | State |
| --- | --- | --- |
| `usb_protocol.py` | Reports to status and events, without Home Assistant and without a device | Exists, not used |
| `usb_link.py` | Finds and opens the DAC, reads and writes | Planned |
| Shared session in `transport.py` | Everything that protects volume and mute. It exists once, for both connections | Planned. Today it is part of the Bluetooth session |
| `persistent.py` | Chooses the connection | Planned |
| `coordinator.py` | Does not know which connection is used, except to show it | Planned |

## Rules for USB

- **Finding the DAC:** through `/sys/class/hidraw`, with vendor `152a`, product `8750`, the product name exactly `DX5 II`, and interface 2. Other models share the ID, so the name is required. No new dependency.
- **Reading:** a thread reads the device and drops the empty reports, about 500 a second, so that the event loop never sees them. It ends quickly and with certainty when the session closes or the cable is pulled.
- **After opening:** reports can be old changes. They are dropped until the first complete reply to our own request.
- **Changes:** one is done only after the reply of the DAC **and** a full status that matches. No register can be written until a supervised test has shown what the DAC replies.
- **PEQ:** unavailable while USB is in use, until there is evidence for it.

## Decoder

- **A status is complete or there is none.** All 70 records must arrive in the recorded order. A missing or misplaced record gives no status, and most of them end the decoder with an error. The same goes for a repeated one, except that one of `713e` to `7141` and `7132` cannot be told from a report of a change with a known value. After an error, the decoder has to be replaced together with the connection. That is also necessary if a reply does not arrive in time: a reply does not say which request it answers.
- **It passes the validation of a Bluetooth status**, and the checks before a change use the same function for both.
- **A change during a reply makes it worthless** (`SupersededReply`), because some records can be older than the change and others newer. So does a change since the last reply that the new one contradicts. The caller requests the status again, and must limit how often, because a device that keeps reporting changes would never give a status. A repeated report with the known value does not count.
- **`convolution` and `simple` are missing in the status**, because [records 43 and 44 are something else](usb-protocol.md#records-of-register-710c). A missing field is how the integration already represents an unknown setting: the entities show it as unknown, and a change of it is refused.
- **Changes** become events only for registers with enough evidence. The table `CHANGES` has the register, the field and the label of each one:

| Label in `CHANGES` | Meaning | Result |
| --- | --- | --- |
| Verified (hardware) | Compared with the same setting over Bluetooth on our device | Event with the value. For `713f`, `7140` and `7141` it also asks for a full status |
| Recorded | Our device reported several values, and the [notes of the author of toppingctl](https://github.com/gjcourt/lab/blob/main/01-audio-midi/_reference/topping-dx5ii-hid-protocol.md) saw it belong to this setting on another DX5 II | Event with the value |
| Inferred | Only the name in [toppingctl](https://github.com/gjcourt/toppingctl/blob/main/vendor_commands.py) | `UnrecognisedEvent` |

- **`UnrecognisedEvent`** makes the persistent connection read the full status before the next change, as for an unknown message over Bluetooth. So a missing name costs time, but a wrong one cannot show a wrong value. Unknown registers and unknown values are treated in the same way.
- **Ignored:** `7130` and `7131`, which that author recorded as a constant stream of levels, and unchanged values of the registers at the end of a reply. Otherwise two programs that read the same DAC would keep causing requests of each other.
- **Writing:** the table `WRITABLE` is empty, so every register is refused.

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

Linux shows the control interface as `/dev/hidraw<N>`. Everything in this section was **read on 28 December 2026, not tested**, unless it says otherwise.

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

Two properties of the [kernel driver](https://github.com/torvalds/linux/blob/master/drivers/hid/hidraw.c) matter for `usb_link.py`:

- It keeps [64 reports](https://github.com/torvalds/linux/blob/master/include/uapi/linux/hidraw.h) for each program and silently drops further ones. At 500 reports a second that is about 0.13 s. A thread that is delayed for longer loses records, and the decoder then gives no status.
- Every program that opens the device receives every report, including replies to requests of the others. A reply that another program asked for can therefore be taken for our own. It is just as complete, but can be a fraction of a second older than our request.

## Open questions

These need a supervised test with a DX5 II:

1. What does the DAC reply to a change, and when does the full status show it?
2. When is the content of a reply fixed: at the request, or for each record as it is sent?
3. Which of the inferred registers belong to their setting? Line out mode (`710e`), volume memory (`7121`), sampling rate (`710f`) and enabled inputs and outputs (`711b`, `711c`) matter the most.
4. Does the DAC report every change that is made at the device, including a volume that an input or output recalls?
5. What does it send in standby, and can the end of an old reply arrive after opening?
6. Are the levels `7130` and `7131` ever sent, and what starts them?
