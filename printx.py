"""
printx.py - talk directly to an Evebot Print X over Wi-Fi (TCP 192.168.4.1:8266).

Protocol (from captures of the PrinterX app):
  51            -> name ("EVEBOT_xxxx\\0")          heartbeat / hello
  5E            -> firmware/version block
  5A            -> 4A A1                            ready check
  54 LLLLLLLL F M 00 -> 54 A1                       start swath: L = byte count (BE),
                                                    F = A1 first / A2 following / A3 last swath,
                                                    M = 01 mono, 00 color
  <L raw bytes> -> 14 A1 (received) ... 18 A1 (swath printed, send next)

Mono swath = 195300 bytes = 21700 blocks of 9 bytes.
  blank block: 07 07 07 07 07 07 07 07 00
  black block: 00 00 07 07 00 08 0F 0F 10   (both taken verbatim from app traffic)

Usage:
  python printx.py info
  python printx.py replay [BLANK ...] job7.bin ...    send captured swaths as-is (BLANK = empty swath)
  python printx.py bar START END [--lead 1]           black blocks START..END-1, after --lead blank swaths
  python printx.py blank [--swaths N]                only blank swaths (safe transport test)
  python printx.py print picture.png [--color] [--dry-run] [--mirror] [--width-mm 120]
  python printx.py ota ...   (prefer flash_ota.py in theNorr/printx-firmware)
  python printx.py --host 192.168.1.55 info          (printer on your LAN after the firmware patch)

See README.md and docs/ for details.
"""
import argparse, socket, sys, threading, time

HOST, PORT = "192.168.4.1", 8266
HDR = bytes.fromhex("6aa6ab")
BLOCKS = 21700
BLANK = bytes.fromhex("070707070707070700")
BLACK = bytes.fromhex("000007070008 0f0f10".replace(" ", ""))
assert len(BLANK) == 9 and len(BLACK) == 9


class Printer:
    def __init__(self, host=HOST, port=PORT):
        self.s = socket.create_connection((host, port), timeout=10)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.hb_on = True
        self.alive = True
        threading.Thread(target=self._heartbeat, daemon=True).start()

    # --- low level -------------------------------------------------------
    def send(self, b):
        with self.lock:
            self.s.sendall(b)

    def cmd(self, c, extra=b""):
        self.send(HDR + bytes([c]) + extra)

    def _heartbeat(self):
        while self.alive:
            time.sleep(1.5)
            if self.hb_on:
                try:
                    self.cmd(0x51)
                except OSError:
                    return

    def _fill(self, timeout):
        self.s.settimeout(timeout)
        try:
            d = self.s.recv(4096)
        except socket.timeout:
            return False
        if not d:
            raise ConnectionError("printer closed the connection")
        self.buf += d
        return True

    def _pop_frame(self):
        """Return one frame (bytes after the 3-byte header) or None."""
        i = self.buf.find(HDR)
        if i < 0:
            return None
        nxt = self.buf.find(HDR, i + 3)
        if nxt < 0:
            # last frame in buffer: accept if it looks complete
            body = bytes(self.buf[i + 3:])
            c = body[:1]
            if not c:
                return None
            if c == b"\x51" and not body.endswith(b"\x00"):
                return None
            if c == b"\x5e" and len(body) < 9:
                return None
            if c in (b"\x4a", b"\x54", b"\x14", b"\x18") and len(body) < 2:
                return None
            del self.buf[:]
            return body
        body = bytes(self.buf[i + 3:nxt])
        del self.buf[:nxt]
        return body

    def wait(self, code, timeout=30, verbose=True):
        """Wait for a frame starting with `code`, ignore heartbeat replies."""
        end = time.time() + timeout
        while True:
            while True:
                f = self._pop_frame()
                if f is None:
                    break
                if f[0] == 0x51:
                    continue
                if verbose:
                    print(f"  <- {f.hex(' ')}")
                if f[0] == code:
                    return f
            left = end - time.time()
            if left <= 0:
                raise TimeoutError(f"no {code:02x} reply within {timeout}s")
            self._fill(min(left, 1.0))

    def close(self):
        self.alive = False
        self.s.close()

    # --- high level ------------------------------------------------------
    def info(self):
        self.hb_on = False
        self.cmd(0x51)
        name = None
        self.buf.clear()
        end = time.time() + 5
        while time.time() < end:
            self._fill(0.5)
            i = self.buf.find(HDR + b"\x51")
            if i >= 0 and b"\x00" in self.buf[i + 4:]:
                j = self.buf.index(b"\x00", i + 4)
                name = self.buf[i + 4:j].decode(errors="replace")
                break
        self.buf.clear()
        self.cmd(0x5E)
        ver = self.wait(0x5E, 5, verbose=False)
        self.hb_on = True
        return name, ver[1:].hex(" ")

    def print_swaths(self, swaths, mono=True, pass_timeout=120, cancel=None, log=print, extra=0):
        """Send swaths one by one. The printer prints each swath while the user sweeps
        it over the paper and answers 18 when done. `cancel()` is polled between swaths;
        when it returns True an empty last swath (A3) is sent so the job ends cleanly."""
        padded = len(swaths) == 1
        if padded:   # a job must end with an A3 swath
            swaths = list(swaths) + [blank_swath() if mono else blank_color_swath()]
        log("-> 5A (ready?)")
        self.cmd(0x5A)
        self.wait(0x4A, 10, verbose=False)
        last = len(swaths) - 1
        mode = 0x01 if mono else 0x00
        for n, data in enumerate(swaths):
            cancelled = n > 0 and cancel is not None and cancel()
            if cancelled:
                data = blank_swath() if mono else bytes(blank_color_swath())
            # A1 = first swath, A2 = following, A3 = last (ends the job, seen in app traffic)
            flag = 0xA1 if n == 0 else (0xA3 if (n == last or cancelled) else 0xA2)
            log(f"-> swath {n + 1}/{len(swaths)}: {len(data)} bytes" + (" (cancel)" if cancelled else ""))
            self.hb_on = False
            self.cmd(0x54, len(data).to_bytes(4, "big") + bytes([flag, mode, extra]))
            self.wait(0x54, 10, verbose=False)
            t = time.time()
            self.send(data)
            self.wait(0x14, 60, verbose=False)
            log(f"   sent in {time.time() - t:.1f}s, waiting for print pass...")
            self.hb_on = True
            # the empty end-of-job swath needs no sweep and the printer doesn't confirm it
            is_pad = (padded and n == last) or cancelled
            try:
                self.wait(0x18, 3 if is_pad else pass_timeout, verbose=False)
            except TimeoutError:
                if flag != 0xA3:
                    raise
                log("   (no 18 after last swath)")
            if cancelled:
                log("cancelled")
                return False
        log("done")
        return True


