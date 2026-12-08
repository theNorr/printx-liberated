# Print X network protocol

Everything here was recovered from the PrinterX Android app (Flutter, decompiled with
blutter), captures of its traffic and Ghidra analysis of the printer firmware `0C03_4.bin`.

## Transport

| | |
|---|---|
| Access point | `EVEBOT_xxxx`, WPA2 password `12345678`, printer at `192.168.4.1` |
| Port | TCP **8266**, server bound to all interfaces (also reachable in STA mode) |
| Framing | every command starts with `6A A6 AB` followed by a command byte |
| Receive buffer | the firmware reads at most 127 bytes per `recv()` for commands |

The printer never talks first. The app sends `51` every 1.5 s as heartbeat; when nothing
arrives for a while the printer closes the socket.

Classic Bluetooth SPP (`ESP_SPP_SERVER`) and BLE use the same command set.

## Commands (`6A A6 AB <cmd> ...`)

Commands `52`, `55`–`59` are only partly understood; the client in this repo does not use them.

| cmd | request payload | reply | meaning |
|---|---|---|---|
| `51` | – | `51` + `"EVEBOT_xxxx\0"` | hello / heartbeat |
| `52` | – | – | following bytes are passed to the A4 kit controller (its firmware update) |
| `53` | 1 byte | – | stores a setting byte in NVS and **reboots** |
| `54` | `LLLLLLLL F M 00` | `54 A1` | start a swath: L = byte count (big endian), F = `A1` first / `A2` next / `A3` last swath, M = `01` mono / `00` color |
| `55` | 1 byte | – | internal state |
| `56` | – | – | stop / reset print state |
| `57` | – | `57 ..` | returns setting byte |
| `58` | – | – | request data (internal) |
| `59` | 2 bytes | – | A4 kit position |
| `5A` | – | `4A A1` | ready check before a job |
| `5B` | 1 byte | `5B ..` | read (`01`) or store a flag in NVS |
| `5C` | `[n_ssid][n_pwd] ssid pwd [n_url] url` | `5C A1` / `5C A0` | **OTA**: join that Wi-Fi in STA mode, `esp_https_ota(url)`, reboot (always) |
| `5D` | – | `5D` + 36 bytes | Wi-Fi status (connected flag, IP, SSID) |
| `5E` | – | `5E 0C 03 00 01 B0 A2 D2 A1` | versions: hardware `0C`, software `03`, A4 kit `D2` |

## Printing a job

```
-> 5A                         <- 4A A1      ready
-> 54 <len> A1 <mode> 00      <- 54 A1      first swath header
-> <len raw bytes>            <- 14 A1      swath received
                              <- 18 A1      swath printed, send the next one
-> 54 <len> A2 <mode> 00      ...           following swaths
-> 54 <len> A3 <mode> 00      ...           last swath (ends the job; otherwise the LED
                                            blinks blue/red afterwards)
```

The printer paces the job itself with `18 A1`, so the client just waits for it.
Stop sending heartbeats while a swath is being transferred (the app does the same).

Swath sizes: mono 195 300 bytes, color 197 064 bytes. See [image-format.md](image-format.md).
