# Using TOPPING Control

The full reference for options, entities, volume limits and troubleshooting. Start with the [README](../README.md) for installation and setup. The DX5 II is the only supported device so far, and everything here is based on one with firmware V2.63.

- [Options](#options), [connection modes](#connection-modes) and the [connection over USB](#connection-over-usb)
- [Move from TOPPING BLE](#move-from-topping-ble), the old name of this integration
- [Entities](#entities): [status](#status), [controls](#controls), [values in automations](#values-in-automations), [diagnostics](#diagnostic-sensors)
- [Media control](#media-control): play/pause, next and previous track, and [where it works](#where-media-control-works)
- [Device control](#device-control): [volume limits](#maximum-volume-limits), [changes that can recall a louder level](#changes-that-can-recall-a-louder-level), [rules for single controls](#rules-for-single-controls)
- [Dashboard card](#dashboard-card)
- [Troubleshooting](#troubleshooting), [diagnostics download](#diagnostics-download) and [debug log](#diagnostic-logging)
- [For dashboards and templates](#what-dashboards-can-rely-on)

## Options

Open **Settings > Devices & services > TOPPING Control** and select the options of the entry. Changing an option reloads the integration. It sends no setting to the device.

| Option | Default | Meaning |
| --- | --- | --- |
| Monitoring enabled | On | Off releases the connection, for example to use the TOPPING app. All entities are then unavailable |
| Connection | Automatic | Only if the entry has both Bluetooth and [USB](#connection-over-usb). **Automatic** prefers USB and uses Bluetooth while USB is not available. **Only Bluetooth** and **Only USB** never use the other one |
| Connection mode | Persistent connection | See [connection modes](#connection-modes). Not shown for an entry that has only USB, which always stays connected |
| Polling interval | 60 seconds | How often the full status is read: every 15, 30 or 60 seconds |
| Device control | Off | Makes the [control entities](#controls) available |
| Allow changes that can recall a louder level | Only while muted | See [changes that can recall a louder level](#changes-that-can-recall-a-louder-level) |
| Maximum for each output, and for high headphone gain | −50 dB | See [volume limits](#maximum-volume-limits) |
| Maximum PEQ boost (dB) | 0 dB | 0 to 24 dB in steps of 0.5. An empty field means 0 dB. How much boost a [change of the PEQ filters or preamp](#change-the-peq) from Home Assistant may cause |
| Media control | Off | Adds buttons for play/pause, next and previous track, which work only with the USB input. See [media control](#media-control) |

## Move from TOPPING BLE

Up to v0.10.0, this integration was called TOPPING BLE. Home Assistant treats TOPPING Control as a different integration, so it needs a new setup once. Your options are not carried over. **Do the steps in this order.** Otherwise both integrations can control the same DAC, each with its own volume limits.

1. **Write down your options**, above all the volume limits: **Settings > Devices & services > TOPPING BLE**. If you changed names of entities, write them down too.
2. **Delete the TOPPING BLE entry** there, in its menu.
3. **Install v0.11.0 or newer** in the Marketplace. The repository is the same, only its name changed. If the Marketplace offers only v0.8.1, include pre-releases as in the [README](../README.md#with-the-marketplace).
4. **Delete the folder `custom_components/topping_ble`** in your Home Assistant configuration, if it is still there. Then restart Home Assistant.
5. **Set up TOPPING Control** as in the [README](../README.md#setup), and choose your options again. Device control is off until you turn it on.
6. **Change your dashboards:** replace `custom:topping-ble-` with `custom:topping-control-` in the type of each card, or add the cards again. Select the device again in each card. Some cards also have [another name](#cards-from-before-v100) now.
7. **Check your automations and scripts:** actions such as `topping_ble.set_peq_filter` now start with `topping_control.`. Where you selected a device instead of an entity, select it again. From v0.8.1 or older, some [values in automations](#values-in-automations) have changed as well.

The entity IDs are normally the same as before, because they come from the name of the device. If an ID ends with `_2`, the old entry still exists.

To go back, delete the TOPPING Control entry, install v0.8.1 and set up TOPPING BLE again.

## Connection modes

| | Fresh connection | Persistent connection |
| --- | --- | --- |
| How it works | Connects for every status read and every change, then disconnects | Stays connected |
| Changes made on the device | Appear at the next status read | Most appear at once |
| Speed of a change from Home Assistant | A few seconds. More with a slow connection. If the DAC cannot be reached in time, nothing is sent | About a second |
| Between status reads | The Bluetooth connection is free for the TOPPING app | One connection slot of the proxy or adapter is always in use, and the TOPPING app may not be able to connect |
| Button on the device page | **Retrieve status** reads the status now | **Reconnect** closes the connection and opens a new one |

New installations start with **Persistent connection**, which is the better choice if you control the device from Home Assistant. Choose **Fresh connection** if you mostly want to see its status, also use the TOPPING app, or need the connection slot for other devices. Installations from before v0.7.0 keep their mode, which was **Fresh connection** unless you changed it.

After a lost connection, the integration tries again by itself, first after a few seconds and later at most every 5 minutes. In fresh mode the first retry comes after a minute. The entities are unavailable until a full status has been read. The integration never repeats a change by itself.

### Direct Bluetooth adapter

Since v0.8.0 the integration also works with a Bluetooth adapter connected directly to Home Assistant on Linux. We could test it only with two adapters, [one inside WSL on Windows](verification.md#local-adapter-session-v080) and [one in Linux without a virtual machine](verification.md#native-linux-session-v090), and not with Home Assistant OS, a Raspberry Pi or a proxy at the same time. An ESPHome Bluetooth proxy has been tested much more.

- **In a container**, Home Assistant needs the permissions `NET_ADMIN` and `NET_RAW`. Without them the setup is likely to fail, and the log and **Settings > System > Repairs** say why. If you use an ESPHome proxy instead and keep the adapter, ignore that message. See the [instructions for Bluetooth](https://www.home-assistant.io/integrations/bluetooth/).
- **Prefer the persistent connection.** In fresh mode a change took 10 to 29 seconds in our test, because every change needs a new connection. In persistent mode it took up to about 6 seconds.
- **After a restart of the Bluetooth service**, it took almost two minutes until the DAC was connected again.
- **After a Home Assistant update**, check that the DAC still connects. The integration uses a part of Home Assistant's Bluetooth library that can change without notice. ESPHome proxies are not affected.

**Please [fill in this short form](https://github.com/RoniSeppala/ha-topping-control/issues/new?template=direct-adapter.yml) and tell us how it went, also if everything works.** If something does not work, attach the [diagnostics download](#diagnostics-download) and the [log](#diagnostic-logging). Issues are public, so remove Bluetooth addresses, network details and credentials first.

## Connection over USB

Home Assistant can also reach the DX5 II with a USB cable between the DAC and the computer that runs Home Assistant. It can use USB alone, or USB and Bluetooth for the same DAC. If you do not add USB, nothing changes, and the integration never looks for a DAC on USB.

The connection over USB was tested with a real DX5 II (V2.63) in a test installation of Home Assistant on Linux, in a container, but not yet in everyday use and not on Home Assistant OS.

- **After a power cut**, the DAC answers over USB at once. Over Bluetooth it does not answer [until the TOPPING app has connected to it once](#after-the-dac-was-without-power).
- **The cable must lead to the computer that runs Home Assistant.** If the DAC plays music from another computer, its USB port is already in use there, and only Bluetooth is possible.

### Set up USB

**A DAC that is not in Home Assistant yet:**

1. Connect the DAC to the computer that runs Home Assistant, and turn it on. No other DX5 II may be connected to that computer.
2. Open **Settings > Devices & services**, select **Add integration**, search for **TOPPING Control** and select **USB**.

**A DAC that is already in Home Assistant:** do not add it again. Two entries for one DAC would each have their own volume limits. Home Assistant cannot see whether a DAC on the new connection is the one that you already have, so it warns you about this when you add a DAC or when it discovers one. If it is the same DAC, close that dialog, and add the other connection like this:

1. Open **Settings > Devices & services > TOPPING Control**, open the menu of the entry and select **Reconfigure**.
2. Confirm that it is the same DAC. Home Assistant reads all settings over both connections, and adds the new one only if they are equal. This cannot tell two DACs with exactly the same settings apart, so check it yourself.
3. The option **Connection** is now set to **Automatic**. This needs the **Persistent connection** [mode](#connection-modes). With **Fresh connection**, Home Assistant keeps using only Bluetooth.

Entities, history, volume limits and the other options stay as they are. **Reconfigure** also removes the added connection again. The connection with which the entry was created cannot be removed. To get rid of that one, delete the entry and set the DAC up again.

If the DAC already has two entries, Home Assistant does not combine them. Write down the options of the one you do not want to keep, delete it, and then add its connection to the other one.

### If a connection is lost

The sensor **Connection in use** shows which connection is used now. With **Automatic**, this happens if you pull out the USB cable:

- The entities are unavailable for a moment, until Home Assistant has read the full status over Bluetooth.
- A change that was running may or may not have been made, so check its value. Waiting changes are dropped. Nothing is sent again over the other connection.
- When the cable is back, Home Assistant returns to USB after about a minute, and only while no change is running.

It works the same way if Bluetooth is in use and gets lost while the DAC is on USB. With **Only USB**, or without Bluetooth, the entities stay unavailable until the DAC is back.

### Access to the USB connection

Home Assistant may need permission to use the DAC. If it is missing, the setup says so, or a message appears under **Settings > System > Repairs**. That message disappears when the access works, or when the DAC is no longer connected over USB.

**None of these ways has been tested in a real installation yet.** They follow the documentation of each system.

| Where Home Assistant runs | What to do |
| --- | --- |
| Home Assistant OS | Probably nothing. If access is missing, please [report it](https://github.com/RoniSeppala/ha-topping-control/issues/new) |
| Home Assistant OS in a virtual machine | Pass the USB device of the DAC through to the virtual machine. The computer itself can then probably not play music through the DAC |
| Container on Linux | See [below](#container-or-your-own-linux-installation). Docker Desktop on Windows and macOS cannot do this |
| Your own installation on Linux | See [below](#container-or-your-own-linux-installation) |

#### Container or your own Linux installation

Linux shows the control interface of the DAC as `/dev/hidraw` with a number. The number can change whenever the DAC is connected again.

- **Container:** the [installation guide](https://www.home-assistant.io/installation/linux/) of Home Assistant starts the container with `--privileged`, which includes the devices of the computer. The container may see a DAC that was connected later only after it has been started again. Mounting `/dev` as well, with `-v /dev:/dev`, should avoid that. A single `--device` stops working when the number changes.
- **Without a container:** the device belongs to root. Give the group of the user that runs Home Assistant access with a udev rule, for example in `/etc/udev/rules.d/70-topping-dx5-ii.rules`. Replace `homeassistant` with the name of that group:

    ```text
    SUBSYSTEM=="hidraw", ATTRS{idVendor}=="152a", ATTRS{idProduct}=="8750", GROUP="homeassistant", MODE="0660"
    ```

    Then run `sudo udevadm control --reload` and connect the DAC again. Other devices with a chip of the same manufacturer can have the same numbers, and the rule then also applies to them.

## Entities

The integration creates one device with all entities. Home Assistant shows them as **TOPPING DX5 II** followed by the names below. Names such as HPA BAL and LO SE are the ones the device uses: HPA is a headphone output, LO is a line output, SE is single-ended and BAL is balanced.

### Status

These entities show only what the device has reported.

| Entity | Example | Meaning |
| --- | --- | --- |
| Power, Mute | On, Off | |
| Volume | −73.5 dB | |
| Input, Output | USB, HPA BAL | |
| Headphone gain | Low | Low or High |
| Volume step | 0.5 dB | 0.5 dB or 1 dB |
| Volume memory | Follow output | Whether the device keeps one volume for each input or output: Follow input, Follow output or Disabled |
| Output mode | PRE | PRE has adjustable volume, DAC plays at a fixed full level on the line outputs |
| Enabled inputs, Enabled outputs | USB, OPT | The inputs and outputs that the device offers |
| Enabled PCM filters, Enabled PEQ slots, Enabled crossfeed presets | F-1, F-3 | The choices that the knob and the remote switch between. None if no slot or preset is enabled. To change them, see [enabled choices](#enabled-choices) |
| Sampling rate | 48.0 kHz | PCM rates from 44.1 to 384 kHz. It keeps the last rate after playback stops, so it does not show that music is playing. It is unknown in standby, without a signal, for DSD and above 384 kHz |
| PEQ maximum boost | 6.5 dB | The most that the active PEQ slot can add at any frequency, see [PEQ slot and filters](#peq-slot-and-filters) |
| Control state | Available | Whether the device can be controlled, and why not, see [control state](#control-state) |
| Connection in use | Bluetooth | Bluetooth or USB, in automations `bluetooth` and `usb`. See [connection over USB](#connection-over-usb). A diagnostic entity |

A value that the integration does not know is shown as unknown.

### Controls

Controls are unavailable until you turn on **Device control** in the options.

| Entity | Type | What it does |
| --- | --- | --- |
| Power control | Switch | On wakes the device, off puts it in standby |
| Mute control | Switch | On mutes, off unmutes |
| Volume control | Number | Sets the level in dB, from −99 dB to your [limit](#maximum-volume-limits) |
| Input control, Output control | Select | Selects one of the inputs or outputs that are enabled on the device |
| PEQ | Switch | Turns the parametric equaliser on or off |
| PEQ slot | Select | Selects a stored slot. It offers the slots that exist on the device, at most EQ1 to EQ10 |
| Crossfeed | Select | Off, C presets or S presets |
| Crossfeed C preset, Crossfeed S preset | Select | C1 or C2, or S1 to S4. Available while Crossfeed is set to those presets |
| Recall scene C1, Recall scene C2 | Button | Recalls a scene stored on the device |
| Press remote button A, Press remote button B | Button | Runs the function assigned to that button of the remote |
| Play/Pause, Next track, Previous track | Button | Controls the player on the computer or streamer at the USB port. Only with the option [Media control](#media-control) |

These are listed under **Configuration** on the device page:

| Entity | Type | What it does |
| --- | --- | --- |
| Headphone gain | Select | Low or high gain |
| Balance | Number | From 9.5 dB to the left (−9.5) to 9.5 dB to the right, in 0.5 dB steps |
| Volume step control | Select | 0.5 or 1 dB |
| Volume memory control, PEQ memory, Crossfeed memory | Select | Follow input, Follow output or Disabled |
| Line out mode | Select | Preamp (adjustable volume) or DAC (fixed full level) |
| Display mode, Display brightness, Display theme, Display language | Select | Page, brightness, colours and language of the display |
| Dim screen delay, Dim screen style | Select | When and how the display dims |
| VU meter display, VU meter reference level | Select | Where the VU meter is shown, and its reference level |
| PCM filter, Polarity | Select | Digital filter and output polarity |
| S/PDIF input, Input switching | Select | The active S/PDIF input, and automatic or manual input switching |
| Bluetooth audio | Select | Off, on or input only |
| USB mode | Select | UAC 1.0 or 2.0 |
| Power trigger, Trigger output | Select | What switches the device on, and what the trigger output follows |
| Remote mute | Select | Whether mute applies to the device or to each input |
| Knob press function, Knob double press function, Remote button A function, Remote button B function | Select | One of 14 functions |
| Remote control, aptX | Switch | The infrared remote and the aptX codec |
| Enabled input, Enabled output | Switches | Which inputs and outputs the device offers. Disabled by default |
| PCM filter range, PEQ range, Crossfeed range | Switches | Which choices the knob and the remote switch between. Disabled by default |

To use an entity that is disabled by default, open it on the device page, select its settings and enable it.

### Values in automations

Home Assistant shows options and states as texts, and translates them. Automations, scripts, scenes, templates and dashboards use fixed values instead, such as `follow_input` for "Follow input". They are the same in every language. To see the values of an entity, open **Settings > Tools > States** and look at its state and the attribute `options`.

**These values changed in v0.9.0.** Before, they were the English texts. Replace them wherever you used them:

| Entities | Old value → new value |
| --- | --- |
| Display brightness | `Low` → `low`<br>`Medium` → `medium`<br>`High` → `high` |
| PCM filter | `F-1: Minimum Phase (Default)` → `f_1`<br>`F-2: Linear Phase Fast Roll-Off Apodizing` → `f_2`<br>`F-3: Linear Phase Fast Roll-Off` → `f_3`<br>`F-4: Linear Phase Fast Roll-Off Low Ripple` → `f_4`<br>`F-5: Linear Phase Slow Roll-Off` → `f_5`<br>`F-6: Minimum Phase Fast Roll-Off` → `f_6`<br>`F-7: Minimum Phase Slow Roll-Off` → `f_7`<br>`F-8: Minimum Phase Slow Roll-Off Low Dispersion` → `f_8` |
| Display mode | `Normal` → `normal`<br>`VU` → `vu`<br>`FFT` → `fft` |
| Display theme | `Aurora` → `aurora`<br>`Orange` → `orange`<br>`Peru` → `peru`<br>`Pea green` → `pea_green`<br>`Dark khaki` → `dark_khaki`<br>`Rosy brown` → `rosy_brown`<br>`Blue` → `blue`<br>`Purple magic` → `purple_magic`<br>`White` → `white` |
| Polarity | `Normal` → `normal`<br>`Inverted` → `inverted` |
| VU meter display | `All on` → `all_on`<br>`Normal page` → `normal_page`<br>`FFT page` → `fft_page`<br>`All off` → `all_off` |
| Dim screen delay | `Never` → `never`<br>`10 Seconds` → `10_seconds`<br>`30 Seconds` → `30_seconds`<br>`60 Seconds` → `60_seconds` |
| Dim screen style | `Show Input Only` → `show_input_only`<br>`Completely Off` → `completely_off` |
| Headphone gain | `Low` → `low`<br>`High` → `high` |
| Crossfeed | `Off` → `off`<br>`C presets` → `c_presets`<br>`S presets` → `s_presets` |
| Crossfeed C preset | `C1: Small Room` → `c1`<br>`C2: Studio` → `c2` |
| Crossfeed S preset | `S1: Improved` → `s1`<br>`S2: bs2b-Default` → `s2`<br>`S3: bs2b-ChuMoy` → `s3`<br>`S4: bs2b-JanMeier` → `s4` |
| Bluetooth audio | `Off` → `off`<br>`On` → `on`<br>`Bluetooth Input Only` → `bluetooth_input_only` |
| Power trigger | `Signal` → `signal`<br>`12V` → `12v`<br>`Off` → `off` |
| Trigger output | `Follow Power` → `follow_power`<br>`Follow Line Out` → `follow_line_out` |
| Display language | `English` → `english`<br>`Simplified Chinese` → `simplified_chinese`<br>`Japanese` → `japanese`<br>`Traditional Chinese` → `traditional_chinese` |
| Input switching | `Auto Detect` → `auto_detect`<br>`Manual Selection` → `manual_selection` |
| Remote mute | `Device Mute` → `device_mute`<br>`Input-based` → `input_based` |
| Knob press function, Knob double press function, Remote button A function, Remote button B function | `Input Select` → `input_select`<br>`Output Select` → `output_select`<br>`Home` → `home`<br>`Brightness` → `brightness`<br>`Dim screen` → `dim_screen`<br>`Mute` → `mute`<br>`PEQ` → `peq`<br>`Power Trigger` → `power_trigger`<br>`PCM Filter` → `pcm_filter`<br>`Gain` → `gain`<br>`Crossfeed` → `crossfeed`<br>`Play/Pause` → `play_pause`<br>`Previous Track` → `previous_track` |
| Volume memory control, PEQ memory, Crossfeed memory, Volume memory | `Follow input` → `follow_input`<br>`Follow output` → `follow_output`<br>`Disabled` → `disabled` |
| Line out mode | `Preamp` → `preamp`<br>`DAC` → `dac` |
| Output mode | `PRE` → `preamp`<br>`DAC` → `dac` |
| aptX enable, Remote enable | `Off` → `off`<br>`On` → `on` |
| Enabled inputs, Enabled outputs, Enabled PCM filters, Enabled PEQ slots, Enabled crossfeed presets | `None` → `none` |

- The diagnostic sensors that show the same settings changed in the same way.
- The functions of the knob and the remote buttons also have the newer value `next_track` for "Next Track". It has no old value.
- Not changed: inputs, outputs, PEQ slots, volume step, USB mode, S/PDIF input, VU meter reference level, **Control state** and the choices of the action **Set enabled choices**. The entity IDs and the options of the integration did not change either.
- An old value in an action is refused with an error that lists the valid ones, and nothing is sent to the device. **A trigger or condition with an old value gives no error, it just never matches.**
- **Save your Home Assistant scenes again if they contain a selector of the DX5 II.** A scene with an old value leaves that setting as it is and applies the rest, for example the volume. Only the log has a warning. The scenes C1 and C2 on the device are not affected.
- **Put `off` and `on` in quotes.** Without them YAML reads them as false and true.

Before v0.9.0:

```yaml
triggers:
    - trigger: state
      entity_id: sensor.topping_dx5_ii_headphone_gain
      to: "High"
actions:
    - action: select.select_option
      target:
          entity_id: select.topping_dx5_ii_crossfeed
      data:
          option: "Off"
```

Since v0.9.0:

```yaml
triggers:
    - trigger: state
      entity_id: sensor.topping_dx5_ii_headphone_gain
      to: "high"
actions:
    - action: select.select_option
      target:
          entity_id: select.topping_dx5_ii_crossfeed
      data:
          option: "off"
```

### Enabled choices

There are two ways to change which inputs, outputs, PCM filters, PEQ slots and crossfeed presets the device offers. Both need **Device control** and follow the [same rules](#rules-for-single-controls):

- The switches in the table above change one choice each.
- The action **Set enabled choices** (`topping_control.set_enabled_choices`) sets all choices of one sensor with a single change. The sensors are enabled by default.

```yaml
action: topping_control.set_enabled_choices
target:
    entity_id: sensor.topping_dx5_ii_enabled_inputs
data:
    choices:
        - USB
        - OPT
```

- `choices` is the complete list. Every other choice of that sensor is disabled.
- Use the names in the `choices` attribute of the sensor. If a name belongs to another sensor, nothing is changed.
- An empty list disables all PEQ slots or crossfeed presets. At least one input, output and PCM filter must stay enabled.
- If the list is already set, nothing is sent.
- The sensor shows the new list when the device has confirmed it.

### Diagnostic sensors

There is a diagnostic sensor for every other value in the device's status, 42 in total, and four more with the numbers behind readable sensors, for example **Volume (raw)**. They are read-only and disabled by default. Installations from before v0.5.0 keep the four raw sensors enabled.

28 of them show the same texts as the TOPPING app, with [fixed values](#values-in-automations) in automations, and have the number in the `code` attribute. A code without a known text is shown as unknown and stays visible in `code`. The other 14, whose names end in "(raw)", show the number as it is.

### PEQ slot and filters

The integration reads the active PEQ slot after connecting and with every status read, while the device is awake.

- **PEQ slot** shows the active slot. **PEQ maximum boost** shows its largest possible boost, and has the [attributes](#attributes-of-the-peq) `slot`, `left` and `right`, with the preamp and the ten filters of each channel. `channels` says whether both channels are edited `together` or are `separate`. `left`, `right`, `channels` and `limits` are not stored in the history.
- The attribute `names` has the names of the profiles on the device, for example `EQ1: Timeless II`. The options of **PEQ slot** are always numbers such as `EQ1`, so a new name does not break your automations. There are as many as the device has profiles, and `EQ1` to `EQ7` while that is not known.
- The boost is the slot gain, plus the gain of every enabled filter that boosts, plus the overshoot of steep shelf, low-pass and high-pass filters, for the louder channel. A slot gain that is off counts only if it is positive. Filters rarely add up at one frequency, so **the real boost is usually lower**. The value does not depend on whether PEQ is on.
- The known filter types are peaking, low-pass, high-pass, low shelf and high shelf. With another type the boost is unknown.
- **The device does not tell whether PEQ is on or off when asked.** The **PEQ** switch is therefore unknown after connecting until the device reports it, which it does after a change in persistent mode. In fresh mode it stays unknown. While it is unknown, Home Assistant shows separate on and off buttons (lightning bolts), and both work. Over USB, the device tells it with every status.
- **Over USB, reading the profiles locks the PEQ page of the TOPPING app** ("Controlled by computer"). See [below](#if-the-topping-app-locks-its-peq-page).
- If you delete a profile in the TOPPING app, the later ones move up. A profile can then have another slot number, also in your automations.
- Slots without a name are left out of `names`. The attribute is missing if the device sent no names that can be used. A name that you change in the TOPPING app should appear after the next read. This has not been tested with a real device. Names are cut after 64 characters, and characters that cannot be shown or that change the direction of the text are removed.
- Your profile names are not stored in the history, and the integration does not write them to its log messages or to the diagnostics download. Like every attribute, they are visible to the users of your Home Assistant and to integrations that export states. The debug log of Home Assistant itself (`homeassistant.core`) also contains the attributes of all entities.
- If the device does not answer, the slot and boost are unknown until a later read succeeds. After three failures in a row the integration stops asking until it is reloaded, and removes `names`, because they could be outdated. The rest of the monitoring continues.

### If the TOPPING app locks its PEQ page

While Home Assistant uses USB, the PEQ page of the TOPPING app can show "Controlled by computer" and be locked. The device does this after the profiles were read over USB. Home Assistant reads them after connecting, with every status read (every 60 seconds by default) while the DAC is awake, and around changes of the PEQ. So the lock can come back at any time.

To edit the PEQ in the app:

1. Switch off the option **Monitoring enabled**, or disable the entry. Home Assistant then reads nothing, and Bluetooth is free for the app. **Only Bluetooth** also ends the reading over USB, but with a persistent connection [the app may not be able to connect](#connection-modes).
2. Wait a few minutes, then close the app and open it again. In an app that stayed open, the page was still locked after 8.5 minutes. After closing and opening it, it was still locked about 2 minutes after a reading, and usable after about 4 minutes. When exactly the lock ends is unknown.
3. Switch the option on again when you have finished.

The times were measured with a real DX5 II (V2.63). That these options prevent the lock follows from what Home Assistant reads, and was not tested with the app.

### Attributes of the PEQ

`left` and `right` of **PEQ maximum boost** use the names and values of the [actions](#change-the-peq), so you can write back what you read. `slot` is the active slot, for example `EQ1`.

| Attribute | Value |
| --- | --- |
| `preamp` | `enabled` and `gain` in dB, as for `set_peq_preamp` |
| `filters` | A list of ten filters, each with `filter` (1 to 10), `enabled`, `type`, `frequency` in Hz, `gain` in dB and `q`, as for `set_peq_filter` |

- `type` is none if the integration does not know the type, and `gain` of the preamp is none if it cannot be calculated. Leave such a value out when you write.
- The action rounds `q` to two decimals. Its [other rules](#change-the-peq) apply too, for example the limit for the boost, and no gain for a low-pass or high-pass filter.

This script saves filter 3 of the left channel, and writes it back after a minute. If you lowered a filter that boosts in the meantime, the option **Maximum PEQ boost** has to permit the old value again:

```yaml
sequence:
    - variables:
          sensor: sensor.topping_dx5_ii_peq_maximum_boost
          slot: "{{ state_attr(sensor, 'slot') }}"
          saved: "{{ state_attr(sensor, 'left').filters[2] }}"
    - delay: "00:01:00"
    - action: topping_control.set_peq_filter
      target:
          entity_id: "{{ sensor }}"
      data: "{{ dict(saved, slot=slot, channel='left') }}"
```

### Change the PEQ

Two actions change the **active** PEQ slot: `topping_control.set_peq_filter` changes one of its ten filters, and `topping_control.set_peq_preamp` changes the slot gain, which the TOPPING app calls Preamp. Select the sensor **PEQ maximum boost** as the target. They were tested with a real DX5 II in a [test installation](verification.md#final-session-v0100), but not in everyday use yet.

```yaml
action: topping_control.set_peq_filter
target:
    entity_id: sensor.topping_dx5_ii_peq_maximum_boost
data:
    slot: EQ1
    filter: 3
    frequency: 2500
    gain: -3.5
```

| Field | Value |
| --- | --- |
| `filter` | 1 to 10. Required for a filter, and not used for the preamp |
| `slot` | `EQ1` to `EQ10`. The change is refused if another slot is active. Without it, the slot counts that Home Assistant shows |
| `channel` | `both` (default), `left` or `right` |
| `enabled` | On or off |
| `gain` | −12 to 12 dB in steps of 0.1 |
| `type` | `peaking`, `low_pass`, `high_pass`, `low_shelf` or `high_shelf`. Only for a filter |
| `frequency` | 20 to 20,000 Hz. Only for a filter |
| `q` | 0.1 to 15 in steps of 0.01. Only for a filter |

- Give at least one value. What you leave out stays exactly as it is.
- **A new type without a gain sets the gain to 0 dB**, as in the TOPPING app. Low-pass and high-pass filters have no gain.
- `both` is refused while the two channels differ. `left` or `right` always works, and separates the channels. `both` joins them again as soon as they are equal. If the action fails or is cancelled between its two commands, the channels can be separate or joined although the filters have not changed. `channels` shows this after the next reading, and the next change sets it as it needs it. Over USB, `channels` is unknown, because the device does not tell it there, and a change neither separates nor joins the channels.
- **The device stores each change at once**, also without power. There is no undo, so note the old values first.
- **The option Maximum PEQ boost (dB) limits each channel.** With the default of 0 dB you can lower filters, and raise one only as far as the preamp lowers the level. The boost counts as described [above](#peq-slot-and-filters), rounded to 0.1 dB. A change that does not raise the boost of a channel is always accepted, also above the limit. The option does not limit which slot you can select, and does not affect the TOPPING app.
- **A change is meant for the profile that Home Assistant showed when you called the action.** The device moves the later profiles up when you delete one in the TOPPING app, so another profile can get the same number. The change is refused if the name of the slot or the number of slots is different from what was shown. Look at the new values, and call the action again. Three cases cannot be told apart: a profile of the same name, or without a name like the old one, while the number of slots is also the same; names that the integration cannot read, both before and now, while the slot has the same number; and a call that names the slot while Home Assistant has not read any profile yet.
- The action ends when the whole slot has been read back, which takes a few seconds. If the slot is not as expected, you get an error, and Home Assistant shows what it read. Nothing is repeated.
- Several changes of the same filter that wait behind another change are sent as one. If one of the values is refused, all of them are. If one of the calls is cancelled before the first command is sent, none of them is sent. After that, the change is completed.
- The same [rules](#rules-for-single-controls) apply as for the other PEQ controls.

### Add, rename, import and export PEQ profiles

Three actions work with whole profiles. Their target is also the sensor **PEQ maximum boost**. Over USB, they were tested from Home Assistant with a real DX5 II (V2.63) on 28 December 2026: export, rename, and a new profile while the device was sending its profiles. All values were stored. In the same test, selecting a profile, PEQ on and off, changes of filters and the preamp, and refusals also worked. Over Bluetooth, the three actions were tested from Home Assistant with a real DX5 II (V2.63) on 27 December 2026, through a local adapter and an ESPHome proxy. Deleting a profile is possible only in the TOPPING app.

**`topping_control.add_peq_profile`** writes a new profile to the next free slot. Without `text` it is flat: the preamp is 0 dB, and all ten filters are off.

> [!WARNING]
> **The device selects the new profile at once.** If PEQ is on, the sound changes immediately and can become louder, for example because the profile before had a low preamp. Lower the volume first.

```yaml
action: topping_control.add_peq_profile
target:
    entity_id: sensor.topping_dx5_ii_peq_maximum_boost
data:
    name: Studio
    text: |
        Preamp: -6.0 dB
        Filter 1: ON LSC Fc 105 Hz Gain 5.5 dB Q 0.7
        Filter 2: ON PK Fc 2500 Hz Gain -3.5 dB Q 1.41
```

**`topping_control.rename_peq_profile`** gives a profile another name. The slot does not have to be active, and the sound does not change.

```yaml
action: topping_control.rename_peq_profile
target:
    entity_id: sensor.topping_dx5_ii_peq_maximum_boost
data:
    slot: EQ2
    name: Living room
```

**`topping_control.export_peq_profile`** returns the active profile as text. It sends nothing to the device, and also works without **Device control**.

```yaml
action: topping_control.export_peq_profile
target:
    entity_id: sensor.topping_dx5_ii_peq_maximum_boost
response_variable: profile
```

The response has `slot`, `name` and `text` for each entity, for example `profile["sensor.topping_dx5_ii_peq_maximum_boost"].text`.

**The text** has the format of [AutoEq](https://github.com/jaakkopasanen/AutoEq) and [Equalizer APO](https://sourceforge.net/p/equalizerapo/wiki/Configuration%20reference/). Use the file *ParametricEQ.txt* of AutoEq.

| Line | Meaning |
| --- | --- |
| `Preamp: -6.0 dB` | −12 to 12 dB. Without it, the preamp is 0 dB |
| `Filter 1: ON PK Fc 632 Hz Gain -2.5 dB Q 0.71` | The number (1 to 10), `ON` or `OFF`, the type, the frequency (20 to 20,000 Hz), the gain (−12 to 12 dB) and Q (0.1 to 15). Missing filters are off |
| Empty, or beginning with `#` | Ignored |

| Type | Meaning |
| --- | --- |
| `PK` | Peaking |
| `LSC` or `LS`, `HSC` or `HS` | Low shelf, high shelf. Only with Q |
| `LPQ` or `LP`, `HPQ` or `HP` | Low-pass, high-pass. Only with Q, and without a gain |

- **A text is accepted completely or not at all.** A line that is not clear, an eleventh filter, a repeated number, a second preamp or a value out of range refuses it before anything is sent, and the error names the line. No value is changed to fit. Numbers need a decimal point. Gains are rounded to 0.1 dB, frequencies to 1 Hz and Q to 0.0001.
- Shelves without Q, bandwidths and other types are refused, because they would sound different or because their meaning on the device is not known. Equalizer APO takes the frequency of `LSC` and `HSC` as the centre of the slope. That the DX5 II does the same has not been measured.
- The export of the TOPPING app writes peaking filters in the same way. **What the app writes for the other types is not known**, so a text of the app with such filters may be refused.
- The export refuses a profile whose two channels differ, or with a value that the text cannot hold exactly. A preamp that is off is written as 0.0 dB.
- A text has at most 5000 characters.

**Rules and limits**

- **The option Maximum PEQ boost (dB) applies to a new profile**, also while PEQ is off. The boost counts as described [above](#peq-slot-and-filters), which adds up all filters that boost. **Many AutoEq profiles are therefore refused with the default of 0 dB**, although their preamp prevents clipping. Raise the option if you want them.
- Adding also needs a volume limit for the active output, and a volume within it, like turning PEQ on. Renaming needs only **Device control**.
- A name has 1 to 14 characters: Latin letters, also with accents, numbers and common symbols, without a space at the beginning or the end. Other scripts and emoji are refused, because nobody has tried what the device does with them. Over USB, a name must also fit in 15 bytes, where a letter with an accent counts twice. A longer one is refused, and Home Assistant only says that the control is unavailable.
- The device has space for ten profiles. An existing profile is never overwritten: the profiles are read directly before the new one is written. If their number or names are in doubt, nothing is sent.
- **If adding ends with an error, the profile can still be on the device**, and it can be selected and have wrong values. Look at the active slot, and delete the profile in the TOPPING app before you try again.
- Over USB, a change of the PEQ waits while the device sends its profiles, also to another program. If that takes longer than a few seconds, the change is refused with the message that control is unavailable or busy, and nothing is written.
- Renaming is refused if the profiles are not the ones that Home Assistant showed when you called the action.
- Everything is read back and compared, which takes a few seconds. If the connection ends in between, or the result is different, you get an error that says what is known, and nothing is repeated. **Look at the profiles before you try again.** Otherwise you could get the same profile twice.
- **The connection must carry long messages** (an MTU of 263). If it cannot, adding is refused before anything is sent, and everything else still works. The Bluetooth adapter of the computer should be able to do it. Neither that nor an ESPHome proxy has been tested with a real device.

### Save a scene

The action **Save scene** (`topping_control.save_scene`) saves the present settings of the device as scene C1 or C2. It needs **Device control**. There is no button for it, and the cards do not offer it, so that nobody overwrites a scene by accident.

**This overwrites the scene that is stored in the device, and cannot be undone.** Home Assistant cannot show what a scene contains, so note its settings first if you want to keep them.

This automation saves scene C1 when a helper of the type button is pressed:

```yaml
triggers:
    - trigger: state
      entity_id: input_button.save_listening_scene
actions:
    - action: topping_control.save_scene
      target:
          device_id: "{{ device_id('button.topping_dx5_ii_recall_scene_c1') }}"
      data:
          scene: c1
```

- `scene` is `c1` or `c2`. It is required and has no default.
- **Use the device as the target.** An error then tells you if the scene cannot be saved, for example in standby. If the target is only the button of a scene, Home Assistant skips it without an error while that button is unavailable. The button that you choose does not decide which scene is saved. While monitoring is paused, Home Assistant skips the device too.
- A scene stores the volume, input, output, enabled inputs and outputs, volume memory, display brightness and the selected PEQ slot. Other settings were not tested. The device stores what is set at that moment, also if Home Assistant does not show it yet.
- **Mute is not stored.** A scene that you save while the device is muted plays at its stored volume when you recall it while the device is not muted.
- Saving changes no setting and makes nothing louder, so it needs no volume limit. The [rules for louder levels](#changes-that-can-recall-a-louder-level) apply when you recall the scene.
- The device must be awake and in PRE mode, and no other change may be running. Otherwise the action is refused and nothing is sent.
- If the connection breaks at the wrong moment, the error says that the scene may or may not have been overwritten. Nothing is repeated. Save the scene again to be sure.
- The action was tested with a real DX5 II (V2.63) in a test installation of Home Assistant, over Bluetooth and over USB, but not yet in everyday use.

### Control state

**Control state** says why the controls are unavailable. It keeps a value while the device cannot be reached, and is unavailable only while monitoring is turned off.

| State | In automations | Meaning |
| --- | --- | --- |
| Available | `available` | The device can be controlled. A single control can still be unavailable because of its own [rules](#rules-for-single-controls), for example **Volume control** while muted |
| Turned off in the options | `disabled` | **Device control** is off |
| No connection | `no_connection` | The last status read failed |
| Waiting for confirmation | `confirming` | A standby, wake or aptX change is not confirmed yet, or a new USB mode that was set over USB |
| Standby | `standby` | Only **Power control** can be available |
| Untested firmware | `unsupported_firmware` | Control has been tested only with firmware V2.63 and Bluetooth firmware 1.04. With other versions it stays off as a precaution, and it is not known whether it would work. Please [report](https://github.com/RoniSeppala/ha-topping-control/issues/new?template=device.yml) your version |
| Unsupported setting | `unsupported_setting` | Another setting has a value with which control has not been tested. The attribute `detail` has the key of that setting, for example `headphone_gain` |

## Media control

The option **Media control** adds the buttons **Play/Pause**, **Next track** and **Previous track**. They work like the media keys of a keyboard. **The player must run on the computer or streamer that the USB port of the DAC is connected to.** The DAC does not report what is playing, so there are only buttons and no media player entity.

### Where media control works

| Situation | Media buttons |
| --- | --- |
| Input **USB** | **Available** (tested) |
| Input **OPT** | Not available. The DAC sends no key to the computer (tested) |
| Input **COAX** | Not available. Not tested |
| Input **BT** (Bluetooth audio) | Not available. Not tested |
| Standby | Not available |
| Line out mode **DAC** | Not available |
| **Fresh connection** | Not available. The buttons need the [persistent connection](#connection-modes) |
| **Device control** off | Not available |

### How media control works

The DAC has no known command for a media key, but the buttons A and B of its remote control can have a media function. Choose one of them in the option. For each press, Home Assistant gives this button the media function, presses it, and then restores its original function.

- **The original function is kept.** You can still use the button on the remote for it. During a press, usually for less than 2 seconds, that button on the real remote also controls the player.
- **The key usually arrives after about 0.2 seconds** through a local Bluetooth adapter on a new Linux, and after about a second through other Bluetooth connections. Over USB this was not measured. Quick presses are sent one after the other, up to ten at a time. Each further one takes 0.1 to 0.6 seconds. If one could not be sent within 20 seconds, it is dropped.
- **If the button always has a media function anyway,** for example Play/Pause, Home Assistant still assigns it before that key. The last status could be older than a change in the menu of the DAC, and the press would then run another function. Nothing has to be restored afterwards.
- **If the connection is lost during a press,** the function is restored at the next connection, also after a restart of Home Assistant. If you gave the button another function in the meantime, that one stays. If **Device control** is off, nothing is sent until you turn it on again.
- **If you delete the entry while the DAC cannot be reached,** the button can keep the media function. Select its function again on the DAC, in the TOPPING app or with **Remote button A function** or **Remote button B function**.
- **If you change the function of the button on the DAC itself,** wait about a minute before you press a media button. If the DAC does not report the change at once, a press before the next status would bring back the function from before your change. The press itself still sends only the media key.
- **A press is never repeated.** If the DAC did not confirm it, the error says that the player may or may not have received the key.
- **Mute** goes first, and other changes wait until the function is restored. **Press remote button A** and **B** and the scenes are refused during that time. While a change waits, further presses can be refused after ten keys, so that the change gets its turn.
- With the option **Off**, the three buttons are removed.

Tested with one DX5 II over a local Bluetooth adapter, in a test installation of Home Assistant: all three keys with the buttons A and B, quick and mixed presses, and a button that always has Play/Pause. The computer received every key once, and the original function was always restored, also after Home Assistant was killed during a press. VLC on Linux reacted to all three keys. In a later session the keys also worked from a card on a phone. Not tested: other players, an ESPHome proxy, a connection that is lost during a press, and everyday use.

## Device control

- Controls show the requested value at once, with the attribute `pending` until the device confirms it. If a change fails, the control returns to the reported value and Home Assistant shows an error. The status entities always show what the device reported.
- Every change is checked against the status of the device before it is sent, and confirmed afterwards.
- Starting, reloading, reconnecting and pausing never change a setting on the device.
- You can request more changes while one is still running. They are sent one after the other, in the order of your requests. If you change the same setting several times in a row, only the newest value is sent.
- **Mute** goes before every waiting change, and cancels waiting changes that would end it: volume, unmute and wake. **Standby** cancels all other waiting changes.
- If a change fails, the ones behind it are not sent, because they may rely on it. Home Assistant shows an error for each of them.
- **Scenes and remote buttons**, and [saving a scene](#save-a-scene), do not wait. While another change is running they are refused, and while they run every other change except mute is refused. Try again a moment later.
- A change that is running while the entry reloads or stops fails with “Device entry is stopping”. It may already have been sent, so check the value afterwards. Nothing is repeated.
- A request that has not been sent within 10 seconds expires. In fresh mode it has 30 seconds, because connecting takes longer. One that waits for another change is dropped after 30 seconds, or 40 seconds for mute, and 20 seconds later in fresh mode. Nothing is sent afterwards. Mute also cancels an unmute, a wake or a press of a remote button with the function Mute that has not been sent yet. Changes that can recall a louder level have 30 seconds in total, and can leave the device muted if they do not finish.
- Changes can also be made on the device at the same time. If something relevant changed there, a request that could make the sound louder is refused, and you can repeat it after checking the new status.
- If somebody turns the knob while Home Assistant changes the volume, the change can fail with “The device has changed since the request”. Home Assistant then shows the level of the device, stays connected and does not repeat the change.

### Maximum volume limits

The options have a maximum for each physical output, and separate ones for headphones at high gain. Accepted values are −99 to 0 dB in steps of 0.5 dB. New installations start at −50 dB for every output.

- **The limits apply only to changes from Home Assistant**, including automations. They do not affect the knob, the remote or the TOPPING app, and they never turn the device down by themselves.
- **Volume control** offers nothing louder than the limit. If the device is already louder, or no limit is set, the range ends at the present level. If several outputs are active, the strictest limit counts.
- Waking the device, unmuting, changing the input or output, high gain, balance, PEQ and crossfeed also need limits, and the level must be within them. Changes that can recall a louder level follow [their own option](#changes-that-can-recall-a-louder-level) instead, and with the choice **Any time, without protection** the limits do not apply to them.
- Clearing a field removes that limit. Home Assistant can then only lower the volume on that output, and cannot wake or unmute the device. Muting and standby always remain possible with supported firmware and settings.
- If the device is already louder than the limit, a new value must be at or below the limit.
- With 1 dB steps, a limit of −75.5 dB allows −76 dB and quieter.
- A limit applies to the volume that the device displays. **What the active PEQ slot adds does not count**, so with a boosting slot the sound can be louder than the limit suggests. [PEQ maximum boost](#peq-slot-and-filters) shows by how much at most. Set the limits with that in mind. The option **Maximum PEQ boost (dB)** limits only what the [actions for the PEQ](#change-the-peq) can add.
- The **balance** offset counts. With balance at 2 dB and a limit of −50 dB, the loudest accepted volume is −52 dB. In fixed DAC mode, balance must be centred for the required limits of 0 dB.
- The attribute `effective_maximum_db` of **Volume control** shows the loudest level that is accepted now.

### Changes that can recall a louder level

The device stores more than one volume. Some changes recall a stored one, and the device does not say beforehand how loud it is. In our tests, one output change went from −90 dB to −12.5 dB. This applies to:

- **Volume memory control** and **Line out mode**
- **Recall scene C1** and **Recall scene C2**
- **Input control** while volume memory follows the input, and **Output control** while it follows the output. With high gain, both count unless volume memory is disabled
- The first input or output change after DAC mode
- **Press remote button A** or **B**, when its function is Input Select or Output Select

The option **Allow changes that can recall a louder level** decides what happens:

| Choice | Behaviour |
| --- | --- |
| Only while muted (default) | The change is refused unless the device is muted. It stays muted afterwards, and unmuting is only possible within the volume limits |
| Any time, within the volume limits | The integration mutes the device, makes the change, reads the new level, and unmutes only if it is within the limit of every active output. Otherwise the device stays muted, and the error says why |
| Any time, without protection | The change is made as it is. **The volume limits are not checked, and the new level is heard at once** |

- The integration never unmutes a device that was muted before the change, or that you mute during it.
- If a step fails or is interrupted, the device can stay muted. Nothing is repeated. Check the level, then unmute.
- With the middle choice, the present output needs a limit, or the new output for an output change. A scene can select any output, so its limit is checked afterwards.
- While **Input switching** is on Auto Detect, the device changes its input by itself and could then recall a louder level. Two combinations with it are therefore refused: volume memory that follows the input, and volume memory that follows the output at high gain. It does not matter which of the settings you change last. With the choice **Any time, without protection**, only **Volume memory control** can still be changed that way, and scenes are not checked.
- With the middle choice, the device stays muted if a scene ends in one of these combinations. If the device is already in one of them, volume, mute and the settings that end it work as usual, but with the middle choice, an input or output change that can recall a level is refused unless the device is muted.
- With the default choice, a scene that you recall while muted can end in one of these combinations too. Unmuting is then allowed within the volume limits.
- **Turn Auto Detect off before you leave DAC mode.** If it is still on in **Preamp**, an automatic input change could recall a louder level. This is inferred and was not observed. With the middle choice, the device stays muted after such a return to **Preamp**, and the error says so only afterwards.
- After **DAC mode**, the next input or output change recalls another level, even with volume memory disabled and even if you changed the volume in between. Home Assistant only knows this if it saw DAC mode: in persistent mode while connected, in fresh mode if a status was read during it. It forgets it when Home Assistant restarts. In other cases, mute the device before the first input or output change after DAC mode.

### Rules for single controls

Except for **Power control**, all controls need the device to be awake. If a rule is not met, the change is refused and the error says why.

**Volume and power**

- Volume cannot be changed while muted, because the device would unmute itself.
- Waking the device from muted standby also unmutes it. Waking while muted is therefore possible only if the stored volume is within your limits, and not in fixed DAC mode, with high gain or with balance off centre.

**Input and output**

- An output change needs limits for the present and the new output, unless it can [recall a louder level](#changes-that-can-recall-a-louder-level). That option then decides.
- While muted, a change that recalls no other level needs low gain, 0.5 dB steps, centred balance and PRE mode.

**Headphone gain, volume step and balance** are unavailable in DAC mode, and work while muted.

- High gain makes the sound louder at the same volume setting. It needs the limit of every active output, and for headphones the one for high gain, with the present volume within it. Low gain is always accepted. The gain can also be changed while a line output is active, and counts in the limits when you select a headphone output.
- Changing the volume step keeps the level. At a half-decibel level such as −90.5 dB, 1 dB steps are refused; change the volume by 0.5 dB first.
- It is not known whether balance boosts one channel or lowers the other. The offset therefore counts as a possible boost in the limits.
- With balance off centre, input and output changes while muted are refused, except changes that can [recall a louder level](#changes-that-can-recall-a-louder-level).

**PEQ and crossfeed** are unavailable in DAC mode, and work while muted. This includes **PEQ memory** and **Crossfeed memory**, which can recall another slot or preset.

- **Selecting a slot or turning PEQ on or off can change how loud the sound is** at the same volume, and [the limits do not count it](#maximum-volume-limits). Lower the volume before you try a slot for the first time.
- **PEQ slot** offers only the slots that exist. The PEQ range always has EQ1 to EQ10.
- [Changing a filter or the preamp](#change-the-peq) needs a limit for every active output and the present volume within it, like the other PEQ controls. Mute stays as it is.

**Scenes** store most settings, and more than the TOPPING app says: also volume memory and the enabled inputs and outputs. Recalling one takes about five seconds. Mute is not part of a scene, and recalling one does not change it. [Save a scene](#save-a-scene) with an action, on the device or in the app.

**Press remote button A** and **B** follow the rules of the function assigned to the button. If the function was changed on the device and Home Assistant does not show it yet, the press is refused. If it is unknown, the button is unavailable.

**DAC mode** plays at full level on the line outputs, and volume control is unavailable. It can be selected only with USB or OPT as input, LO BAL or LO ALL as output, low gain, 0.5 dB steps and disabled volume memory. Unless changes are allowed without protection, it also needs limits of 0 dB on the line outputs and centred balance. Waking the device or changing the input or output in DAC mode also needs those 0 dB limits. Volume memory, scenes and the remote buttons are unavailable in DAC mode. Returning to **Preamp** recalls the level of that output, which can differ from the level before.

**Display, PCM filter and polarity** change neither the volume nor mute, and need no limits.

**Device setup.** Some of these affect more than the DX5 II:

- **Power trigger** and **Trigger output** can switch connected equipment on or off.
- **USB mode** interrupts USB audio, and the computer detects the device again. If Home Assistant uses USB for the DAC, the controls are unavailable until it has found the device again and read the new mode, which takes up to about 15 seconds. If USB does not come back, Home Assistant uses Bluetooth after about 20 seconds. Then set the other USB mode in Home Assistant, or without Bluetooth in the menu of the device. If **Power trigger** is on Signal, the device goes into standby after about a minute without USB, so wake it first. Keep a copy of your PEQ profiles before you change the USB mode ([Home Assistant can export them](#add-rename-import-and-export-peq-profiles)), because in one test they were back to the factory presets afterwards, for an unknown reason.
- Turning **Remote control** off disables the infrared remote until you turn it on again here, in the app or on the device.
- **aptX** restarts the device's Bluetooth. If Home Assistant uses Bluetooth, the controls are unavailable until a new connection confirms the change. This can take about a minute, and the connection can be lost once more in that time.
- **Input switching** cannot be set to Auto Detect while muted, while volume memory follows the input, while it follows the output at high gain, or directly after DAC mode, because the device could then change to a louder stored volume by itself.
- A function that was assigned to the knob on the device can be one that the integration does not know. The selector then shows unknown, and you can still select any listed function.

**Enabled inputs and outputs, and ranges** need PRE mode, and no limits.

- The choice in use cannot be disabled, because the device would switch to another one at once. Select another one first.
- If the PEQ slot in use is unknown, disabling a PEQ range is refused.
- If a range was changed on the device since the last status, the request is refused, so that it cannot undo that change.

## Dashboard card

The cards are part of the integration and load by themselves. The [README](../README.md#dashboard-card) shows how to add one. There are nine ([pictures](cards.md)). The first five have the volume, and one of them is usually enough. The other four are extra cards to put next to it:

| Card | Type | What it shows |
| --- | --- | --- |
| TOPPING Control small | `custom:topping-control-small-card` | Power, volume, mute, input and output in little space |
| TOPPING Control dial | `custom:topping-control-dial-card` | A large volume dial, with power, mute, input and output |
| TOPPING Control medium | `custom:topping-control-medium-card` | A volume slider, a button for each input and output, and the PEQ with its curve, high gain and crossfeed |
| TOPPING Control large | `custom:topping-control-large-card` | Everything for listening in one column: a volume dial, inputs, outputs, the PEQ with the [editor](#edit-the-peq-filters) of its filters, gain, crossfeed, PCM filter, and the buttons A, B, C1 and C2 |
| TOPPING Control wide | `custom:topping-control-wide-card` | A control panel for a wide section or a whole page: a volume dial, input and output, the PEQ with a large curve and the editor, high gain, crossfeed, the [input level](#input-level), and the buttons A, B, C1 and C2 |
| TOPPING Control PEQ | `custom:topping-control-peq-card` | Extra card: the PEQ with a large curve and an [editor](#edit-the-peq-filters) for the filters of the active slot |
| TOPPING Control input level | `custom:topping-control-level-card` | Extra card: the [level and the spectrum](#input-level) of the input signal, in large |
| TOPPING Control settings | `custom:topping-control-settings-card` | Extra card: the [settings of the device](#settings-of-the-device) in four tabs |
| TOPPING Control buttons | `custom:topping-control-buttons-card` | Extra card: the buttons A, B, C1 and C2 of the remote control |

They have these settings. The visual editor offers all except `tab`, which you add in the code editor:

```yaml
type: custom:topping-control-medium-card
device_id: <filled in by the editor>
name: Desk
peq_names:
    EQ1: HD 650
    EQ2: Speakers
```

| Setting | Required | Meaning |
| --- | --- | --- |
| `device_id` | Yes | The DX5 II to control. The card finds the entities itself, also if you renamed them |
| `name` | No | Another title. Without it, the card shows the name of the device |
| `peq_names` | No | Other names for the PEQ slots, for example EQ1. Only for the medium, large, wide and PEQ cards. Without them, the cards show the names of the profiles on the device. The names stay in the card and are not sent to the device |
| `input_level` | No | Only for the wide and PEQ cards. Whether the card also shows the [input level](#input-level). `true` by default on the wide card, `false` on the PEQ card. With `false`, the card does not ask the device for it |
| `tab` | No | Only for the settings card. The tab that is open first: `input`, `output`, `display` or `advanced` |

How the cards behave:

- **The top is the same on every card with the volume:** the name, a status line and the power button. The extra cards have only a title, so that a page does not repeat the rest. The status line shows the input and the sampling rate, or that the device is in standby or not connected. The sampling rate is the last one that the device reported, also after playback stopped. The bit depth, and whether the signal is PCM or DSD, are not known.
- **Colours:** the choice in use is filled with the main colour of your theme. A function that is on, such as crossfeed, has a light tint of it. Mute and high gain have the warning colour.
- **A change that the device has not confirmed yet** pulses, or is dimmed if your system asks for less motion.
- **Volume:** the slider and the dial send the level when you release them, and the buttons change it by the volume step of the device. Over USB and a local Bluetooth adapter, the volume also [follows while you drag](#volume-while-you-drag). Both end at the highest level that your [limits](#maximum-volume-limits) allow at the moment. A tap on the slider goes straight to that level. The dial of the dial, large and wide cards only turns by its handle, so a tap elsewhere on it changes nothing. If the volume changes elsewhere while you hold the slider or the dial, for example with the knob, it lets go, shows the new level and sends nothing. If no limit applies to the present output, you can only turn the volume down.
- **While the device is muted**, the card shows "Muted" and the volume in small text.
- **Unavailable controls** are dimmed, and the card says why. The reason comes from [Control state](#control-state). The input and output in use stay visible. Other controls that you disabled in Home Assistant are left out.
- **Without a connection to Home Assistant**, the card offers no controls, because the values can be out of date.
- **Numbers** follow the number format in your Home Assistant profile.
- **With the keyboard**, arrow keys change the volume on the slider or dial, and open the lists. Nothing is switched until you choose an option.

#### Volume while you drag

If the DAC is connected over USB, or in persistent mode through a Bluetooth adapter of the computer that runs Home Assistant, the volume follows the slider or dial while you hold it. It changes up to 10 times a second over USB, and about 7 times over Bluetooth:

- **Louder** goes by at most 10 dB a second, and never above your limit. Quieter goes at once. If you drag up faster than that, the volume follows behind. When you let go, it goes to the level that you chose in one step, as after a tap.
- **If somebody turns the knob** or changes the volume in another way meanwhile, the card lets go, shows the new level and sends nothing more. The same happens if the output or the connection changes, or the device is muted.
- **Do not drag while somebody mutes the DAC** with the remote control or at the device. If both happen at almost the same moment, the DAC can end the mute again, as with every change of the volume.
- **A tap, or a swipe that scrolls the page,** changes nothing before you let go. The keyboard also works as before.
- **A Bluetooth adapter** must answer fast enough. This needs Linux 6.11 or newer and the [permissions for the adapter](bluetooth.md#local-adapters-and-bluez), and starts about 10 s after connecting. If the answers become slow, or Home Assistant has not read the status for a while, for example because you disabled polling, the volume changes only when you let go. After such a change, the next drag can follow again if the answers are fast.
- **It stays as before**, with one change when you let go, through an ESPHome proxy, where the DAC [answers too slowly](bluetooth.md#volume-while-a-control-is-dragged), with fresh connections, and if no limit applies to the present output.
- **Automations and the history** see every step, both of **Volume control** and of the sensor **Volume**, as when somebody turns the knob. For an automation that should run once at the end, use the sensor, and let the trigger wait with `for: "00:00:02"`.

What the cards show:

- **Inputs, outputs, PEQ slots, PCM filters and crossfeed presets:** only the ones that are enabled on the device, and always the one in use.
- **PEQ slots** have the name of the profile on the device and the number of the slot, for example "Timeless II (EQ1)". A name in `peq_names` replaces it. A slot without a name shows only its number, and so do all slots while the names are [not known](#peq-slot-and-filters).
- **PEQ curve:** calculated from the filters of the active slot, so it is not a measurement. It is flat while the PEQ is off, and hidden if the slot has a filter that the integration does not know. A second, dashed line appears if left and right differ.
- **PEQ with Off and On side by side:** the device has not yet reported whether the PEQ is on. Choose one of them to set it.
- **High gain** has a warning colour, because headphones are louder with it at the same volume setting.
- **Crossfeed:** one list for both kinds of presets of the device. The switch returns to the kind that was active last.
- **Buttons A and B:** below the letter is the function that is assigned on the device. A press runs it. To change the function, use **Remote button A function** or **Remote button B function**.
- **Buttons C1 and C2:** recall a scene, which takes about five seconds. It takes longer if the integration has to connect first, or mutes the device for the change. Until a press has ended, the card accepts no other one, and Home Assistant refuses every change except mute.
- **When A, B, C1 or C2 cannot be used,** the card says why, for example in DAC mode. Home Assistant can also refuse a press, because it can [recall a louder level](#changes-that-can-recall-a-louder-level). It then shows the reason.
- **The wide card** puts its parts next to each other where it has the room, and below each other where it has not. It fills the section. For a whole page, use a view of the type **Panel**.

### Edit the PEQ filters

The PEQ card has the editor. On the large and wide cards, **Edit filters** opens the same one in a window. It changes the filters of the active slot on the device.

- **Channel:** L+R changes both channels, L or R only one. While the channels differ, L+R cannot be chosen. This choice sends nothing.
- **Filters:** choose the preamp or one of the ten filters, with its button or on the curve. A filter that is off is crossed out. PK is peaking, LP low-pass, HP high-pass, LS low shelf and HS high shelf. A low-pass or high-pass has no gain.
- **Type:** with a new type, the gain becomes 0 dB, as in the TOPPING app.
- **When a change is sent:** a slider sends its value when you release it. A number is sent when you press Enter or leave the field, and Escape drops it. The switch and the type are sent at once. The value pulses until the device has confirmed it. If that fails, the card shows the reason and the last reported value.
- **If the filter, the profile in the slot or a limit changes elsewhere** while you hold a slider or type a number, the card drops your value, shows the new one and sends nothing.
- **Possible boost** is how much louder the filters and the preamp can make a frequency. A change is not sent if the boost would be above the permitted one, which is the option **Maximum PEQ boost**. To get more room for a filter, first lower the gain of the preamp. A change that does not raise the boost is not refused for this reason.
- **When nothing can be changed,** for example in standby or DAC mode, the card says why and still shows the curve if it is known.
- **Preview changes** is [another way](#preview-changes-of-the-peq) to edit over USB: you hear the changes before they are stored.
- **The curve** is calculated. For the low-pass and high-pass filters, the usual formula is used, and it was not compared with the device.

### Preview changes of the PEQ

Over USB, the editor has the button **Preview changes**. Then you hear every change, but the profile stays as it is until you choose **Save**. This needs the persistent connection, **Device control**, and PEQ must be on. Over Bluetooth, there is no preview. **It was tested with only one real device, at a very low level, and nobody has checked yet how it sounds.**

- **At the start, the device is muted for a moment**, until the preview has the filters of the profile. If the start fails, the device stays muted, and the card says so. If it was muted before, it stays muted. As with every unmuting, a limit for the volume must permit it.
- **The limits are the same** as for a stored change, also **Maximum PEQ boost**.
- **Save** ends the preview and stores the changes, one filter after the other. For a short time you hear the old profile. If saving fails, the changes are lost. If it stops halfway, for example because somebody turns the knob, a part of them can be stored. The card then says so.
- **Cancel** plays the stored profile again. Closing the editor does the same.
- **The preview also ends** if the card gives no sign for 30 seconds. A browser can stop a page in the background or on a locked phone, and then this happens too. Selecting another slot, turning PEQ off, standby, and another input or output end it as well. Mute and volume do not.
- **If Home Assistant crashes**, the device goes on playing the preview. It may also do so if the connection is lost. The integration ends it when it is connected over USB again and the device is on. If this happened while the preview was starting, the device is muted. Until the preview has ended, Home Assistant refuses to unmute the device, also if you muted it yourself meanwhile. The knob and the remote control can still do it.
- **If the preview ends while you change something**, for example because of another program, a part of the change can be stored. The card then says that the stored profile has changed, or may have. Check its filters.
- **Only one card can play a preview.** Meanwhile, other changes of the PEQ are refused.
- **If another program plays a preview**, the card says so. You then do not hear the stored profile that the card and **PEQ maximum boost** describe. The filters, the preamp and the profiles cannot be changed until that program has ended its preview. The integration never ends it by itself, but the device does when you turn PEQ off or use standby.

### Manage the PEQ profiles

Below the list of the PEQ slots, the PEQ card has four buttons. They use the [actions for profiles](#add-rename-import-and-export-peq-profiles), so the same rules and limits apply.

> [!WARNING]
> **The device selects a new profile at once,** with **New** and with **Import**. If PEQ is on, the sound changes immediately and can become louder. Lower the volume first.

- **New** adds a flat profile. The card asks for a name, and adds the profile only with the button **Add profile**.
- **Import** adds a profile from a text, which you paste or read from a `.txt` file. The browser reads the file into the text field, where you can still change it. If a line is not supported, the error names it, and your name and text stay for a correction.
- **Rename** changes the name of the active profile. It needs a name that Home Assistant can read.
- **Export** shows the active profile as text, to copy or to download. It changes nothing on the device, and also works without **Device control**.
- **A change of a filter comes first.** A number that you typed is sent for the present profile when you leave its field, also when you leave it to press one of these buttons. Until the device has confirmed the change, the card accepts no new profile or name, and you press the button again afterwards. A number outside the range is dropped. While a profile is added or renamed, the filters are locked, so a change for the old profile never reaches the new one.
- **If it is uncertain whether the action worked,** for example because the connection was lost, the message stays until you close it. Look at the list of the slots before you try again. The card repeats nothing by itself.
- **A name that you gave a slot in the settings of the card** (`peq_names`) is shown instead of the name on the device, also after you rename the profile.
- The device has room for ten profiles. Deleting one is possible only in the TOPPING app.

### Input level

The input level card shows the level of the signal at the input, for the left and right channel and for 30 frequencies. The wide card shows it too, and the PEQ card with `input_level: true`. It is the signal before PEQ, mute and volume, so it does not say how loud the output is. The lowest value is −60 dB, which also stands for everything below.

The device only sends this level while a card that shows it is visible. It can take about 10 seconds to appear. If your system asks for less motion, it changes about twice per second. Any number of cards can show it at the same time.

### Settings of the device

The settings card has the tabs Input, Output, Display and Advanced, similar to those in the TOPPING app. It shows the settings that also exist as [entities](#entities), with the names that they have in Home Assistant, and the [choices on the device](#choices-on-the-device).

- **Nothing is changed by opening a tab** or by moving through the card with the keyboard. A setting is sent once you choose a value. With the arrow keys, you can move between the tabs.
- **If a change is refused,** the card shows the reason from the integration and the reported value. For example, some settings can [recall a louder level](#changes-that-can-recall-a-louder-level).
- **Entities that you disabled** in Home Assistant are left out, and so is a tab without any settings.
- **If you renamed an entity**, the card shows your name. Only if the language in your profile is another one than that of Home Assistant itself, it shows the translated original name.

### Choices on the device

The settings card has these lists in its tabs. They set which inputs, outputs, PEQ slots, PCM filters and crossfeed presets are enabled on the device. The knob and the remote control then switch only between these, and the cards offer only these. The choice in use cannot be turned off. The list of the PEQ slots always has EQ1 to EQ10, but only the slots that exist on the device can be selected.

### Cards from before v1.0.0

The set of cards changed in v1.0.0. A card with an old type shows "Custom element doesn't exist" until you change its type, or remove it and add a new one.

| Old card | New card |
| --- | --- |
| `custom:topping-control-card` | `custom:topping-control-small-card` |
| `custom:topping-control-compact-card` | `custom:topping-control-small-card`, or `custom:topping-control-medium-card` for a button for each input and output |
| `custom:topping-control-medium-card` | The same type |
| `custom:topping-control-expanded-card` | `custom:topping-control-large-card`. The display brightness and the choices on the device are on `custom:topping-control-settings-card` |
| `custom:topping-control-dial-card` | The same type. It now has the input and output too |
| `custom:topping-control-remote-card` | `custom:topping-control-buttons-card` next to a card with the volume, or `custom:topping-control-large-card` |
| `custom:topping-control-peq-card` | The same type. It shows the input level only with `input_level: true` |
| `custom:topping-control-settings-card` | The same type |

The setting `level` of the PEQ card is now called `input_level`. The other settings are the same.

### If a card is missing

If a card is missing or shows "Custom element doesn't exist":

- Reload the page, or close the app and open it again. This is needed once after the installation, after an update, and after you enable a disabled TOPPING Control entry.
- Check that Home Assistant was restarted after the installation, and that the TOPPING Control entry is not disabled. If the device is only unreachable, the card still appears.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| The DX5 II is not discovered | Check that the device has power, that Bluetooth is available and that a proxy is close to it. Close the TOPPING app on all phones and disconnect the DX5 II from other Bluetooth devices. Then use **Add integration > TOPPING Control > Bluetooth** |
| The DX5 II is still not discovered after you turned it on | Just after power-on it advertises for about two seconds as `QCC5125`, the name of its Bluetooth chip, and Home Assistant can keep that name. Keep the device on, stop Home Assistant for at least 4 minutes, and start it again. With Home Assistant 2026.12, a quick restart does not help, because it restores the old name. This was read in the source code and not tested |
| The DX5 II is not discovered through a new Bluetooth proxy | Home Assistant mostly listens passively, which can delay the discovery. Wait 5 minutes after the start. If that does not help, set the [scanning mode](https://www.home-assistant.io/integrations/esphome/#bluetooth-proxy-scanning-mode) of the proxy to **Active** |
| "No Bluetooth adapter capable of active connections is available" | Set up Home Assistant's Bluetooth integration, and check that your ESPHome proxy has [active connections](https://esphome.io/components/bluetooth_proxy/) turned on |
| The log says "Home Assistant cannot use its own Bluetooth adapter in the way that the DAC needs", or that the DAC will disconnect after about 50 seconds | In a container, give Home Assistant the permissions `NET_ADMIN` and `NET_RAW`, as in the [instructions for Bluetooth](https://www.home-assistant.io/integrations/bluetooth/). If the log mentions the version instead, update the integration, or use an ESPHome proxy |
| Setup fails, or the entities become unavailable | See [another connection](#another-bluetooth-connection). Check that the proxy is online, close to the device and has a free connection slot |
| Setup says that the device did not answer in time, or the entities stay unavailable after the DAC was without power | Connect to it once with the TOPPING app. See [after the DAC was without power](#after-the-dac-was-without-power) |
| All controls are unavailable | Look at [**Control state**](#control-state). It gives the reason |
| A single control is unavailable or refused | See the [rules for single controls](#rules-for-single-controls). Often a [volume limit](#maximum-volume-limits) is missing or too low |
| The offered maximum volume is lower than my limit | Balance is off centre, which counts in the [limits](#maximum-volume-limits) |
| Home Assistant says that a request expired | The connection took too long, and nothing was sent. Try again. If it happens often, use the persistent [connection mode](#connection-modes) |
| Changes made on the device appear late | Use the persistent [connection mode](#connection-modes) or a shorter polling interval |
| "The Bluetooth connection could not be closed" | Wait a minute. The integration keeps trying, and connects again only after the old connection is closed. If that does not help, restart the Bluetooth proxy |
| Home Assistant does not find the DAC on USB, or is not allowed to use it | See [set up USB](#set-up-usb) and [access to the USB connection](#access-to-the-usb-connection) |
| Setup says that the settings over Bluetooth and over USB are not the same | Check that both connections lead to the same DAC. Then do not change anything on it for a moment, and try again |
| The TOPPING app cannot connect | Turn off **Monitoring enabled** in the options while you use the app |

### Another Bluetooth connection

The device appears to accept one control connection at a time, so the TOPPING app and Home Assistant can block each other. Close the app before you set up the integration. Playing music from a phone over Bluetooth worked at the same time as status reads in our tests. You do not need to remove a pairing. [More about this](bluetooth.md#competing-bluetooth-connections).

### After the DAC was without power

After the DX5 II was without power, even for 10 seconds, it accepts Bluetooth connections but does not answer Home Assistant over them until the TOPPING app has connected to it once. After that, Home Assistant works normally until the next power cut. This happens for example after a power failure, or if you turn the DAC off with a switchable socket. Standby does not cause it, so use standby instead where you can. Your settings and PEQ profiles are kept. If the DAC does not answer three times, a message appears under **Settings > System > Repairs**. It disappears when the DAC answers.

1. Turn the DAC on and connect to it with the TOPPING app. If the app cannot connect, turn off **Monitoring enabled** in the options until you are done.
2. Close the app, so that it releases the connection.
3. Try the setup again. If the integration is already set up, it reconnects by itself within about 5 minutes. To reconnect sooner, reload the entry.

As far as we know, the DAC waits until the app has identified itself once after each start. The integration cannot do that ([#158](https://github.com/RoniSeppala/ha-topping-control/issues/158), [details](control-protocol.md#authentication-after-a-power-cut-pr-226)). It makes no difference whether you use a Bluetooth adapter or an ESPHome proxy.

### Diagnostics download

Open **Settings > Devices & services > TOPPING Control**, open the menu of the entry and select **Download diagnostics**. This does not connect to the device.

The integration's part of the file leaves out the Bluetooth address, everything that identifies the DAC over USB, the device name, the entry title and all raw Bluetooth data. It contains the options, the state of the connection, whether Bluetooth or USB is in use, and the last status. Home Assistant adds general information about your system and your custom integrations. **Read the file before you share it.**

### Diagnostic logging

1. Open **Settings > Tools > Actions**, change to YAML mode, enter this and perform the action:

    ```yaml
    action: logger.set_level
    data:
        custom_components.topping_control: debug
    ```

2. Repeat what went wrong.
3. Open **Settings > System > Logs** and copy the lines that contain `topping_control`.
4. Do step 1 again with `info` instead of `debug`.

To keep the level after a restart, add this to `configuration.yaml` instead and restart Home Assistant:

```yaml
logger:
    logs:
        custom_components.topping_control: debug
```

Messages of this integration contain no device addresses, names or raw data. Other parts of the Home Assistant log can contain private information, so share only the lines of this integration. [What the messages mean](bluetooth.md#transaction-messages).

## What dashboards can rely on

This section is for authors of cards and templates.

A dashboard card finds an entity by device, integration (`topping_control`) and translation key, because users can rename entity IDs. The translation key is the last part of the unique ID, `<address>_<key>`, or `usb:<identifier>_<key>` if the entry was created over USB. The switches of one range are the exception: they share a key, such as `pcm_options_control`, and their `code` attribute tells them apart. A test fixes the list of keys, and none of them is renamed or removed without a release note.

| Entities | Attribute | Meaning |
| --- | --- | --- |
| Switches, selectors, **Volume control** and **Balance** | `pending` | True while the shown value is requested and not confirmed. Not recorded |
| **Volume control** | `effective_maximum_db` | The loudest level that the configured limits accept now, or none without a limit |
| **Volume control** | `follows_drag` | Whether the volume can [follow while you drag](#volume-while-you-drag) with the present connection. Not recorded |
| Range switches, and diagnostic sensors with texts | `code` | The number that the device uses |
| **PEQ maximum boost** | `slot`, `left`, `right`, `names` | See [Attributes of the PEQ](#attributes-of-the-peq) and [PEQ slot and filters](#peq-slot-and-filters). `names` is missing if no names are known |
| **PEQ maximum boost** | `channels` | `together`, `separate`, or none if unknown |
| **PEQ maximum boost** | `preview` | Whether [a preview](#preview-changes-of-the-peq) is heard instead of the stored profile, which all other attributes and the value describe: `own` (of this integration), `other` (of another program), `off`, or none if unknown, for example over Bluetooth |
| **PEQ maximum boost** | `profiles` | How many profiles the device has, also those without a readable name, or none if unknown. They are in `EQ1` up to this number, and `names` has their names. Another one fits if this is less than `limits.profiles` |
| **PEQ maximum boost** | `limits` | The range and step of `gain`, `frequency` and `q`, the `types`, and `maximum_boost` from the options. `profiles` is the highest number of profiles, and `name_length` the length of a new name. For the actions that [change the PEQ](#change-the-peq) and [its profiles](#add-rename-import-and-export-peq-profiles). Always present while the entity is available |
| **Enabled inputs**, **Enabled outputs**, **Enabled PCM filters**, **Enabled PEQ slots**, **Enabled crossfeed presets** | `enabled`, `choices` | Lists of the enabled choices and of all choices. `enabled` is none while it is unknown |
| **Control state** | `detail` | The key of the unsupported setting, for example `headphone_gain`, or none |

- The control entities show a requested value at once. The read-only sensors, for example **Mute**, **Volume** and **Input**, show only what the device reported.
- An unavailable control offers no action, and **Control state** says why.
- The choices of a selector and the range and step of a number can change while it is in use, for example after an output is disabled.

### Input level

The WebSocket command `topping_control/subscribe_input_level` sends the live level of the signal at the **input**, before PEQ, mute and volume. It is not the level at the outputs. `entity_id` is the read-only sensor with the translation key `input`, and the user needs permission to read it.

```json
{"type": "topping_control/subscribe_input_level", "entity_id": "sensor.topping_dx5_ii_input"}
```

| `state` | Other fields |
| --- | --- |
| `waiting` | `reason` is null. The first level takes up to about 10 seconds |
| `running` | `left`, `right` and 30 `bands` in dBFS from −60 to 0, where −60 also stands for everything below, and the `frequencies` of the bands in hertz. About 8 to 12 events per second, but only about 1 per second while the PEQ is read or changed |
| `unavailable` | `reason` is `fresh_connection` (it needs the persistent connection), `no_connection`, `standby` or `no_data` (no level for 30 seconds) |

- The subscription stays when the level is unavailable, and continues by itself.
- The device sends levels only while at least one client is subscribed. For that, the integration answers a question of the device every 10 seconds over Bluetooth, and sends a sign of life every 5 seconds over USB. This changes no setting, so it does not need **Device control**. It is done only with the tested firmware.
- Levels are not stored, and appear neither in the log messages of the integration nor in the diagnostics. A client that is too slow misses some of them.
