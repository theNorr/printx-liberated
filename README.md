# printx-liberated

Keep your **Evebot Print X** handheld/A4 inkjet printer alive without Evebot's app or cloud.

The PrinterX Android app has not been updated since 2023, is gone from Google Play in many
regions and its default Bluetooth mode no longer connects on Android 12+. Everything needed
to use the printer was reverse engineered from the app, captured traffic and the printer's
own firmware. This is the **hub** of the project: overview, protocol and print-format
documentation, and a reference implementation in Python.

> Not affiliated with or endorsed by Evebot / Shenzhen Eve-Innovations. Use at your own
> risk. Flashing firmware can brick a device.

## The project

| Repository | What it is | Status |
|---|---|---|
| **printx-liberated** (this) | Overview, [protocol](docs/protocol.md), [print format](docs/image-format.md), `printx.py` reference implementation and a quick Python print bridge | working |
| [printx-firmware](https://github.com/theNorr/printx-firmware) | Firmware patch so the printer joins your home Wi-Fi, flashed over the air. Also the legacy patch for Evebot's old app | working, tested on a real printer |
| [printx-printer-app](https://github.com/theNorr/printx-printer-app) | The printer as a normal network printer (IPP Everywhere / AirPrint / Mopria) for Windows, macOS, Linux, Android and iOS, built on [PAPPL](https://www.msweet.org/pappl) | first version, Linux/WSL/container |
| [printx-ha](https://github.com/theNorr/printx-ha) | Home Assistant add-on that runs the printer app | first version |
| [printx-app](https://github.com/theNorr/printx-app) | Open-source phone app: image preview, text/labels, share-to-print, auto-discovery | planned |

**Where to start**

1. Just want to print from a PC? Join the printer's Wi-Fi and use [`printx.py`](#print-from-your-computer-printxpy).
2. Want it on your home network? Flash the patch from [printx-firmware](https://github.com/theNorr/printx-firmware).
3. Want to print from Word, a browser or your phone? Run the [printer app](https://github.com/theNorr/printx-printer-app)
   (or for now the [Python bridge](#quick-network-printer-bridge-python)) on a PC or in
   [Home Assistant](https://github.com/theNorr/printx-ha).

No Evebot files are included in any of the repositories.

## In this repository

| | |
|---|---|
| `printx.py` | Print PNG/JPG images in **mono or color** straight from a PC, query the printer |
| `printx_ipp.py` | Quick IPP Everywhere / AirPrint bridge in Python (prototype of printx-printer-app) |
| `tools/printx_proxy.py` | Logging TCP proxy for recording the app's traffic |
| `docs/` | [Protocol](docs/protocol.md), [print format](docs/image-format.md), [firmware notes](https://github.com/theNorr/printx-firmware/blob/main/docs/firmware.md) |

## Requirements

* Evebot Print X (hardware `0C`, software `03`, A4 kit `D2` - check with `printx.py info`)
* An HP 302 / 803 / 63 cartridge, see [Ink cartridges](#ink-cartridges)
* Python 3.9+ with `pip install pillow numpy` (the bridge also uses `zeroconf` and optionally `pypdfium2`)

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

## Print from your computer (`printx.py`)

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

After the [firmware patch](https://github.com/theNorr/printx-firmware) the printer is on your
LAN as well: `python printx.py --host 192.168.1.55 print picture.png`.

Tip: if your computer also has Ethernet, keep that for your normal network and leave Wi-Fi
on the printer's AP.

## Quick network printer bridge (Python)

`printx_ipp.py` is a small, dependency-light print server. It is the prototype of
[printx-printer-app](https://github.com/theNorr/printx-printer-app), which will replace it.
It runs on any always-on machine on your network
(PC, Raspberry Pi, NAS...). It looks like an IPP Everywhere / AirPrint printer to every
device, converts each job and sends it to the Print X. No vendor app or driver is needed:
all major operating systems ship an IPP Everywhere driver.

```
pip install pillow numpy zeroconf pypdfium2
python printx_ipp.py --printer 192.168.1.55 --cartridge black     # or --cartridge color
```

`--printer` is the Print X address: `192.168.4.1` (default) if the machine is on the printer's
own AP, or its LAN address after the [firmware patch](https://github.com/theNorr/printx-firmware). `--cartridge` tells the bridge which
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
* [x] AP+STA firmware patch, tested on a real printer ([printx-firmware](https://github.com/theNorr/printx-firmware))
* [x] Python IPP Everywhere / AirPrint bridge, conformance-tested with CUPS `ipptool`
* [x] [printx-printer-app](https://github.com/theNorr/printx-printer-app) (PAPPL)
* [x] [Home Assistant add-on](https://github.com/theNorr/printx-ha)
* [ ] [Phone app](https://github.com/theNorr/printx-app)
* [ ] Bidirectional alignment fine tuning

## Maintenance tips

Cartridges dry out. Put the cartridge back in its clip if you won't print for a few days.
A dried cartridge can often be revived by soaking the nozzle plate in ~60 °C water for a few
minutes and wiping it with soft paper (Evebot's own advice).

## License

MIT, see [LICENSE](LICENSE). "Evebot" and "Print X" are trademarks of their owners.
