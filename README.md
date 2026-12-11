# printx-liberated

Keep your **Evebot Print X** handheld/A4 inkjet printer alive without Evebot's app or cloud:
print from your computer over Wi-Fi, and optionally patch the printer so it joins your home
network.

The PrinterX Android app has not been updated since 2023, is gone from Google Play in many
regions and its default Bluetooth mode no longer connects on Android 12+. Everything needed
to use the printer was reverse engineered from the app, captured traffic and the printer's
own firmware, and is documented here.

> Not affiliated with or endorsed by Evebot / Shenzhen Eve-Innovations. Use at your own
> risk. Flashing firmware can brick a device.

## What you get

| | |
|---|---|
| `printx_ipp.py` | **Network printer bridge**: the Print X shows up as a normal printer in Windows, Android, iOS/macOS and Linux (IPP Everywhere / AirPrint), so you can print from Word, a browser, the gallery... |
| `printx.py` | Print PNG/JPG images in **mono or color** straight from a PC, query the printer, flash firmware over the air |
| `patch_apsta.py` | Patch the original firmware so the printer keeps its own AP **and** joins your Wi-Fi |
| `fetch_firmware.py` | Download Evebot's original firmware from their update server and verify it |
| `patch_apk.py` | Make the PrinterX app use Wi-Fi instead of the broken Bluetooth mode, or your home network |
| `tools/printx_proxy.py` | Logging TCP proxy for recording the app's traffic |
| `docs/` | [Protocol](docs/protocol.md), [image format](docs/image-format.md), [firmware and patch](docs/firmware.md) |

No Evebot files are included in this repository. The scripts download or patch your own copies.

## Requirements