def blank_swath():
    return BLANK * BLOCKS


def blank_color_swath():
    import numpy as np
    return encode_color(np.zeros((3, CROWS, CNCOL), np.uint8), True)


def _open(src, mode):
    """src may be a path, a file object or a PIL image."""
    from PIL import Image
    im = src if hasattr(src, "convert") and hasattr(src, "size") else Image.open(src)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    return im.convert(mode)


def bar_swath(a, b):
    a, b = max(0, a), min(BLOCKS, b)
    return BLANK * a + BLACK * (b - a) + BLANK * (BLOCKS - b)


# ---------------------------------------------------------------- image encoder
# Mono swath layout (verified byte-exact against PrinterX app traffic):
#   block 0 blank, then 1549 columns x 14 blocks, then 13 blank blocks (21700 total).
#   Each column = 168 nozzle rows = 12 bands x 14 rows. Within a column the 14
#   blocks are stored bottom-up (reversed). Each block carries 12 fire bits:
#   byte 0,1,4,5 bits 0..2, active low (0 = fire). Flags: bit3 of bytes 5..7 set
#   if anything fires in bytes 0/1, bit4 of byte 8 set if anything fires in 4/5.
#   Band order top->bottom uses fire-bit index j = group*3+bit:
ORDER = [0, 3, 1, 4, 2, 5, 6, 9, 7, 10, 8, 11]
GBYTE = [0, 1, 4, 5]
NCOL = 1549
ROWS = 168


def encode_mono(rows):
    """rows: list of 168 bytes-like/lists, each NCOL long, 1 = ink."""
    blocks = bytearray(BLANK * BLOCKS)
    for c in range(NCOL):
        for k in range(14):
            fire = [0] * 12
            for n, j in enumerate(ORDER):
                fire[j] = rows[n * 14 + k][c]
            if not any(fire):
                continue
            pos = 1 + c * 14 + (13 - k)
            o = pos * 9
            for g, byte in enumerate(GBYTE):
                v = 7
                for b in range(3):
                    if fire[g * 3 + b]:
                        v &= ~(1 << b)
                blocks[o + byte] = v
            if any(fire[0:6]):
                for byte in (5, 6, 7):
                    blocks[o + byte] |= 0x08
            blocks[o + 8] = 0x10 if any(fire[6:12]) else 0x00
    return bytes(blocks)


