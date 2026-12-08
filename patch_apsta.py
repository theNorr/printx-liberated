"""
patch_apsta.py - patch Evebot Print X firmware 0C03_4.bin so the printer keeps its own
access point AND joins your home Wi-Fi (AP+STA). Everything else is Evebot's original code.

usage: python patch_apsta.py 0C03_4.bin printx_apsta.bin "SSID" "PASSWORD"

The output contains your Wi-Fi password in clear text. Do not share or commit it.
See docs/firmware.md for what the patch does.
"""
import hashlib, struct, sys

ORIGINAL_SHA256 = "222c85309657ff5bd4b762472831e8f399f3d2dafd01e1d501a01bf36a57ca88"

# ---- addresses in 0C03_4.bin (ESP-IDF v4.4-dev, "CSJ_v01_demo", Apr 25 2023) ----------
SET_MODE_IMM   = 0x400de036   # movi.n a10,2 -> 3   (esp_wifi_set_mode(WIFI_MODE_APSTA))
DHCPS_GUARD    = 0x400de0c3   # bgeui a8,2 -> bgeui a8,3 (keep AP DHCP-option block running)
LIT_EVLOOP     = 0x400d0fc4   # literal: esp_event_loop_create_default  -> hookA
LIT_TCPTASK    = 0x400d0fac   # literal: tcp_server task function       -> hookB
F_EVLOOP       = 0x401f0754   # esp_event_loop_create_default
F_NETIF_STA    = 0x401620b4   # esp_netif_create_default_wifi_sta
FLAGS          = 0x3ffd20c4   # wifi state halfword, bits 0-1 = netifs created
F_SETCFG       = 0x4019b350   # esp_wifi_set_config
V_WIFI_EVENT   = 0x3ffbe018   # &WIFI_EVENT
V_IP_EVENT     = 0x3ffbf554   # &IP_EVENT
F_REGISTER     = 0x401f06e4   # esp_event_handler_register
F_CONNECT      = 0x4019b2bc   # esp_wifi_connect
F_TCPTASK      = 0x400dec6c   # original tcp_server task
F_MALLOC       = 0x4009baa4
F_DELAY        = 0x400977f0   # vTaskDelay(ticks), 100 Hz
EXPECT = {SET_MODE_IMM: b"\x2a", DHCPS_GUARD: b"\x28",
          LIT_EVLOOP: struct.pack("<I", F_EVLOOP), LIT_TCPTASK: struct.pack("<I", F_TCPTASK)}

