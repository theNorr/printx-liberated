# Firmware notes and the AP+STA patch

## The hardware

The Print X is run by a single **ESP32** (classic, with PSRAM, 4 MB flash). There is no
STM32 even though Evebot's update API calls the file `stm32_bin_url`. The A4 kit has its
own small controller (`A4_D2_4.bin`) that the ESP32 talks to over UART.

`0C03_4.bin` (SHA-256 `222c8530...ca88`):

```
Project name: CSJ_v01_demo   Compile time: Apr 25 2023
ESP-IDF: v4.4-dev-4-g73db14240-dirty   not encrypted, no secure boot
```

Evebot's update API (`http://device.evebot.cn/api/devices/pen/GetAttrList`) lists it as
`PrintX`, hardware `0C`, software `03`, extension `D2`.

`tools/img2elf.py` turns the app image into an ELF that Ghidra loads with the
`Xtensa:LE:32:default` language.

## Boot (`app_main` @ `0x400e05a0`)

NVS -> device name -> Bluetooth SPP + BLE -> `esp_netif_init` ->
`esp_event_loop_create_default` -> I2S print head driver -> `wifi_init_softap`
(`0x400dded0`) -> tasks `tcp_server` (`0x400dec6c`) and `User_reserves` (`0x400e041c`).

## OTA

Command `5C` stores SSID, password and URL, calls `wifi_init_sta` (`0x400de12c`, STA
mode only, the AP goes down) and on success sets a flag. `User_reserves` then runs
`esp_https_ota()` on the URL (plain `http://` is accepted) and **reboots whether it
worked or not**. A failed download changes nothing.

So any computer that can reach the printer's AP can flash it, and you can always go back
to the original firmware the same way.

## What patch_apsta.py changes

| where | change |
|---|---|
| `0x400de036` | `esp_wifi_set_mode(WIFI_MODE_AP)` -> `WIFI_MODE_APSTA` |
| `0x400de0c3` | guard `< 2` -> `< 3`, so the AP's DHCP server options are still applied |
| literal `0x400d0fc4` | `esp_event_loop_create_default` -> **hookA** |
| literal `0x400d0fac` | `tcp_server` task entry -> **hookB** |
| end of IROM segment | 416 bytes of new code + data |

* **hookA** calls the original `esp_event_loop_create_default`, creates the STA netif
  (`esp_netif_create_default_wifi_sta`) before Wi-Fi starts and bumps the firmware's
  netif counter so its own OTA code doesn't create a second one.
* **hookB** runs when the AP is up: `esp_wifi_set_config(WIFI_IF_STA, cfg)` with your
  SSID/password, registers two event handlers, calls `esp_wifi_connect()` and then
  runs the original `tcp_server` task.
* **On `WIFI_EVENT_STA_DISCONNECTED`**: wait 2 s and reconnect, at most 32 times.
  **On `IP_EVENT_STA_GOT_IP`**: reset the counter.

The image is rebuilt with a correct checksum and SHA-256. Rebuilding the unmodified
image with the same code gives a byte-identical file, and the injected code was checked
by disassembling and decompiling it in Ghidra.

Limitations:
* SSID and password are baked into the image. To change network, build and flash a new one.
* Away from home the STA side keeps trying for about a minute after boot. The AP may
  be a bit less stable during that minute.
* The DHCP hostname is the ESP-IDF default (`espressif`).

## Recovery

* Boots, AP works, but no home Wi-Fi: flash the original `0C03_4.bin` (or a new patch)
  with `printx.py ota` over the printer's AP.
* Does not boot at all: you need the ESP32's UART (TX, RX, IO0, EN, GND on the board)
  and `esptool`. This has not been needed so far, but keep it in mind before flashing
  anything you built yourself.