def image_to_swaths(path, hdpi=214.0, vdpi=341.4, width_mm=None, dither=True,
                    mirror=False, flip_even=True, invert=False):
    from PIL import Image
    im = _open(path, "L")
    if invert:
        from PIL import ImageOps
        im = ImageOps.invert(im)
    w, h = im.size
    cols = NCOL if width_mm is None else min(NCOL, round(width_mm / 25.4 * hdpi))
    nrows = max(1, round(h * cols / w * vdpi / hdpi))
    im = im.resize((cols, nrows), Image.LANCZOS)
    bw = im.convert("1") if dither else im.point(lambda v: 255 if v >= 128 else 0, "1")
    px = bw.load()
    nsw = (nrows + ROWS - 1) // ROWS
    swaths = []
    for s in range(nsw):
        rows = []
        for r in range(ROWS):
            y = s * ROWS + r
            line = [0] * NCOL
            if y < nrows:
                for x in range(cols):
                    if px[x, y] == 0:
                        line[x] = 1
            rows.append(line)
        flip = mirror ^ (flip_even and s % 2 == 0)
        if flip:
            rows = [r[::-1] for r in rows]
        swaths.append(encode_mono(rows))
    # drop trailing blank swaths
    blank = BLANK * BLOCKS
    while len(swaths) > 1 and swaths[-1] == blank:
        swaths.pop()
    return swaths, cols, nrows


# ---------------------------------------------------------------- A4 kit (mono)
# Captured from the PrinterX app with the printer in its A4 kit (2026-12-18): same swath
# format, but the kit feeds the paper by itself. Last header byte = density:
# 0 = low: ~14.2 mm paper feed per swath, wider than the 12.5 mm head -> white gaps,
# 1 = high: ~7.1 mm feed per swath, every area is printed twice.
# Measured: 772 columns = 90 mm (~218 dpi across); 168 nozzle rows = 12.5 mm (341.4 dpi).
# The app steps 84 raster rows per swath in high mode (= 6.25 mm, not 7.1), which prints
# every line twice, 0.85 mm apart. layout="physical" puts each nozzle row where it really
# lands on the paper instead, so the two passes overlap exactly.
KIT_HDPI = 218.0
KIT_FEED_MM = {"low": 14.22, "high": 7.11}


