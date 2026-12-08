"""
fetch_firmware.py - download Evebot's original Print X firmware from Evebot's own update
server and verify it. This is the file the PrinterX app itself installs over the air.

usage: python fetch_firmware.py            -> writes 0C03_4.bin in the current folder
"""
import hashlib, sys, urllib.request

FILES = {
    # main ESP32 firmware (hardware 0C, software 03)
    "0C03_4.bin": ("http://47.75.52.206/pyb_app/printx_bin/0C03_4.bin",
                   "222c85309657ff5bd4b762472831e8f399f3d2dafd01e1d501a01bf36a57ca88"),
    # firmware of the A4 kit's own controller (not modified by this project)
    "A4_D2_4.bin": ("http://47.75.52.206/pyb_app/printx_bin/A4_D2_4.bin",
                    "764b57b7e98d57d015693956324fdc9d7cbd7a9af79c71542820aaad74c50b5b"),
}

for name, (url, sha) in FILES.items():
    print(f"downloading {url}")
    try:
        data = urllib.request.urlopen(url, timeout=60).read()
    except Exception as e:
        sys.exit(f"download failed: {e}\nOpen the URL in a browser and save it as {name} instead.")
    got = hashlib.sha256(data).hexdigest()
    if got != sha:
        sys.exit(f"{name}: SHA-256 mismatch ({got}). Evebot may have changed the file - "
                 "do NOT use it with patch_apsta.py.")
    open(name, "wb").write(data)
    print(f"  {name}: {len(data)} bytes, SHA-256 OK")
