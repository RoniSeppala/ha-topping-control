# TOPPING DX5 II settings over USB

Use this when: working on USB support ([#234](https://github.com/RoniSeppala/ha-topping-control/issues/234), [#276](https://github.com/RoniSeppala/ha-topping-control/issues/276)). This page records what reading and changing the settings of one DX5 II over USB showed. How the integration uses it is in [usb-connection.md](usb-connection.md). Evidence labels: **verified (hardware)**, **verified (simulated)**, **recorded**, **inferred**, **unknown**.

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
| `7132`, `7138` | 1 each | Were 1. Meaning not tested |
| `7133` | 12 | **Serial number of the DAC.** toppingctl calls it `UsbSerial` |

## Changes that the device reports

While the interface is open, the device reports changes without a request, in the same format. Changes that were made over Bluetooth arrived about 0.05 to 0.6 s after the Bluetooth command was sent, at about the time of the Bluetooth reply. This was seen for mute (`7103`) and display brightness (`710a`). A volume report (`7102`) also arrived, after a volume command that ended the mute but had the same value as before, 180. Different volume values were seen only among the old changes below. The time was not measured for other settings.

**After the interface is opened, old changes arrive first.** The first opening gave about 530 reports of changes that had been made over Bluetooth in the minutes before. Never take the first reports for the present state. Only a request gives that.

These old changes came from 34 registers. The names are those of toppingctl's [list of commands](https://github.com/gjcourt/toppingctl/blob/main/vendor_commands.py), and most of them were not checked one by one:

- **Reported with more than one value:** power (`7101`), volume (`7102`), mute (`7103`), input (`7104`), output (`7105`), display brightness (`710a`), line mode (`710e`), sampling (`710f`), headphone gain (`7117`), input mode (`711a`), enabled inputs and outputs (`711b`, `711c`), volume memory (`7121`), function of remote button B (`7124`), enabled PEQ slots, PCM filters and crossfeed presets (`713f`, `7140`, `7141`), and record 1 of register `1114`, which that list does not name.
- **Reported with one value only:** `7109`, `7111`, `7112`, `7113`, `7114`, `711f`, `712a`, `712b`, `712c`, `712d`, `7132`, `713a`, `713b`, `713c`, `713d` and `713e`. So a report does not mean that the value is different from before.

## Changing a setting

**Verified (hardware)**, 27 December 2026, V2.63, muted at -90 dB unless the test needed something else. Each change was read back over USB and, independently, over Bluetooth. The sent frames and the reports after them are in [a fixture](#fixture).

A change has the form of a report, with opcode `20`, count 1, number 1, the register and the new value. The checksum is 0. For example, a volume of 182 (-91 dB) is `22 33 20 01 01 71 02 00 00 00 b6 00 00 66 77 00`. **Only `7101` (power) is different:** it needs number 0 and a real checksum.

The numbers are those of the [Bluetooth commands](control-protocol.md). The integration writes only these registers:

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
| `7115` | `power_trigger` | 0, 2. Not 1 (12 V) |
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
| `7135`, `7136` | Save the present settings as scene C1 or C2 | 1 |
| `713a` | `dim_screen_timeout` | 0, 10, 30, 60 |
| `713b` | `dim_screen_type` | 0, 1 |
| `713c` | `trigger_out` | 0, 1 |
| `713e` | `remote_mute` | 0, 1 |
| `713f` | `peq_options` | Samples: 1023, 2047 |
| `7140` | `pcm_options` | Samples: 127, 255 |
| `7141` | `crossfeed_options` | Samples: 63, 127 |

**Not proven:** `7109` (USB mode) was never written, and `7106` (Bluetooth audio) only with the value that it had. aptX (`7107`), the line mode (`710e`) and 12 V for the trigger (`7115` = 1) were not written either. These four settings cannot be changed over USB yet, and nor can that value.

### What the device reports after a change

**The only reply is a report of the register with its new value.** It has no reference to the change that caused it. A setting that already has the value is normally reported too. 12 changes of one register without a pause were all reported in the right order.

| Register | Time until the report |
| --- | --- |
| Most | 11 to 14 ms |
| `7122` | 20 ms |
| `7105`, `7113` | 55 to 58 ms |
| `7102`, `7104` | 104 to 168 ms |
| `7114` | 180 to 211 ms |
| `7111`, `7112` | 400 to 440 ms, after about 20 other registers |
| `7101` = 0 | 760 ms |
| `7101` = 1 | 2.2 s, and the last related report after up to 3.9 s |

- **Some changes have no report of their own:** `712b` with 0, 1 or the value that it already has, saving a scene (`7135`, `7136`), and the buttons (`7125`, `7126`). A button reports only what it changes. So a missing report is no failure there, and only a full status shows the result. A saved scene is confirmed only by a later recall.
- **A volume change ends the mute**, as over Bluetooth. The device reports `7103` = 0 after 11 ms, and **the new volume only about 0.15 s later**. Changes of the input, output, gain and step, and recalls, do not end the mute.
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
| `7122` | `1206`, `1204`, `7132` |
| `712b` = 2, `712d` | `712c`, `712d` |

### In other situations

- **After a power cut**, the DAC answers completely over USB. Over Bluetooth it stays silent until the TOPPING app has connected once.
- **In standby**, the DAC answers a request for the status.
- **Both connections at the same time:** each one shows a change that was made over the other. A turn of the knob arrived over USB about 0.2 s earlier than over Bluetooth.
- **Cable:** when it is pulled out, reading the open device fails at once. After it is back, a complete status was there 0.3 s after the device could be opened again.
- **Audio:** changes of brightness, volume, mute or filter did not restart a playing stream.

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
- During three requests, 25 s of silence played at 48 kHz. The audio stream was not restarted (same `trigger_time` in Linux), and no setting changed. Whether anything can be heard was not tested.

## Fixture

[dx5_ii_usb_evidence.json](../tests/unit/fixtures/dx5_ii_usb_evidence.json) contains the request, the complete reply without Bluetooth, five reports of changes, and a Bluetooth status, which is therefore from another moment. The volume in the changes is the same as in the status. [Its test](../tests/unit/test_usb_evidence.py) checks the checksums, that the reply is complete, the values against the Bluetooth status, and that there is no serial number.

[dx5_ii_usb_write_evidence.json](../tests/unit/fixtures/dx5_ii_usb_write_evidence.json) contains 179 changes as they were sent, each with the reports that followed and their time in ms, a complete status, and some reports of the input level. Volume memory 0 and 1 were tested too, but are not in the recording. The tests of the decoder and of the connection compare what they send with these frames, and replay the reports.

Before you add a recording:

- **Set the value of all records of register `7133` to zero and calculate their checksums again.** The old checksums would still give hints about the number.
- Leave out the USB descriptor, and the serial number that the operating system shows for the device.
- Check the device name. Use times from the start of the recording, not the time of day.
