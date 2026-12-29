# TOPPING DX5 II settings over USB

Use this when: working on USB support ([#234](https://github.com/RoniSeppala/ha-topping-control/issues/234), [#276](https://github.com/RoniSeppala/ha-topping-control/issues/276), [#268](https://github.com/RoniSeppala/ha-topping-control/issues/268)). This page records what reading and changing the settings of one DX5 II over USB showed. How the integration uses it is in [usb-connection.md](usb-connection.md). Evidence labels: **verified (hardware)**, **verified (simulated)**, **recorded**, **inferred**, **unknown**.

**Every recording contains a serial number.** Register `7133` holds the serial number of the DAC, and the USB descriptor contains one too. Remove both before you share or commit anything ([how](#fixture)).

## Quick reference

| Fact | Value | Evidence |
| --- | --- | --- |
| USB ID | `152a:8750` | Verified (hardware) |
| Control interface | Interface 2, HID. One input and one output report of 16 bytes, without a report number | Verified (hardware) |
| Interface 3 | HID, Consumer Control: [three media keys](#media-keys) | Verified (hardware), USB input |
| Request for all settings | `22 33 10 01 01 71 0c 00 00 00 00 00 00 66 77 00` | Verified (hardware) |
| Reply | 52 records of register `710c`, then a few other registers | Verified (hardware), 6 of 6 requests |
| Checksum | CRC-16/Modbus over bytes 2 to 10, high byte first | Verified (hardware) for the reports of the device |
| Values | The same as over Bluetooth, except that [two fields](#records-of-register-710c) have one bit for each choice | Verified (hardware) in one state of the device |
| Changes | The device reports them by itself | Verified (hardware) for [all tested settings](#changing-a-setting) except `crossfeed_type` (`712b`), which is reported only sometimes |
| First reports after opening | Can be old changes, not the present state | Verified (hardware) |
| PEQ | [Its own registers](#peq). **A report does not prove an edit** | Verified (hardware) |
| PEQ preview | [Register `7137`](#peq-preview). **Values that arrive after its end change the stored profile** | Verified (hardware) |
| Input level | [Only while a program asks for it](#input-level) | Verified (hardware) |
| Changing a setting | [45 registers](#changing-a-setting), with the values of the Bluetooth commands. Most are answered with a report of the new value | Verified (hardware) |

## Evidence and scope

The test was on 27 December 2026 with one DX5 II, firmware V2.63, on Linux 7.3 through `hidraw`. The audio interface was on the same cable. One request was sent, and only this one. The [changes](#changing-a-setting) were tested later on the same day, with the same DAC.

The request and the names of the fields come from [toppingctl](https://github.com/gjcourt/toppingctl) (Apache-2.0), which reports the protocol confirmed on a DX5 II with firmware 2.39. No code was copied.

**Not tested:** other firmware or models, other operating systems, access from Home Assistant in any type of installation, and more than about a minute.

## Report format

All reports have 16 bytes. Numbers are big-endian.

| Byte | Contents |
| --- | --- |
| 0 to 1 | `22 33` |
| 2 | `10` in the request, `20` in all reports of the device |
| 3 | Number of records of this register, for example `34` (52). `01` in the request |
| 4 | Number of this record, from 0. `01` in the request |
| 5 to 6 | Register |
| 7 to 10 | Value |
| 11 to 12 | Checksum. 0 in the request, and the device answers anyway |
| 13 to 15 | `66 77 00` |

On Linux, a zero byte for the report number goes before the 16 bytes of the request.

## Reply to the request

The first record arrived after about 0.13 s and the last after about 0.23 s. All 6 requests were answered completely: 2 with Bluetooth connected, 3 while silence played over USB, and 1 without Bluetooth. The records follow each other every 2 ms. When the device has nothing to report, it sends empty reports of 16 zero bytes at the same rate, 500 a second.

**After opening the interface** 20 times on 29 December 2026, the request was sent at once, and all 20 statuses were complete (verified (hardware), same DAC and firmware). The first record came after 130 ms (median), and the last after 232 ms (median) and 354 ms at most.

### Records of register `710c`

The names are those of the [Bluetooth status](protocol.md#status-interpretation), which has these fields in the same order.

| Record | Field | Record | Field | Record | Field |
| ---: | --- | ---: | --- | ---: | --- |
| 0 | `is_on` | 22 | `remote_enable` | 37 | `dc_detection_sensitivity` |
| 1 to 8 | `device_name` | 23 | `multifunction_key` | 38 | `vu_meter_level` |
| 9 | `volume` | 24 | `usb_mode` | 39 | `vu_display_mode` |
| 10 | `is_mute` | 25 | `brightness_type` | 40 | `remote_a_key_function` |
| 11 | `input_type` | 26 | `language` | 41 | `remote_b_key_function` |
| 12 | `output_type` | 27 | `sampling` | 42 | `crossfeed_type` |
| 13 | `headphone_gain` | 28 | `input_option` | 43 | `convolution`, as one bit, see below |
| 14 | `display_mode` | 29 | `spdif_select` | 44 | `simple`, as one bit, see below |
| 15 | `theme` | 30 | `input_options` | 45 | `xmos_version` |
| 16 | `power_trigger` | 31 | `output_options` | 46 | `mcu_version` |
| 17 | `balance` | 32 | `step` | 47 | `bt_version` |
| 18 | `filter` | 33 | `polarity` | 48 | `dim_screen_timeout` |
| 19 | `mode` | 34 | `volume_memory_mode` | 49 | `dim_screen_type` |
| 20 | `audio_bt_enable` | 35 | `peq_memory_mode` | 50 | `trigger_out` |
| 21 | `aptx_enable` | 36 | `crossfeed_memory_mode` | 51 | `multifunction_double_key` |

- **42 of the 44 numbers were equal to the Bluetooth status of the same moment** (verified (hardware)). Many of them are 0 or 1, so equal values alone do not prove each name. The names of toppingctl and the same order support them.
- **Records 43 and 44 have one bit for the chosen value**, `1 << value` (verified (hardware) through [changes](#changing-a-setting)). After `712c` = 0 and 1, record 43 was 1 and 2. After `712d` = 0, 1, 2 and 3, record 44 was 1, 2, 4 and 8. In all 277 other statuses, both settings were 0 and both records 1. No bit, several bits or an unknown bit is no valid value.
- **The device name** is text with 4 characters in each record, the last character first, and zeros at the end.

### Other registers in the reply

| Register | Records | Contents |
| --- | ---: | --- |
| `713e` | 1 | `remote_mute` (verified (hardware) through a [change](#changing-a-setting)) |
| `713f`, `7140`, `7141` | 1 each | The values of `peq_options`, `pcm_options` and `crossfeed_options` (verified (hardware)) |
| `7132` | 1 | Whether the PEQ is on (verified (hardware) through a [change](#peq)) |
| `7133` | 12 | **Serial number of the DAC.** toppingctl calls it `UsbSerial` |
| `7138` | 1 | No setting. 1, except [around a restart of Bluetooth](#bluetooth-restart), when it is 0 (**recorded**). It probably means that Bluetooth of the DAC is ready (**inferred**). Not shown in Home Assistant, by [decision](https://github.com/RoniSeppala/ha-topping-control/issues/269) |

**Known only by name, and not seen in the reply:** `7110` (DisableController) and `7127` (DeviceName) are in the [list of toppingctl](https://github.com/gjcourt/toppingctl/blob/main/vendor_commands.py). What they do is **unknown**. They were never written, and are left out by [decision](https://github.com/RoniSeppala/ha-topping-control/issues/269) of the maintainer. TOPPING's browser tool has no setting for the DX5 II that the phone app does not have. This was read in its public scripts on 29 December 2026, not tried. What it can do in addition is the [PEQ preview](#peq-preview).

## Changes that the device reports

While the interface is open, the device reports changes without a request, in the same format. Changes that were made over Bluetooth arrived about 0.05 to 0.6 s after the Bluetooth command was sent, at about the time of the Bluetooth reply. This was seen for mute (`7103`) and display brightness (`710a`). A volume report (`7102`) also arrived, after a volume command that ended the mute but had the same value as before, 180. Different volume values were seen only among the old changes below. The time was not measured for other settings.

**After the interface is opened, old changes arrive first.** The first opening gave about 530 reports of changes that had been made over Bluetooth in the minutes before. Never take the first reports for the present state. Only a request gives that.

These old changes came from 34 registers. The names are those of toppingctl's [list of commands](https://github.com/gjcourt/toppingctl/blob/main/vendor_commands.py), and most of them were not checked one by one:

- **Reported with more than one value:** power (`7101`), volume (`7102`), mute (`7103`), input (`7104`), output (`7105`), display brightness (`710a`), line mode (`710e`), sampling (`710f`), headphone gain (`7117`), input mode (`711a`), enabled inputs and outputs (`711b`, `711c`), volume memory (`7121`), function of remote button B (`7124`), enabled PEQ slots, PCM filters and crossfeed presets (`713f`, `7140`, `7141`), and record 1 of register `1114`, which that list does not name.
- **Reported with one value only:** `7109`, `7111`, `7112`, `7113`, `7114`, `711f`, `712a`, `712b`, `712c`, `712d`, `7132`, `713a`, `713b`, `713c`, `713d` and `713e`. So a report does not mean that the value is different from before.

## Changing a setting

**Verified (hardware)**, 27 December 2026, V2.63, muted at -90 dB unless the test needed something else. Each change was read back over USB and, independently, over Bluetooth. The sent frames and the reports after them are in [a fixture](#fixture).

A change has the form of a report, with opcode `20`, count 1, number 1, the register and the new value. The checksum is 0. For example, a volume of 182 (-91 dB) is `22 33 20 01 01 71 02 00 00 00 b6 00 00 66 77 00`. **Only `7101` (power) is different:** it needs number 0 and a real checksum.

The numbers are those of the [Bluetooth commands](control-protocol.md). The integration writes only these registers and [the last settings](#the-last-settings), and only what the table `WRITABLE` has, besides those of the [PEQ](#peq) and the request for the [input level](#input-level):

- **Choices:** only values that were tested.
- **Numbers** (volume, balance and the masks of enabled choices): the same range as over Bluetooth. The samples in the table prove that the number has the same meaning. The other values were not tested over USB.

| Register | Setting | Tested values |
| --- | --- | --- |
| `7101` | `is_on` | 0, 1 |
| `7102` | `volume` | Samples: 180, 182 at 0.5 dB steps. Louder volumes (-30, -35, -55 dB) were only read |
| `7103` | `is_mute` | 0, 1 |
| `7104` | `input_type` | 0 to 3 |
| `7105` | `output_type` | 0 to 6 |
| `7108` | `remote_enable` | 0, 1 |
| `710a` | `brightness_type` | 0 to 2 |
| `710d` | `filter` | 0 to 7 |
| `7111`, `7112` | Recall scene C1 or C2 | 1 |
| `7113` | `display_mode` | 0 to 2 |
| `7114` | `theme` | 0 to 8 |
| `7115` | `power_trigger` | 0, 2 |
| `7116` | `balance` | Samples: -95, -5, 0, 5, 95 |
| `7117` | `headphone_gain` | 0, 1 |
| `7118`, `7123`, `7124`, `713d` | `multifunction_key`, `remote_a_key_function`, `remote_b_key_function`, `multifunction_double_key` | 0 to 9, 11, 13, 14, 15. The device replaces 10 and 12 with another function |
| `7119` | `language` | 0 to 3 |
| `711a` | `input_option` | 0, 1 |
| `711b` | `input_options` | Samples: 1, 11, 15 |
| `711c` | `output_options` | Samples: 63, 127 |
| `711d` | `polarity` | 0, 1 |
| `711e` | `step` | 0, 1 |
| `711f` | `vu_meter_level` | 0, 1 |
| `7120` | `vu_display_mode` | 0 to 3 |
| `7121` | `volume_memory_mode` | 0 to 2. **Can recall a much louder volume at once** |
| `7122` | `peq_memory_mode` | 0 to 2 |
| `7125`, `7126` | Press the free button A or B | 1 |
| `7128` | `spdif_select` | 0, 1 |
| `7129` | `crossfeed_memory_mode` | 0 to 2 |
| `712b` | `crossfeed_type` | 0 to 2 |
| `712c` | `convolution` | 0, 1 |
| `712d` | `simple` | 0 to 3 |
| `7132` | PEQ on or off | 0, 1 |
| `7135`, `7136` | Save the present settings as scene C1 or C2 | 1 |
| `713a` | `dim_screen_timeout` | 0, 10, 30, 60 |
| `713b` | `dim_screen_type` | 0, 1 |
| `713c` | `trigger_out` | 0, 1 |
| `713e` | `remote_mute` | 0, 1 |
| `713f` | `peq_options` | Samples: 1023, 2047 |
| `7140` | `pcm_options` | Samples: 127, 255 |
| `7141` | `crossfeed_options` | Samples: 63, 127 |

### The last settings

**Verified (hardware)**, 28 December 2026, V2.63, supervised and muted at -90 dB. They were tested in a session of their own and are not in the fixture. Every value was compared over Bluetooth.

| Register | Setting | Tested values | What else happens |
| --- | --- | --- | --- |
| `7106` | `audio_bt_enable` | 0 to 2 | With a Bluetooth client connected: nothing, and its connection for control stays. Without one, from 0 to 2: [`7138` is reported](#bluetooth-restart) |
| `7107` | `aptx_enable` | 0, 1 | [Bluetooth restarts](#aptx), USB stays |
| `7109` | `usb_mode` | 0, 1 | [The USB interface restarts](#usb-mode) |
| `710e` | `mode` (line mode) | 0, 1, on LO BAL | [The volume changes](#line-mode) |
| `7115` | `power_trigger` | 1 (12 V) | Nothing in the one second for which it was set: the DAC stayed on. Not tested: a longer time |

#### aptX

After a change over USB, a Bluetooth client was connected again only after 33 and 36 s. One attempt before that found no advertising. About 45 s after the last change, the client lost the connection once more. Over Bluetooth, a new connection once answered [within about 11 s](control-protocol.md#setters-for-the-remaining-settings-pr-77).

#### Bluetooth restart

**Recorded**, 28 December 2026, V2.63. The DAC reports `7138` by itself, without a change of a setting:

| Change | `7138` = 0 | `7138` = 1 |
| --- | --- | --- |
| `7107`, first time | 0.14 s after the status request that follows the change | 10.2 s after the 0 |
| `7107`, second time | 0.30 s after that request | 9.4 s after the 0 |
| `7106` from 0 to 2, without a Bluetooth client | Reported 0.3 s after the change. The value was not noted | Not recorded |

The statuses in between end with `7138` = 0. In all other recordings, more than 600 statuses, it was 1 and never came alone. So the integration ignores it outside its place in a reply, and accepts both values there. Otherwise it would make the change uncertain, as it did for `7106`. Since it is ignored, the changes to 0, 1 and 2 over USB pass in Home Assistant (**verified (hardware)**, same day and firmware).

#### USB mode

- **The device does not report the new mode.** The interface was gone 0.02 s after the change. Writing the present value restarts it too.
- **How long it is away depends on the mode:**

| New mode | Interface back after | First full status after |
| --- | --- | --- |
| 1 (UAC 2.0, 480 Mbit/s) | 1.2 s | About 3 s |
| 0 (UAC 1.0, 12 Mbit/s) | 11.2 to 11.4 s | 13.4 s |

- **It comes back with the same** product ID, name and interface number. For about 0.1 s, Linux shows `/dev/hidraw` but does not let it be opened yet, because udev sets its permissions after that.
- Input, volume, mute and all other settings were unchanged, with Auto Detect off and on.
- After a change over Bluetooth (`272`), the interface goes after about 1 s.

**Through Home Assistant over USB** (**verified (hardware)**, 28 December 2026, V2.63, on Linux):

| New mode | Changes | Back and confirmed after |
| --- | ---: | --- |
| 1 (UAC 2.0) | 5 | 3.4 to 3.7 s |
| 0 (UAC 1.0) | 6 | 13.5 to 13.9 s |

- USB was kept each time, without a change to Bluetooth, also with 3 s between two changes. It also came back after each of 24 later changes.
- In both modes, the kernel log shows the device on the bus again after about 1 s. In UAC 1.0, Linux needs about 10 s more until the HID interface exists.
- **Once, USB did not come back** after a change to UAC 1.0. The cause is unknown, and the same short pause did not reproduce it. The integration warned after 20 s, used Bluetooth and showed the right mode. After about 1 minute without USB, the device went into standby by itself, with **Power trigger** on Signal. Waking it did not bring USB back. Setting UAC 2.0 over Bluetooth did, within 3 s.
- **Lost profiles, recorded once:** after that standby and wake, the PEQ profiles of the device were the five factory presets. This was not reproduced, and the cause is unknown. It is not known either whether the USB mode has anything to do with it. The recordings of that day show:
    - About 26 s after USB had gone away, Bluetooth still showed all nine profiles. So the loss was seen only after the standby and wake (**recorded**).
    - The function for a double press of the knob was then back at 0 (**Input Select**) as well. No other value of the status had changed, except power and mute (**recorded**).
    - In the only other known case, a test script had written invalid numbers into on values. The device dropped the whole list at its next start, but no setting changed. So the two cases probably have different causes (**inferred**).
    - The device may not have stored something completely when USB stayed away. This is possible, but not shown (**unknown**).
    - **Before you change the USB mode, save your profiles:** select each one and [export it](usage.md#add-rename-import-and-export-peq-profiles) as text. The export refuses a profile whose two channels differ, so write that one down.

#### Line mode

| Change | Reports | Status after it |
| --- | --- | --- |
| 0 to 1 | `710e`, then `711f` | Volume 0, the fixed level. Still muted |
| 1 to 0 | `710e` | Volume 70 (-35 dB), **not the 180 (-90 dB) of before**. Still muted |
| 0 to 0 | None | Unchanged |

The new volume is not reported.

### What the device reports after a change

**The only reply is a report of the register with its new value.** It has no reference to the change that caused it. A setting that already has the value is normally reported too. 12 changes of one register without a pause were all reported in the right order.

| Register | Time until the report |
| --- | --- |
| Most | 11 to 14 ms |
| `7122` | 20 ms |
| `7105`, `7113` | 55 to 58 ms |
| `7102`, `7104` | 104 to 168 ms. `7102` was faster on 29 December 2026: 61 to 77 ms |
| `7114` | 180 to 211 ms |
| `7111`, `7112` | 400 to 440 ms, after about 20 other registers |
| `7101` = 0 | 760 ms |
| `7101` = 1 | 2.2 s, and the last related report after up to 3.9 s |

- **Fast changes of the volume** are all reported, in the right order: 100 of 100 at 3, 5 and 8 changes a second, and at about 15 a second when each one waited for the report before it. The reason for the shorter time than in earlier recordings is unknown.
- **The knob and our change at the same time:** the device can combine both and report only the sum. While the knob was turned during 38 changes, 33 were reported exactly, within 118 ms. The other 5 were reported once, together with one step of the knob, 0.5 dB below our value and after about 0.11 s. The last report always matched the full status ([recorded](verification.md#volume-while-a-control-is-dragged-290)).
- **Some changes have no report of their own:** `712b` with 0, 1 or the value that it already has, `7109`, `710e` with 0 while it is 0, saving a scene (`7135`, `7136`), and the buttons (`7125`, `7126`). A button reports only what it changes. So a missing report is no failure there, and only a full status shows the result. A saved scene is confirmed only by a later recall.
- **A volume change ends the mute**, as over Bluetooth. The device reports `7103` = 0 after 11 ms, and **the new volume only about 0.15 s later**. Another time it was 215 ms and 307 ms (28 December 2026). In between, the device reports itself **unmuted at the old volume**. So the integration never writes a volume while the device is muted. Changes of the input, output, gain and step, and recalls, do not end the mute.
- **Waking ends the mute too, and the device does not report that.**
- **A new step changes the volume number**, from 180 to 90 at 1 dB steps, and back. The level stays the same. The device reports only `711e`, not `7102`.
- **A new volume memory can change the volume.** Under mute, 2 to 0 recalled -30 dB, 0 to 1 recalled -55 dB, and 1 to 2 went back to -90 dB. The mute stayed.
- **Other registers are reported with some changes:**

| Change | Also reported |
| --- | --- |
| `7101` | `1114`. After waking also `711f`, `712a`, `7113` |
| `7104` | `712c`, `712d`, `712b` |
| `7105` | `711f`, `712c`, `712d`, `712b`, `1206`, `1204`, `7132` |
| `7113` | `711f` |
| `710e` = 1 | `711f` |
| `7122` | `1206`, `1204`, `7132` |
| `712b` = 2, `712d` | `712c`, `712d` |

- **Input and output changed at the DAC** (verified (hardware), 29 December 2026, V2.63, Bluetooth connected through an adapter). Both connections reported the changes, and both statuses were equal afterwards:

| Change | Reported over USB, before the change itself | Reported over Bluetooth |
| --- | --- | --- |
| Input, 4 changes | `712c`, `712d`, `712b`. When USB was left or selected, also `710f` (sampling), twice, after the change | `262`, and `298` (sampling) in the same cases |
| Output, 7 changes | `711f`, `712c`, `712d`, `712b`, `7132` | `264`, and in 4 cases `330` (the PEQ slot of the output) just before it. This took 0.04 to 1.5 s longer than over USB |

- **Bluetooth can skip an output:** one that was replaced after 0.7 s was reported over USB, but never over Bluetooth (recorded, once).

### In other situations

- **After a power cut**, the DAC answers completely over USB. Over Bluetooth it stays silent until the TOPPING app has connected once.
- **In standby**, the DAC answers a request for the status.
- **Both connections at the same time:** each one shows a change that was made over the other. A turn of the knob arrived over USB about 0.2 s earlier than over Bluetooth.
- **Cable:** when it is pulled out, reading the open device fails at once. After it is back, a complete status was there 0.3 s after the device could be opened again.
- **Audio:** changes of brightness, volume, mute or filter did not restart a playing stream.

## PEQ

On 27 December 2026 the same DX5 II (V2.63) was read and changed through these registers, muted at -90 dB, and every result was compared with the PEQ over Bluetooth. Names with `ä`, what is held for another filter, the channel mode, the reports after several names, [writes during an upload](#writing-while-the-profiles-are-sent) and selections by another program were tested on 28 December 2026 with the same DAC and firmware. The names and the layout come from the scripts of TOPPING's own web tool (home.toppingaudio.com), read on the same day. No code was copied. **No frames were kept as a fixture**, because they contain names of profiles, so the tests use invented profiles in the same layout.

| Register | Write | Evidence |
| --- | --- | --- |
| `1120` | 1: send all profiles. The only request for them | Verified (hardware) |
| `110e` | Select a profile, counted from 0 | Verified (hardware) |
| `7132` | PEQ off (0) or on (1) | Verified (hardware) |
| `9101` to `9a0a` | [Filters](#editing-a-profile) 1 to 10 of the selected profile | Verified (hardware) |
| `9c01` to `9c04` | Preamp of the selected profile | Verified (hardware) |
| `110c`, `110d` | [Another name](#names-and-new-profiles) | Verified (hardware) |
| `110b` | [A new profile](#names-and-new-profiles) | Verified (hardware) |
| `9b01` to `9b0a` | An eleventh filter | Written in a [preview](#peq-preview) with the filter off, and reported (verified (hardware)). What it does when it is on was not tested. The integration writes it, switched off, only at the start of a preview. If the device ends that preview in this moment, it can [reach the stored profile](usb-connection.md#preview-of-the-peq) |
| `1112` | Edit both channels together or one | Read in the web tool. Never written. The device reports it with 0 around a [preview](#peq-preview) (verified (hardware)). Whether that 0 is the channel mode was not tested |
| `7137` | [Start and end a preview](#peq-preview) | Verified (hardware) |
| `110a` | Delete a profile | Read in the web tool, not tested. **Never written** |

### Reading the profiles

After `1120` = 1 the device reports `1206` with the number of the selected profile, counted from 0. Then all profiles follow in register `1106`: two reports with count 2, and 78 reports with count 78 for each profile. 8 profiles took 1.53 s, and all of them were the same as over Bluetooth (verified (hardware)).

- **Of the first two reports**, the first is the number of profiles. The second had always the same value and is **not** the selected profile, although the web tool calls it that.
- **Whether both channels are edited together** cannot be read over USB. While `342` was set to 0, 1, 0 and 2 over Bluetooth, nothing was reported over USB, and the first two reports and the numbers 74 to 77 of the profile stayed the same (verified (hardware)).

| Report of a profile | Contents |
| --- | --- |
| 0 to 3 | 16 bytes, low byte first: 15 for the name, then the number of filters |
| 4, 5 | Left channel: on, preamp |
| 6, 7 | Right channel: on, preamp |
| 8 to 40 | 11 filters of the left channel with 3 numbers each: on (lowest byte), type (second byte) and gain (third byte) in one number, then the frequency, then Q |
| 41 to 73 | The same for the right channel |
| 74 to 77 | 0 |

The units are those of [Bluetooth](protocol.md): frequency in Hz, gain in 0.1 dB with a sign, Q × 10000, and the preamp as a linear factor × 2^25. Names are UTF-8: `Test ä`, set over Bluetooth, was `54 65 73 74 20 c3 a4` (verified (hardware) for `ä`, inferred for other letters).

**The TOPPING app locks its PEQ page after a reading over USB**, with the text "Controlled by computer" (recorded, V2.63). In an app that stayed open, the page was still locked 8.5 minutes after the last reading. After closing and opening the app, it was still locked about 2 minutes after a reading, and usable about 4 and 9 minutes after one. When exactly the lock ends is unknown.

### Editing a profile

Each value has its own register. The first byte is the filter: `91` for the first one, `9a` for the tenth.

| Channel | Type | Frequency | Gain | Q | On |
| --- | --- | --- | --- | --- | --- |
| Left | `9x01` | `9x02` | `9x03` | `9x04` | `9x05` |
| Right | `9x06` | `9x07` | `9x08` | `9x09` | `9x0a` |

The preamp of the left channel is `9c01` and its on value `9c02`, that of the right one `9c03` and `9c04`.

**The device only holds a value until the on value of the same channel is written** (verified (hardware)). Then the held values of that filter or preamp take effect, for that channel only. The other channel stayed unchanged in every status over Bluetooth, although both channels were edited together there (`channel` = 2) and `1112` was not written (verified (hardware) for a filter and the preamp of the left channel, and the preamp of the right one). What is held for another filter does not: a held gain of filter 1 left was not applied by the on value of filter 2 left, of the left preamp or of filter 1 right (verified (hardware), one sample each). How long a value is held is unknown. The end of a [preview](#peq-preview) discards it. **But it reports every value at once**, also while it only holds it. So a report never proves an edit: only reading the profiles again does.

These registers do not say which profile they belong to. It is always the selected one.

### Writing while the profiles are sent

**The device loses values that are written while it sends its profiles.** All 20 filters of a test profile were written as 100 frames with 10 ms between them, and nothing else used the device (V2.63, muted at -90 dB, 28 December 2026):

| Condition | Result | Evidence |
| --- | --- | --- |
| No upload | All 100 values were stored in 4 of 4 rounds. 380 more writes, each after the report of the one before, also lost nothing, including new profiles | Verified (hardware) |
| Uploads running, requested again every 0.7 s | 2 of 100 values were not stored in 4 of 4 rounds: always frames 22 and 23, the frequency and gain of filter 3 left. All the others were stored, and no other profile changed | Verified (hardware) |
| 600 writes of one register during uploads | Every value was reported. So a report does not prove that a value was stored | Verified (hardware) |
| Time until a report during an upload | Up to 1.6 s | Verified (hardware) |

That a queue in the device is full then is **inferred**. What it does with a request for the profiles during an upload, and what a new profile contains in the place of a lost value, is **unknown**.

### Names and new profiles

- **Another name:** `110c` with the number of the profile, a pause of 50 ms, then `110d` with count 4 and numbers 0 to 3. They have 16 bytes, low byte first, filled with zeros. The other names stayed (verified (hardware)). `Test ä` with the bytes above was the same when it was read over Bluetooth (verified (hardware)).
- **A new profile:** `110b` with count 74 and numbers 0 to 73, in the layout of the reports 0 to 73 above, with a pause of 20 ms after every tenth. The number of filters was 10, and the eleventh filter was off. The profile appears at the end, and the device selects it by itself (verified (hardware)).
- **Not tested:** a new profile whose name has other letters than ASCII.

### What the device reports after a change of the PEQ

| Change | Reports |
| --- | --- |
| `110e` | `110e` with the new number. In 6 of 6 selections by another program on 28 December 2026, `110e` came after 2 ms, `7132` after 38 ms and **no `1206`** within 1 to 3 s, although the profiles that were read then showed the new selection (verified (hardware)). Earlier, `1206` also came before and after `7132`. When it does is unknown, so `110e` alone counts |
| `7132` | `1204` = `c0` (off) or `c1` (on) after 11 to 12 ms, then `7132` after 14 to 15 ms |
| `9x01` to `9c04` | The register with the written value, at once |
| `110c`, `110d` | Every frame with the same count, number and value: `110c` after 7 ms, each `110d` after 6 to 15 ms. **`1206` with the active profile only sometimes:** once 99 ms after `110c` was written and 35 ms after the last `110d` was reported, but not within 1.5 s after several other names, of the active profile and of another one |
| `110b` | Every frame with the same count, number and value: the first after 5 ms, the last after 291 ms. Then `1206` with the new profile, 351 ms after the first frame was written. Nothing else in 1.9 s |

The last two rows are **recorded**, the one for `110b` once. When `1206` follows a name is unknown, so nothing may depend on it. Unlike after `110e`, `7132` does not follow.

### PEQ preview

With register `7137`, a program can try filter and preamp values without changing the stored profile. TOPPING's web tool calls it "Audition".

> [!WARNING]
> **A value that arrives after the end of a preview changes the stored profile.** The device reports the value in the same way, so that report does not show the difference. Only the state in `7137` does, and [its report comes later than the end](#what-ends-a-preview). In the first run of our own test, the preview had already ended by itself, and the values went into the stored test profile. Only that profile was affected, and it was put back.

**Evidence:** one device, V2.63, 29 December 2026. The frames were recorded from TOPPING's web tool 1.19.0, whose preview ran for 7.2 s and stored nothing (**recorded**). Then a script ran its own previews on a test profile in slot 8, muted at -90 dB. Everything below is **verified (hardware)** unless it says otherwise. [More about the session](verification.md#peq-preview-and-the-rate-of-volume-changes-269-303-304).

#### Frames

- **Read the state:** opcode `10`, count 1, number 1, value 0. The device answers with three frames after about 12 ms.
- **The state,** in both directions: opcode `20`, count 3, numbers 0 to 2. The checksum is 0 in the frames of the programs.

| Number | Value |
| ---: | --- |
| 0 | `active << 24`, `source << 16` and `(slot - 1) << 8` in one number. `active` is 1 while a preview runs |
| 1, 2 | Two hashes that the program chooses. The script used two fixed numbers, and the device returned them |

`source` is 2 for the "Audition" of the web tool (recorded). [dx5ii-cli](https://github.com/topkie/dx5ii-cli) names 1 for profiles from the cloud, which was not seen (**unknown** here). After the end, the state has `active` 0, `source` 0, the number of the slot, and two hashes of 0.

#### Start, values and end

| Step | Written | Reported |
| --- | --- | --- |
| 1 | The state with `active` 1 | `7132` = 1 and the same state, after about 15 to 20 ms |
| 2 | All values: `9c01` to `9c04`, then `9101` to `9b0a`. These are 114 values, with the eleventh filter off. The web tool wrote them mostly 2 to 4 ms apart, in about 0.4 s | Every value |
| 3 | **The same state again** | If the device accepts it: `1112` after about 20 ms, then `1204`, `7132` and the state, after about 90 ms. Otherwise only the state |
| End | The state with `active` 0, `source` 0 and two hashes of 0 | `1206`, `1112`, `1204`, `7132` and the state, after about 120 ms |

- **Without step 3, the device ends the preview by itself after 2.04 s** (2 of 2). Then come the same reports as at the end, and the state with `active` 0 is the last of them, about 0.07 s after the first. In the other previews, step 3 followed 0.54 to 0.66 s after step 1, and in that of the web tool 0.49 s.
- **Step 3 is accepted only after all 114 values** (**inferred** from the following). After 104 values, without the eleventh filter, the device repeated the state in step 3, but sent no `1112` and no `1204`, and ended the preview about 2.04 s after step 1 (4 of 4 starts, verified (hardware), 29 December 2026, V2.63). After 114 values it always accepted step 3. For the eleventh filter, type 1, 632 Hz, gain 0, Q 7070 and off were written on both channels, as by the web tool. Which of the ten values the device needs, and whether their order matters, was not tested.
- **How to tell that step 3 was accepted:** `1112` and `1204` came before the active state, without `1206`, in all 14 accepted starts of the test program. At each of its 17 recorded ends, `1206` came before `1112`. A state that is only repeated does not show it.
- **After step 3 the preview runs until it is ended.** One ran for about 43 s, the last 38 s of them without a new value. The heartbeat `7134` is not needed. No longer time was tested.
- **More values can follow at any time.** Groups of five values, one group every 100, 50 or 25 ms, were all reported in order (20 of 20 groups each). The state could be read in about 20 ms after them.
- **The values do not reach the stored profile.** It was the same over USB and Bluetooth after the end, and over Bluetooth also during a preview, after 60 more groups. So `1120` and the Bluetooth command `334` return the stored values, not those of the preview.
- **A value that is only [held](#editing-a-profile)** when the end is written is discarded. The on value of the stored profile did not apply it later (once).
- **If PEQ is off,** the start switches it on, and the end switches it off again (once).

#### What ends a preview

| Action | Preview |
| --- | --- |
| Reading the profile over Bluetooth (`334`), a status request (`710c`) | Continues |
| Request for all profiles (`1120`) | Continues (2 of 2) |
| The program closes the interface and opens it again | **Continues.** So a preview can outlive the program that started it |
| PEQ off, or PEQ on while it is already on | Ends |
| Another slot, or the same slot again, over USB. The same slot again over Bluetooth | Ends |
| Standby | Ends. The state can be read in standby and after waking, with `active` 0 |
| The knob, a change of the volume, mute | Continues ([through the integration](verification.md#peq-preview-of-the-integration-269)) |

Each end is reported with `7137`. **The report comes later than the action:** 86 ms after PEQ off, 142 ms after another slot, and 2.7 s after the command for standby. A value that is sent in between could reach the stored profile (**inferred**).

**Not tested:** whether a preview goes on while the cable is out, a power cut, a change of the USB mode, input or output, scenes, new and renamed profiles, the remote control during a preview, a preview of a second program, `source` 1, and how a preview sounds, because nothing was connected to listen with.

## Input level

While a program writes the heartbeat `7134` = 1 every 5 s, the device sends the level of the music, about 48 groups of 10 reports a second (verified (hardware)). It stops by itself within 12 s after the last heartbeat, and without one it sends none.

| Register | Count | Contents | Evidence |
| --- | ---: | --- | --- |
| `7130`, number 0 | 2 | Right channel in the high half, left channel in the low half, in dB with a sign | Verified (hardware): a tone of -30 dBFS on the left and -50 dBFS on the right gave `ffce ffe2` |
| `7130`, number 1 | 2 | Unknown | |
| `7131` | 8 | 32 bytes, of which the first 30 are the bands in dB with a sign, low byte first | Inferred: the high half of the last report is always 0 |

## Media keys

Interface 3 is a small media keyboard. Its descriptor has exactly three keys (**verified (hardware)**, 27 December 2026, V2.63, USB input). Remote buttons A and B were set to these functions and pressed over Bluetooth with commands `384` and `386`. The computer then received the key, and `00` for its release. Both buttons gave the same keys:

| Function of the button | Key | Usage | Report |
| ---: | --- | --- | --- |
| 13 | Play/pause | `CD` | `01` (bit 0) |
| 14 | Previous track | `B6` | `04` (bit 2) |
| 15 | Next track | `B5` | `02` (bit 1) |

VLC on a Linux computer reacted to all three keys. With the OPT input selected, the device accepted all commands but sent no key. Not tested: COAX and Bluetooth audio. Details: [#270](https://github.com/RoniSeppala/ha-topping-control/issues/270).

## Together with Bluetooth and audio

- Reading over USB and Bluetooth worked at the same time.
- **A status request over USB also causes a message over Bluetooth:** about 0.15 s after `710c`, the device sent command `336` (PEQ on or off) there, 12 of 12 times (recorded, V2.63). Before v1.3.0, this could refuse a change over Bluetooth and interrupt the connection for about 11 s. Since [#308](https://github.com/RoniSeppala/ha-topping-control/pull/308), the integration ignores the message if it repeats the known value, and the connection stays (**verified (simulated)**). If it does not know whether the PEQ is on, as always in fresh mode, it can still refuse a change before the write, and the result of one that was just written is uncertain.
- During three requests, 25 s of silence played at 48 kHz. The audio stream was not restarted (same `trigger_time` in Linux), and no setting changed. Whether anything can be heard was not tested.

## Fixture

[dx5_ii_usb_evidence.json](../tests/unit/fixtures/dx5_ii_usb_evidence.json) contains the request, the complete reply without Bluetooth, five reports of changes, and a Bluetooth status, which is therefore from another moment. The volume in the changes is the same as in the status. [Its test](../tests/unit/test_usb_evidence.py) checks the checksums, that the reply is complete, the values against the Bluetooth status, and that there is no serial number.

[dx5_ii_usb_write_evidence.json](../tests/unit/fixtures/dx5_ii_usb_write_evidence.json) contains 179 changes as they were sent, each with the reports that followed and their time in ms, a complete status, and some reports of the input level. Volume memory 0 and 1 were tested too, but are not in the recording. The tests of the decoder and of the connection compare what they send with these frames, and replay the reports.

Before you add a recording:

- **Set the value of all records of register `7133` to zero and calculate their checksums again.** The old checksums would still give hints about the number.
- Leave out the USB descriptor, and the serial number that the operating system shows for the device.
- Check the device name. Use times from the start of the recording, not the time of day.