# ---- tiny Xtensa assembler (only what we need) --------------------------------------
class Asm:
    def __init__(self, base):
        self.base, self.b, self.labels, self.fix = base, bytearray(), {}, []
    pc = property(lambda s: s.base + len(s.b))
    def label(self, n): self.labels[n] = self.pc
    def align(self):
        while len(self.b) % 4: self.b += b"\x00"
    def word(self, v): self.b += struct.pack("<I", v)
    def raw(self, x): self.b += x
    def e3(self, b0, b1, b2): self.b += bytes([b0 & 0xff, b1 & 0xff, b2 & 0xff])
    def entry(self, frame): i = frame // 8; self.e3(0x36, ((i & 0xf) << 4) | 1, i >> 4)
    def retw(self): self.b += b"\x1d\xf0"
    def memw(self): self.e3(0xc0, 0x20, 0x00)
    def callx8(self, s): self.e3(0xe0, s, 0x00)
    def mov(self, t, s): self.e3(s << 4, (t << 4) | s, 0x20)          # or t,s,s
    def movi(self, t, v): v &= 0xfff; self.e3((t << 4) | 2, 0xa0 | (v >> 8), v)
    def addi(self, t, s, v): self.e3((t << 4) | 2, 0xc0 | s, v)
    def l32i(self, t, s, off): self.e3((t << 4) | 2, 0x20 | s, off // 4)
    def s32i(self, t, s, off): self.e3((t << 4) | 2, 0x60 | s, off // 4)
    def l16ui(self, t, s, off): self.e3((t << 4) | 2, 0x10 | s, off // 2)
    def s16i(self, t, s, off): self.e3((t << 4) | 2, 0x50 | s, off // 2)
    def l32r(self, t, lab):
        self.fix.append(("l32r", len(self.b), t, lab)); self.b += b"\0\0\0"
    def bnez(self, s, lab):
        self.fix.append(("bnez", len(self.b), s, lab)); self.b += b"\0\0\0"
    def bgei32(self, s, lab):                                         # bgei s,32,lab
        self.fix.append(("bgei", len(self.b), s, lab)); self.b += b"\0\0\0"
    def resolve(self):
        for kind, o, r, lab in self.fix:
            pc, tgt = self.base + o, self.labels[lab]
            if kind == "l32r":
                d = tgt - ((pc + 3) & ~3)
                assert d < 0 and d % 4 == 0 and d >= -(1 << 18), (lab, d)
                imm = (d >> 2) & 0xffff
                self.b[o:o + 3] = bytes([(r << 4) | 1, imm & 0xff, imm >> 8])
            elif kind == "bnez":
                d = tgt - (pc + 4); assert -2048 <= d < 2048
                imm = d & 0xfff
                self.b[o:o + 3] = bytes([0x56, ((imm & 0xf) << 4) | r, imm >> 4])
            elif kind == "bgei":
                d = tgt - (pc + 4); assert -128 <= d < 128
                self.b[o:o + 3] = bytes([0xe6, (0xc << 4) | r, d & 0xff])   # b4const[12] = 32


def build_code(base, ssid, pwd):
    a = Asm(base)
    lits = dict(EVLOOP=F_EVLOOP, NETIF=F_NETIF_STA, FLAGS=FLAGS, SETCFG=F_SETCFG,
                WIFIEV=V_WIFI_EVENT, IPEV=V_IP_EVENT, REG=F_REGISTER, CONNECT=F_CONNECT,
                TCP=F_TCPTASK, MALLOC=F_MALLOC, DELAY=F_DELAY,
                H_DISC=0, H_IP=0, BLOB=0)
    for k in lits: a.label("L_" + k); a.word(0)
    # wifi_sta_config_t: ssid[32], password[64], rest zero -> 0x84 bytes (33 words)
    a.label("blob")
    cfg = ssid.ljust(32, b"\0") + pwd.ljust(64, b"\0")
    a.raw(cfg.ljust(0x84, b"\0"))
    a.align()

    # hookA: replaces esp_event_loop_create_default() in app_main.
    # Creates the STA netif before Wi-Fi starts and bumps the firmware's netif counter so
    # its own OTA code (wifi_init_sta) will not create a second one.
    a.label("hookA")
    a.entry(32)
    a.l32r(8, "L_EVLOOP"); a.callx8(8); a.mov(7, 10)
    a.l32r(8, "L_NETIF"); a.callx8(8)
    a.l32r(9, "L_FLAGS"); a.l16ui(10, 9, 0); a.addi(10, 10, 1); a.s16i(10, 9, 0); a.memw()
    a.mov(2, 7); a.retw(); a.align()

    # hookB: replaces the tcp_server task entry. Runs after the AP is up:
    # set STA config, register reconnect handlers, connect, then run the original task.
    a.label("hookB")
    a.entry(48)                                   # tcp_server only has a 3 kB stack
    a.movi(10, 4); a.l32r(8, "L_MALLOC"); a.callx8(8); a.mov(6, 10)     # retry counter
    a.movi(5, 0); a.s32i(5, 6, 0); a.memw()
    a.movi(10, 0x84); a.l32r(8, "L_MALLOC"); a.callx8(8); a.mov(7, 10)  # wifi_config_t
    a.l32r(3, "L_BLOB"); a.mov(4, 7); a.movi(5, 33)
    a.label("copy")
    a.l32i(9, 3, 0); a.s32i(9, 4, 0); a.addi(3, 3, 4); a.addi(4, 4, 4); a.addi(5, 5, -1)
    a.bnez(5, "copy")
    a.movi(10, 0); a.mov(11, 7); a.l32r(8, "L_SETCFG"); a.callx8(8)
    a.l32r(10, "L_WIFIEV"); a.l32i(10, 10, 0); a.movi(11, 5); a.l32r(12, "L_H_DISC"); a.mov(13, 6)
    a.l32r(8, "L_REG"); a.callx8(8)
    a.l32r(10, "L_IPEV"); a.l32i(10, 10, 0); a.movi(11, 0); a.l32r(12, "L_H_IP"); a.mov(13, 6)
    a.l32r(8, "L_REG"); a.callx8(8)
    a.l32r(8, "L_CONNECT"); a.callx8(8)
    a.mov(10, 2); a.l32r(8, "L_TCP"); a.callx8(8)
    a.retw(); a.align()

    # WIFI_EVENT_STA_DISCONNECTED: wait 2 s and reconnect, give up after 32 tries
    a.label("h_disc")
    a.entry(32)
    a.l32i(3, 2, 0); a.bgei32(3, "h_disc_done")
    a.addi(3, 3, 1); a.s32i(3, 2, 0); a.memw()
    a.movi(10, 200); a.l32r(8, "L_DELAY"); a.callx8(8)
    a.l32r(8, "L_CONNECT"); a.callx8(8)
    a.label("h_disc_done")
    a.retw(); a.align()

    # IP_EVENT_STA_GOT_IP: reset retry counter
    a.label("h_ip")
    a.entry(32)
    a.movi(3, 0); a.s32i(3, 2, 0); a.memw()
    a.retw(); a.align()

    lits.update(H_DISC=a.labels["h_disc"], H_IP=a.labels["h_ip"], BLOB=a.labels["blob"])
    for k, v in lits.items():
        o = a.labels["L_" + k] - base
        a.b[o:o + 4] = struct.pack("<I", v)
    a.resolve()
    return bytes(a.b), a.labels


def main():
    src, dst, ssid, pwd = sys.argv[1], sys.argv[2], sys.argv[3].encode(), sys.argv[4].encode()
    assert 0 < len(ssid) <= 32 and 8 <= len(pwd) <= 63, "ssid 1-32, password 8-63 chars"
    d = open(src, "rb").read()
    if hashlib.sha256(d).hexdigest() != ORIGINAL_SHA256:
        sys.exit("input is not the original 0C03_4.bin (SHA-256 mismatch) - refusing to patch")
    hdr = bytearray(d[:24]); n = d[1]
    segs, off = [], 24
    for _ in range(n):
        addr, ln = struct.unpack_from("<II", d, off)
        segs.append([addr, bytearray(d[off + 8:off + 8 + ln])]); off += 8 + ln
    def loc(v):
        for s in segs:
            if s[0] <= v < s[0] + len(s[1]): return s, v - s[0]
        raise ValueError(hex(v))
    for v, exp in EXPECT.items():
        s, o = loc(v)
        assert bytes(s[1][o:o + len(exp)]) == exp, f"unexpected bytes at {v:#x}: not 0C03_4?"
    irom = next(s for s in segs if s[0] == 0x400d0020)
    base = irom[0] + len(irom[1]); assert base % 4 == 0
    code, labels = build_code(base, ssid, pwd)
    irom[1] += code
    for v, new in [(SET_MODE_IMM, b"\x3a"), (DHCPS_GUARD, b"\x38"),
                   (LIT_EVLOOP, struct.pack("<I", labels["hookA"])),
                   (LIT_TCPTASK, struct.pack("<I", labels["hookB"]))]:
        s, o = loc(v); s[1][o:o + len(new)] = new
    out = bytearray(hdr)
    csum = 0xEF
    for addr, data in segs:
        out += struct.pack("<II", addr, len(data)) + data
        for x in data: csum ^= x
    while len(out) % 16 != 15: out += b"\0"
    out.append(csum)
    if hdr[23] == 1:
        out += hashlib.sha256(out).digest()
    open(dst, "wb").write(out)
    print(f"code @ {base:#x} ({len(code)} bytes): " +
          ", ".join(f"{k}={labels[k]:#x}" for k in ("hookA", "hookB", "h_disc", "h_ip", "blob")))
    print(f"wrote {dst}: {len(out)} bytes")


if __name__ == "__main__":
    main()