* Evebot Print X (hardware `0C`, software `03`, A4 kit `D2` - check with `printx.py info`)
* An HP 302 / 803 / 63 cartridge, see [Ink cartridges](#ink-cartridges)
* Python 3.9+ with `pip install pillow numpy` (the bridge also uses `zeroconf` and optionally `pypdfium2`)
* A computer that can join the printer's Wi-Fi

## Ink cartridges

The Print X takes standard HP cartridges. These are confirmed to work:

| Cartridge | Region |
|---|---|
| HP 302 | Europe |
| HP 803 | Asia |
| HP 63 | US |

They are sold as **black** and **tri-color** (cyan/magenta/yellow) versions. Use a black
cartridge with `printx.py print` and a tri-color cartridge with `printx.py print --color`.
Mono data sent to a tri-color cartridge only prints thin cyan/yellow bands.

## 1. Print from your computer

1. Turn the printer on and connect your computer to its Wi-Fi: `EVEBOT_xxxx`, password `12345678`.
2. Check the connection:
   ```
   python printx.py info
   Connected: EVEBOT_CBD6  version block: 0c 03 00 01 b0 a2 d2 a1
   ```
3. Print:
   ```
   python printx.py print picture.png            # black cartridge
   python printx.py print picture.png --color    # tri-color cartridge
   python printx.py print picture.png --dry-run  # only encode, show size
   ```
   The image is scaled to the full printable width (~184 mm). Use `--width-mm` for smaller.

Tip: if your computer also has Ethernet, keep that for your normal network and leave Wi-Fi
on the printer's AP.

## 2. Put the printer on your home Wi-Fi (optional)

The stock firmware only joins another network briefly during a firmware update. The patch
makes it run as access point and Wi-Fi client at the same time, and the printer then
answers on port 8266 on your LAN as well. Read [docs/firmware.md](docs/firmware.md)
first.

You need a computer that is on your home network (e.g. Ethernet) **and** on the printer's
AP (Wi-Fi) at the same time, and a **2.4 GHz** network.

```
python fetch_firmware.py                                   # -> 0C03_4.bin (SHA-256 checked)
python patch_apsta.py 0C03_4.bin printx_apsta.bin "MyWiFi" "MyPassword"
python -m http.server 8000                                 # in a second terminal
python printx.py ota --ssid "MyWiFi" --pwd "MyPassword" --url "http://<pc-lan-ip>:8000/printx_apsta.bin"
```

The printer joins your network, downloads the file (`GET /printx_apsta.bin ... 200` in the
server window) and reboots after about a minute. Find its address in your router (hostname
`espressif`), give it a fixed lease and use it:

```
python printx.py --host 192.168.1.55 print picture.png
```

**Tip:** test the OTA path first with the unmodified `0C03_4.bin`. The printer then
flashes the firmware it already has, which is harmless.

To undo or change network, flash `0C03_4.bin` or a newly patched file the same way.
`printx_apsta.bin` contains your Wi-Fi password, so don't share it.

## 3. Fix the phone app (optional)

`patch_apk.py` patches **your own copy** of PrinterX 1.2.0 (build 8). The patched app is not
distributed here, because it is Evebot's app.

* **Default:** the app connects over Wi-Fi to the printer's own AP (`192.168.4.1:8266`)
  instead of classic Bluetooth, which no longer connects on Android 12+.
* **`--lan HOST`:** for printers flashed with `patch_apsta.py`. The app connects to `HOST`
  on your home network and no longer requires the phone to be on the printer's AP.
  `HOST` must be exactly 11 characters (the app's original `192.168.4.1` is patched in
  place): an IP of that length, or a local DNS name such as `printx.home` pointing to the
  printer (add a host override in your router).

```
python patch_apk.py PrinterX_1.2.0_8.apk PrinterX_lan_unsigned.apk --lan printx.home
```

Then zipalign and sign it as described at the top of the script, uninstall the original app
and install the patched one.

## 4. Use it as a normal printer (IPP Everywhere / AirPrint bridge)

`printx_ipp.py` is a small print server that runs on any always-on machine on your network
(PC, Raspberry Pi, NAS...). It looks like an IPP Everywhere / AirPrint printer to every
device, converts each job and sends it to the Print X. No vendor app or driver is needed:
all major operating systems ship an IPP Everywhere driver.

```
pip install pillow numpy zeroconf pypdfium2
python printx_ipp.py --printer 192.168.1.55 --cartridge black     # or --cartridge color
```

`--printer` is the Print X address: `192.168.4.1` (default) if the machine is on the printer's
own AP, or its LAN address after `patch_apsta.py`. `--cartridge` tells the bridge which
cartridge is installed (the printer can't report it): a black cartridge prints everything in
mono, a tri-color cartridge prints colour, and greyscale jobs as composite black.

Add the printer:

* **Windows 10/11:** *Settings > Bluetooth & devices > Printers & scanners > Add device*. It
  appears as *Evebot Print X*. If not, choose *Add manually > Add a printer using an IP address
  or hostname*, device type *IPP Device*, and enter `http://<bridge-ip>:8631/ipp/print`.
  Allow Python through the firewall (private networks) when asked.
* **Android:** it appears in the system print dialog (*Default Print Service* / Mopria).
* **iOS / macOS:** AirPrint, appears automatically on the same network.
* **Linux (CUPS):** `lpadmin -p printx -E -v ipp://<bridge-ip>:8631/ipp/print -m everywhere`

How a job prints:

* Pages are trimmed to their content (white margins removed) and stacked into one strip, so
  a Word page with 2 lines of text costs 1-2 sweeps instead of 24.
* Content keeps its real size if it fits the head's sweep (max 180 mm), otherwise it is
  scaled down. `--fit` always scales to full width, `--no-trim` keeps the margins.
* After you click *Print*, hold the Print X on the paper and sweep once per 12.5 mm strip,
  as with the app. The bridge waits up to 5 minutes for each pass (`--pass-timeout`).
* A status page with the job list is at `http://<bridge-ip>:8631/`.

Accepted formats: PWG Raster, Apple URF, PDF (with `pypdfium2`), JPEG, PNG. The bridge passes
the IPP Everywhere conformance tests from CUPS `ipptool` (`ipp-1.1`, `ipp-2.0`,
`ipp-everywhere`).

Useful options: `--dry-run` (accept and encode, don't print), `--save-swaths DIR` (keep the
rendered strip and raw swaths), `--name`, `--location`, `--port`, `--no-mdns`, `-v`.

## Status

* [x] Protocol, mono and color format (byte-identical to the app)
* [x] Printing from a PC, mono and color
* [x] AP+STA firmware patch, tested on a real printer
* [x] IPP Everywhere / AirPrint bridge (`printx_ipp.py`), conformance-tested with `ipptool`;
  real-world tests with Windows / Android / iOS welcome
* [x] PDF input (through the bridge)
* [ ] Own open-source phone app (image preview, text/labels, share-to-print, auto-discovery)
* [ ] Bridge as a Home Assistant add-on / on an ESP32
* [ ] Bidirectional alignment fine tuning

## Maintenance tips

Cartridges dry out. Put the cartridge back in its clip if you won't print for a few days.
A dried cartridge can often be revived by soaking the nozzle plate in ~60 °C water for a few
minutes and wiping it with soft paper (Evebot's own advice).

## License

MIT, see [LICENSE](LICENSE). "Evebot" and "Print X" are trademarks of their owners.