def image_to_kit_swaths(path, width_mm=None, density="high", hdpi=KIT_HDPI, vdpi=341.4,
                        dither=True, flip_even=True, layout="physical"):
    """Image -> swaths for the A4 kit."""
    from PIL import Image
    im = _open(path, "L")
    w, h = im.size
    if layout == "app":                  # exactly like the PrinterX app
        vdpi, step = 300.0, {"low": 168, "high": 84}[density]
    else:
        step = KIT_FEED_MM[density] / 25.4 * vdpi    # raster rows per paper feed
    cols = NCOL if width_mm is None else min(NCOL, round(width_mm / 25.4 * hdpi))
    nrows = max(1, round(h * cols / w * vdpi / hdpi))
    im = im.resize((cols, nrows), Image.LANCZOS)
    bw = im.convert("1") if dither else im.point(lambda v: 255 if v >= 128 else 0, "1")
    px = bw.load()
    nsw = max(1, int((nrows - 1) // step) + 1)
    swaths = []
    for s in range(nsw):
        top = round(s * step)
        rows = []
        for r in range(ROWS):
            y = top + r
            line = [0] * NCOL
            if y < nrows:
                for x in range(cols):
                    if px[x, y] == 0:
                        line[x] = 1
            rows.append(line)
        if flip_even and s % 2 == 0:
            rows = [r[::-1] for r in rows]
        swaths.append(encode_mono(rows))
    return swaths, cols, nrows


# ---------------------------------------------------------------- color encoder
# Color swath (verified byte-exact against 42 app swaths): 1564 columns x 14 blocks,
# 197064 bytes, mode byte 00. In each block bytes 0..7 bits 0/1/2 = Yellow/Magenta/Cyan
# (active low). Every color has 98 nozzle rows; row n of color b sits in
# byte (n+7)//14, block k = (K0[b] + 5n) % 14 of its column. Flags: bit3 of bytes
# 5..7 = anything fires in bytes 0..3, bit4 of byte 8 = anything fires at all.
# Colour banks are 7 columns apart: Y at x, M at x+7, C at x+14 (+16 lead columns).
CNCOL = 1564
CROWS = 98
CBLOCKS = CNCOL * 14
K0 = {0: 7, 1: 4, 2: 1}
CLEAD = 16
CWIDTH = 1520          # same printable width as the app


def encode_color(planes, forward=True):
    """planes: numpy uint8 array (3, 98, CNCOL) for Y, M, C; 1 = ink."""
    import numpy as np
    if not forward:
        planes = planes[:, :, ::-1]
    d = np.full((CNCOL, 14, 9), 7, np.uint8)
    d[:, :, 8] = 0
    for bit in range(3):
        for n in range(CROWS):
            by, k = (n + 7) // 14, (K0[bit] + 5 * n) % 14
            d[:, k, by] &= ~(planes[bit, n].astype(np.uint8) << bit)
    fire = (d[:, :, :8] & 7) != 7
    f3 = fire[:, :, 0:4].any(2)
    f4 = fire.any(2)
    for by in (5, 6, 7):
        d[:, :, by] |= (f3 * 8).astype(np.uint8)
    d[:, :, 8] = (f4 * 16).astype(np.uint8)
    return d.tobytes()


def image_to_color_swaths(path, hdpi=214.0, vdpi=305.0, width_mm=None, dither=True,
                          lead_swath=True):
    import numpy as np
    from PIL import Image
    im = _open(path, "RGB")
    w, h = im.size
    cols = CWIDTH if width_mm is None else min(CWIDTH, round(width_mm / 25.4 * hdpi))
    nrows = max(1, round(h * cols / w * vdpi / hdpi))
    im = im.resize((cols, nrows), Image.LANCZOS)
    chans = im.split()                      # R, G, B  ->  C = 255-R, M = 255-G, Y = 255-B
    planes_img = []
    for ch in (chans[2], chans[1], chans[0]):   # Y, M, C order (bit 0, 1, 2)
        ink = ch.point(lambda v: 255 - v)
        inv = ink.point(lambda v: 255 - v)      # white = no ink
        bw = inv.convert("1") if dither else inv.point(lambda v: 255 if v >= 128 else 0, "1")
        planes_img.append((np.array(bw, dtype=np.uint8) == 0).astype(np.uint8))
    nsw = (nrows + CROWS - 1) // CROWS
    off = (0, 7, 14)
    swaths = []
    blank = None
    if lead_swath:
        z = np.zeros((3, CROWS, CNCOL), np.uint8)
        blank = encode_color(z, True)
    for s in range(nsw):
        P = np.zeros((3, CROWS, CNCOL), np.uint8)
        for b in range(3):
            part = planes_img[b][s * CROWS:(s + 1) * CROWS]
            x0 = CLEAD + off[b]
            P[b, :part.shape[0], x0:x0 + cols] = part
        idx = s + (1 if lead_swath else 0)
        swaths.append(encode_color(P, forward=(idx % 2 == 1)))
    if lead_swath:
        swaths.insert(0, blank)
    z = encode_color(np.zeros((3, CROWS, CNCOL), np.uint8), True)
    while len(swaths) > 1 and swaths[-1] == z:
        swaths.pop()
    return swaths, cols, nrows


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    r = sub.add_parser("replay"); r.add_argument("files", nargs="+")
    r.add_argument("--extra", type=int, default=0, help="last header byte (A4 kit: 1 = high density)")
    b = sub.add_parser("bar"); b.add_argument("start", type=int); b.add_argument("end", type=int)
    b.add_argument("--swaths", type=int, default=1)
    b.add_argument("--lead", type=int, default=1, help="blank swaths before the bar (app always starts blank)")
    k = sub.add_parser("blank"); k.add_argument("--swaths", type=int, default=1)
    o = sub.add_parser("ota", help="let the printer join a 2.4 GHz Wi-Fi and flash firmware from URL")
    o.add_argument("--ssid", required=True); o.add_argument("--pwd", required=True)
    o.add_argument("--url", required=True, help="http://<pc-lan-ip>:8000/0C03_4.bin")
    o.add_argument("--yes", action="store_true", help="skip confirmation")
    i = sub.add_parser("print"); i.add_argument("image")
    i.add_argument("--hdpi", type=float, default=214.0, help="columns per inch along travel")
    i.add_argument("--vdpi", type=float, default=341.4, help="nozzle rows per inch (12.5 mm per swath)")
    i.add_argument("--width-mm", type=float, default=None, help="print width (default: full swath)")
    i.add_argument("--no-dither", action="store_true")
    i.add_argument("--mirror", action="store_true", help="mirror the whole image")
    i.add_argument("--no-alternate", action="store_true", help="do not reverse every other swath")
    i.add_argument("--dry-run", action="store_true", help="encode only, do not print")
    i.add_argument("--color", action="store_true", help="print in color (tri-color cartridge)")
    i.add_argument("--a4kit", action="store_true", help="printer sits in the A4 kit (mono)")
    i.add_argument("--density", choices=["high", "low"], default="high", help="A4 kit density")
    i.add_argument("--kit-layout", choices=["physical", "app"], default="physical",
                   help="A4 kit: rows where they land (physical) or like the PrinterX app")
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()

    if args.cmd == "print" and args.color:
        vd = args.vdpi if args.vdpi != 341.4 else 305.0
        sw, cols, nrows = image_to_color_swaths(args.image, args.hdpi, vd, args.width_mm,
                                                not args.no_dither)
    elif args.cmd == "print" and args.a4kit:
        sw, cols, nrows = image_to_kit_swaths(args.image, args.width_mm, args.density,
                                              dither=not args.no_dither, layout=args.kit_layout)
    elif args.cmd == "print":
        sw, cols, nrows = image_to_swaths(args.image, args.hdpi, args.vdpi, args.width_mm,
                                          not args.no_dither, args.mirror, not args.no_alternate)
    if args.cmd == "print":
        print(f"{args.image}: {cols} columns x {nrows} rows -> {len(sw)} swaths"
              f" ({'color' if args.color else 'mono'})")
        if args.dry_run:
            return
    p = Printer(args.host, args.port)
    try:
        name, ver = p.info()
        print(f"Connected: {name}  version block: {ver}")
        if args.cmd == "info":
            return
        if args.cmd == "ota":
            # cmd 0x5C (from firmware 0C03_4): [len ssid][len pwd] ssid pwd [len url] url
            # The printer switches to STA mode, joins the network and runs esp_https_ota(url),
            # then reboots (back to AP mode) whether the download worked or not.
            ss, pw, url = args.ssid.encode(), args.pwd.encode(), args.url.encode() + b"\0"
            pkt = HDR + bytes([0x5C, len(ss), len(pw)]) + ss + pw + bytes([len(url)]) + url
            if len(pkt) > 127:
                sys.exit(f"command too long ({len(pkt)} > 127 bytes): shorten ssid/password/url")
            print(f"OTA: join '{args.ssid}', download {args.url}")
            if not args.yes and input("Type YES to start: ").strip() != "YES":
                sys.exit("aborted")
            p.hb_on = False
            p.send(pkt)
            print("sent. The printer now leaves its own Wi-Fi, downloads and reboots (~1 min).")
            try:
                p.wait(0x5C, 40)
            except Exception as e:
                print(f"(no 5C reply, expected when the AP goes down: {e.__class__.__name__})")
            return
        if args.cmd == "replay":
            import glob
            files = [g for f in args.files for g in (sorted(glob.glob(f)) or [f])]  # Windows: no shell globbing
            sw = [blank_swath() if f.upper() == "BLANK" else open(f, "rb").read() for f in files]
        elif args.cmd == "print":
            pass
        elif args.cmd == "bar":
            sw = [blank_swath()] * args.lead + [bar_swath(args.start, args.end)] + [blank_swath()] * (args.swaths - 1)
        else:
            sw = [blank_swath()] * args.swaths
        color = args.cmd == "print" and args.color
        want = CBLOCKS * 9 if color else BLOCKS * 9
        for s in sw:
            if len(s) != want:
                sys.exit(f"swath has {len(s)} bytes, expected {want}")
        if len(sw) == 1:   # always end with an A3 swath
            sw.append(encode_color(__import__("numpy").zeros((3, CROWS, CNCOL), "uint8"))
                      if color else blank_swath())
        kit = args.cmd == "print" and args.a4kit
        extra = (1 if kit and args.density == "high" else 0) if args.cmd == "print" else getattr(args, "extra", 0)
        p.print_swaths(sw, mono=not color, extra=extra)
    finally:
        p.close()


if __name__ == "__main__":
    main()
