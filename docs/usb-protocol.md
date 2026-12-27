# TOPPING DX5 II settings over USB

Use this when: working on USB support ([#234](https://github.com/RoniSeppala/ha-topping-control/issues/234)). The integration does not use USB. This page records what reading the settings of one DX5 II over USB showed. **Nothing was written to a setting over USB.** Evidence labels: **verified (hardware)**, **verified (simulated)**, **recorded**, **inferred**, **unknown**.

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
| Values | The same as over Bluetooth, except for [two fields](#records-of-register-710c) | Verified (hardware) in one state of the device |
| Changes | The device reports them by itself | Verified (hardware) for mute and display brightness. For volume, only [with the same value](#changes-that-the-device-reports) |
| First reports after opening | Can be old changes, not the present state | Verified (hardware) |
| Changing a setting | Not tested | Unknown |

## Evidence and scope

The test was on 27 December 2026 with one DX5 II, firmware V2.63, on Linux 7.3 through `hidraw`. The audio interface was on the same cable. One request was sent, and only this one.

The request and the names of the fields come from [toppingctl](https://github.com/gjcourt/toppingctl) (Apache-2.0), which reports the protocol confirmed on a DX5 II with firmware 2.39. No code was copied.

**Not tested:** any write, standby, other firmware or models, other operating systems, access from Home Assistant in any type of installation, and more than about a minute.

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
| 13 | `headphone_gain` | 28 | `input_option` | 43 | Not `convolution`, see below |
| 14 | `display_mode` | 29 | `spdif_select` | 44 | Not `simple`, see below |
| 15 | `theme` | 30 | `input_options` | 45 | `xmos_version` |
| 16 | `power_trigger` | 31 | `output_options` | 46 | `mcu_version` |
| 17 | `balance` | 32 | `step` | 47 | `bt_version` |
| 18 | `filter` | 33 | `polarity` | 48 | `dim_screen_timeout` |
| 19 | `mode` | 34 | `volume_memory_mode` | 49 | `dim_screen_type` |
| 20 | `audio_bt_enable` | 35 | `peq_memory_mode` | 50 | `trigger_out` |
| 21 | `aptx_enable` | 36 | `crossfeed_memory_mode` | 51 | `multifunction_double_key` |

- **42 of the 44 numbers were equal to the Bluetooth status of the same moment** (verified (hardware)). Many of them are 0 or 1, so equal values alone do not prove each name. The names of toppingctl and the same order support them.
- **Records 43 and 44 are probably other settings.** They were 1 over USB, while `convolution` and `simple` were 0 over Bluetooth. toppingctl calls these records option masks, and has the registers `712c` and `712d` for the two choices. Those registers reported 0, as over Bluetooth, among the [old changes](#changes-that-the-device-reports). So the records are probably bit masks of the enabled choices (inferred, only one value seen). The reply to the request did not contain `712c` and `712d`.
- **The device name** is text with 4 characters in each record, the last character first, and zeros at the end.

### Other registers in the reply

| Register | Records | Contents |
| --- | ---: | --- |
| `713e` | 1 | Was 0. Probably `remote_mute` (inferred from the name in toppingctl) |
| `713f`, `7140`, `7141` | 1 each | The values of `peq_options`, `pcm_options` and `crossfeed_options` (verified (hardware)) |
| `7132`, `7138` | 1 each | Were 1. Meaning not tested |
| `7133` | 12 | **Serial number of the DAC.** toppingctl calls it `UsbSerial` |

## Changes that the device reports

While the interface is open, the device reports changes without a request, in the same format. Changes that were made over Bluetooth arrived about 0.05 to 0.6 s after the Bluetooth command was sent, at about the time of the Bluetooth reply. This was seen for mute (`7103`) and display brightness (`710a`). A volume report (`7102`) also arrived, after a volume command that ended the mute but had the same value as before, 180. Different volume values were seen only among the old changes below. The time was not measured for other settings.

**After the interface is opened, old changes arrive first.** The first opening gave about 530 reports of changes that had been made over Bluetooth in the minutes before. Never take the first reports for the present state. Only a request gives that.

These old changes came from 34 registers. The names are those of toppingctl's [list of commands](https://github.com/gjcourt/toppingctl/blob/main/vendor_commands.py), and most of them were not checked one by one:

- **Reported with more than one value:** power (`7101`), volume (`7102`), mute (`7103`), input (`7104`), output (`7105`), display brightness (`710a`), line mode (`710e`), sampling (`710f`), headphone gain (`7117`), input mode (`711a`), enabled inputs and outputs (`711b`, `711c`), volume memory (`7121`), function of remote button B (`7124`), enabled PEQ slots, PCM filters and crossfeed presets (`713f`, `7140`, `7141`), and record 1 of register `1114`, which that list does not name.
- **Reported with one value only:** `7109`, `7111`, `7112`, `7113`, `7114`, `711f`, `712a`, `712b`, `712c`, `712d`, `7132`, `713a`, `713b`, `713c`, `713d` and `713e`. So a report does not mean that the value is different from before.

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

Before you add a recording:

- **Set the value of all records of register `7133` to zero and calculate their checksums again.** The old checksums would still give hints about the number.
- Leave out the USB descriptor, and the serial number that the operating system shows for the device.
- Check the device name. Use times from the start of the recording, not the time of day.
