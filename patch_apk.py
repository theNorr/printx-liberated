"""
patch_apk.py - patch your own copy of the PrinterX Android app (1.2.0 build 8).

  default      use Wi-Fi (TCP 8266) instead of classic Bluetooth, which does not work on
               Android 12+. The phone joins the printer's EVEBOT_xxxx access point.
  --lan HOST   for printers flashed with patch_apsta.py: connect to HOST on your home
               network instead of 192.168.4.1, and skip the "is the phone on the
               printer's AP?" check. HOST must be exactly 11 characters, e.g.
               an IP like 192.168.1.5 or a name from your router's DNS like printx.home
               (a trailing dot also counts: printx.lan.).
  --proxy-ip IP only for recording traffic with tools/printx_proxy.py (11 characters).

usage:
  python patch_apk.py PrinterX_1.2.0_8.apk PrinterX_wifi_unsigned.apk
  python patch_apk.py PrinterX_1.2.0_8.apk PrinterX_lan_unsigned.apk --lan printx.home

The result must be zip-aligned and signed before Android accepts it, e.g. with the
Android SDK build-tools:
    zipalign -f -p 4 PrinterX_wifi_unsigned.apk aligned.apk
    keytool -genkeypair -keystore my.jks -alias k -keyalg RSA -keysize 2048 -validity 10000
    apksigner sign --ks my.jks --out PrinterX_wifi.apk aligned.apk
Uninstall the original app first (different signature). Later builds signed with the same
keystore install as updates.
"""
import argparse, hashlib, sys, zipfile

LIB = "lib/arm64-v8a/libapp.so"
LIB_SHA256 = "aece861b3f320069559e525d59b72eded453a8479ad13b6d8670e3aa3439cf2d"
PATCHES = {
    # SettingController: the stored/default connect model "bt" selects ConnectModel.bt;
    # load ConnectModel.socket instead (ldr x0,[x27,#0x3ac0] -> [x27,#0x3aa0])
    "wifi": [(0x6B568C, "60635df9", "60535df9")],
    # SocketController timer: isAp = phoneIp.startsWith("192.168.4");
    # load "" instead of "192.168.4" so it is always true (add+ldr -> ldr [pp+0x2a8]; nop)
    "lan": [(0x6B1F14, "7023409110964 1f9".replace(" ", ""), "705741f91f2003d5")],
}
HOST_OFF, HOST_OLD = 0x7A4B4, b"192.168.4.1"      # the only copy used by Socket.connect

ap = argparse.ArgumentParser()
ap.add_argument("src"); ap.add_argument("dst")
g = ap.add_mutually_exclusive_group()
g.add_argument("--lan", metavar="HOST"); g.add_argument("--proxy-ip", metavar="IP")
a = ap.parse_args()

zin = zipfile.ZipFile(a.src)
lib = bytearray(zin.read(LIB))
if hashlib.sha256(lib).hexdigest() != LIB_SHA256:
    sys.exit("libapp.so does not match PrinterX 1.2.0 build 8 - refusing to patch")

def apply(name):
    for off, old, new in PATCHES[name]:
        old, new = bytes.fromhex(old), bytes.fromhex(new)
        assert lib[off:off + len(old)] == old, f"unexpected bytes at {off:#x}"
        lib[off:off + len(new)] = new

apply("wifi")
host = a.lan or a.proxy_ip
if a.lan:
    apply("lan")
if host:
    h = host.encode("ascii")
    if len(h) != len(HOST_OLD):
        sys.exit(f"host must be exactly {len(HOST_OLD)} characters, '{host}' has {len(h)} "
                 "(use a DNS name like printx.home or printx.lan.)")
    assert lib[HOST_OFF:HOST_OFF + len(h)] == HOST_OLD
    lib[HOST_OFF:HOST_OFF + len(h)] = h

with zipfile.ZipFile(a.dst, "w") as zout:
    for info in zin.infolist():
        if info.filename.startswith("META-INF/"):
            continue                                  # old signature
        data = bytes(lib) if info.filename == LIB else zin.read(info.filename)
        zout.writestr(info, data, compress_type=info.compress_type)
mode = f"LAN, host {host}" if a.lan else (f"proxy {host}" if host else "Wi-Fi AP")
print(f"wrote {a.dst} ({mode}, unsigned) - now zipalign and apksigner sign it")
