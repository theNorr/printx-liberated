"""
patch_apk.py - make the PrinterX Android app (1.2.0 build 8) use Wi-Fi instead of
classic Bluetooth, which does not work on Android 12+.

usage: python patch_apk.py PrinterX_1.2.0_8.apk PrinterX_wifi_unsigned.apk [--proxy-ip 192.168.4.9]

The result must be zip-aligned and signed before Android accepts it, e.g. with the
Android SDK build-tools:
    zipalign -f -p 4 PrinterX_wifi_unsigned.apk aligned.apk
    keytool -genkeypair -keystore my.jks -alias k -keyalg RSA -keysize 2048 -validity 10000
    apksigner sign --ks my.jks --out PrinterX_wifi.apk aligned.apk
Uninstall the original app first (different signature).

--proxy-ip makes the app connect to that address instead of 192.168.4.1, for recording
traffic with tools/printx_proxy.py. Only use it for that.
"""
import argparse, hashlib, sys, zipfile

LIB = "lib/arm64-v8a/libapp.so"
LIB_SHA256 = "aece861b3f320069559e525d59b72eded453a8479ad13b6d8670e3aa3439cf2d"
# SettingController: on Android the stored/default connect model "bt" selects
# ConnectModel.bt; load ConnectModel.socket instead (ldr x0,[x27,#0x3ac0] -> #0x3aa0)
MODEL_OFF, MODEL_OLD, MODEL_NEW = 0x6B568C, bytes.fromhex("60635df9"), bytes.fromhex("60535df9")
IP_OFF, IP_OLD = 0x7A4B4, b"192.168.4.1"

ap = argparse.ArgumentParser()
ap.add_argument("src"); ap.add_argument("dst"); ap.add_argument("--proxy-ip")
a = ap.parse_args()

zin = zipfile.ZipFile(a.src)
lib = bytearray(zin.read(LIB))
if hashlib.sha256(lib).hexdigest() != LIB_SHA256:
    sys.exit("libapp.so does not match PrinterX 1.2.0 build 8 - refusing to patch")
assert lib[MODEL_OFF:MODEL_OFF + 4] == MODEL_OLD
lib[MODEL_OFF:MODEL_OFF + 4] = MODEL_NEW
if a.proxy_ip:
    ip = a.proxy_ip.encode()
    if len(ip) != len(IP_OLD):
        sys.exit("--proxy-ip must have exactly 11 characters, e.g. 192.168.4.9")
    lib[IP_OFF:IP_OFF + len(ip)] = ip

with zipfile.ZipFile(a.dst, "w") as zout:
    for info in zin.infolist():
        if info.filename.startswith("META-INF/"):
            continue                                  # old signature
        data = bytes(lib) if info.filename == LIB else zin.read(info.filename)
        zout.writestr(info, data, compress_type=info.compress_type)
print(f"wrote {a.dst} (unsigned) - now zipalign and apksigner sign it")
