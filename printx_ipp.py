"""
printx_ipp.py - make an Evebot Print X show up as a normal network printer.

Runs a small IPP Everywhere / AirPrint print server on your PC (or any always-on
machine) and forwards every job to the Print X over Wi-Fi using printx.py.
Windows, Android, iOS/macOS and Linux all have built-in drivers for IPP Everywhere,
so you can print from Word, Photopea, a browser, the gallery app, ... without any
vendor app or driver.

    pip install pillow numpy zeroconf          (zeroconf = auto-discovery, optional)
    pip install pypdfium2                      (optional: accept PDF jobs directly)
    python printx_ipp.py --printer 192.168.1.55 --cartridge black

Then add the printer:
  * Windows: Settings > Printers & scanners > Add device (it appears as "Evebot Print X"),
    or "Add manually" > "Add a printer using an IP address or hostname" >
    type "IPP Device" and the URL  http://<this-pc-ip>:8631/ipp/print
  * Android: it shows up in the system print dialog via the Default Print Service.
  * iOS/macOS: AirPrint (same network).

The Print X is a handheld printer: after you press Print, hold it on the paper and sweep
it once per swath (12.5 mm strip), like in the app. The server waits for each pass.

Everything here is written from scratch from the IPP RFCs (8010/8011) and PWG 5100.x;
no vendor code.
"""
import argparse, io, os, queue, socket, struct, sys, threading, time, traceback, uuid, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import printx

VERSION = "0.1"

# ------------------------------------------------------------------ IPP encoding
# value tags
T_OP, T_JOB, T_END, T_PRN, T_UNSUP = 0x01, 0x02, 0x03, 0x04, 0x05
UNSUPPORTED_VALUE, UNKNOWN, NOVALUE = 0x10, 0x12, 0x13
INTEGER, BOOLEAN, ENUM = 0x21, 0x22, 0x23
OCTETS, DATETIME, RESOLUTION, RANGE, BEGCOL = 0x30, 0x31, 0x32, 0x33, 0x34
TEXTLANG, NAMELANG, ENDCOL = 0x35, 0x36, 0x37
TEXT, NAME, KEYWORD, URI, URISCHEME, CHARSET, LANG, MIME, MEMBER = (
    0x41, 0x42, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4A)

# operations
OP_PRINT_JOB, OP_VALIDATE_JOB, OP_CREATE_JOB, OP_SEND_DOCUMENT = 0x02, 0x04, 0x05, 0x06
OP_CANCEL_JOB, OP_GET_JOB_ATTRS, OP_GET_JOBS, OP_GET_PRINTER_ATTRS = 0x08, 0x09, 0x0A, 0x0B
OP_CANCEL_MY_JOBS, OP_CLOSE_JOB, OP_IDENTIFY = 0x39, 0x3B, 0x3C
OPERATIONS = [OP_PRINT_JOB, OP_VALIDATE_JOB, OP_CREATE_JOB, OP_SEND_DOCUMENT, OP_CANCEL_JOB,
              OP_GET_JOB_ATTRS, OP_GET_JOBS, OP_GET_PRINTER_ATTRS, OP_CANCEL_MY_JOBS,
              OP_CLOSE_JOB, OP_IDENTIFY]

# status codes
OK, OK_IGNORED = 0x0000, 0x0001
BAD_REQUEST, NOT_FOUND, NOT_POSSIBLE = 0x0400, 0x0406, 0x0404
FORMAT_UNSUPPORTED, ATTR_UNSUPPORTED = 0x040A, 0x040B
OP_UNSUPPORTED, VERSION_UNSUPPORTED, INTERNAL = 0x0501, 0x0503, 0x0500

# job states
J_PENDING, J_HELD, J_PROCESSING, J_STOPPED, J_CANCELED, J_ABORTED, J_COMPLETED = 3, 4, 5, 6, 7, 8, 9
P_IDLE, P_PROCESSING, P_STOPPED = 3, 4, 5


class Col(list):
    """A collection value: list of (tag, name, values) members."""


def a(tag, name, *values):
    return (tag, name, list(values))


def _enc_value(tag, v):
    if isinstance(v, Col):
        return b""  # handled by caller
    if tag in (INTEGER, ENUM):
        return struct.pack(">i", v)
    if tag == BOOLEAN:
        return b"\x01" if v else b"\x00"
    if tag == RESOLUTION:
        x, y, unit = v
        return struct.pack(">iib", x, y, unit)
    if tag == RANGE:
        return struct.pack(">ii", *v)
    if tag == DATETIME:
        t = time.gmtime(v)
        return struct.pack(">HBBBBBBcBB", t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour,
                           t.tm_min, t.tm_sec, 0, b"+", 0, 0)
    if tag in (NOVALUE, UNKNOWN, UNSUPPORTED_VALUE):
        return b""
    if isinstance(v, bytes):
        return v
    return str(v).encode("utf-8")


def _enc_attr(tag, name, values, out):
    for i, v in enumerate(values):
        n = name.encode() if i == 0 else b""
        if isinstance(v, Col):
            out += struct.pack(">BH", BEGCOL, len(n)) + n + b"\x00\x00"
            for mtag, mname, mvals in v:
                mn = mname.encode()
                out += struct.pack(">BH", MEMBER, 0) + struct.pack(">H", len(mn)) + mn
                _enc_attr(mtag, "", mvals, out)
            out += struct.pack(">BHH", ENDCOL, 0, 0)
        else:
            d = _enc_value(tag, v)
            out += struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(d)) + d


def encode_response(version, status, request_id, groups):
    out = bytearray(struct.pack(">BBHI", version[0], version[1], status, request_id))
    for gtag, attrs in groups:
        out.append(gtag)
        for tag, name, values in attrs:
            _enc_attr(tag, name, values, out)
    out.append(T_END)
    return bytes(out)


def _dec_value(tag, d):
    if tag in (INTEGER, ENUM) and len(d) == 4:
        return struct.unpack(">i", d)[0]
    if tag == BOOLEAN and len(d) == 1:
        return d[0] != 0
    if tag == RESOLUTION and len(d) == 9:
        return struct.unpack(">iib", d)
    if tag == RANGE and len(d) == 8:
        return struct.unpack(">ii", d)
    if tag in (TEXTLANG, NAMELANG) and len(d) >= 4:
        ln = struct.unpack(">H", d[:2])[0]
        return d[4 + ln:].decode("utf-8", "replace")
    if tag >= 0x40:
        return d.decode("utf-8", "replace")
    return d


class Request:
    def __init__(self, data):
        if len(data) < 9:
            raise ValueError("short IPP request")
        self.version = (data[0], data[1])
        self.op, self.request_id = struct.unpack(">HI", data[2:8])
        self.groups = []          # list of (group_tag, {name: [values]})
        self.tags = {}            # name -> value tag of first value
        p = 8
        cur = None
        stack = []                # collections in progress: (dict, member_name)
        member = last_member = None
        last_name = None
        while p < len(data):
            tag = data[p]
            p += 1
            if tag == T_END:
                break
            if tag < 0x10:        # delimiter: new group
                cur = {}
                self.groups.append((tag, cur))
                last_name = None
                continue
            nl = struct.unpack(">H", data[p:p + 2])[0]
            name = data[p + 2:p + 2 + nl].decode("utf-8", "replace")
            p += 2 + nl
            vl = struct.unpack(">H", data[p:p + 2])[0]
            val = data[p + 2:p + 2 + vl]
            p += 2 + vl
            if cur is None:
                raise ValueError("attribute outside group")
            target = stack[-1][0] if stack else cur
            if tag == MEMBER:
                member = last_member = val.decode("utf-8", "replace")
                continue
            key = (member or last_member) if stack else (name or last_name)
            if stack:
                member = None
            else:
                last_name = key
                if name:
                    self.tags[name] = tag
            if tag == BEGCOL:
                new = {}
                target.setdefault(key, []).append(new)
                stack.append((new, key))
                member = None
                continue
            if tag == ENDCOL:
                if stack:
                    stack.pop()
                continue
            target.setdefault(key, []).append(_dec_value(tag, val))
        self.document = data[p:]

    def group(self, gtag):
        for t, d in self.groups:
            if t == gtag:
                return d
        return {}

    def op_attr(self, name, default=None):
        v = self.group(T_OP).get(name)
        return v[0] if v else default

    def job_attr(self, name, default=None):
        v = self.group(T_JOB).get(name)
        return v[0] if v else default


# ------------------------------------------------------------------ raster decoders
def _unpack_lines(f, width, height, bpp, white):
    """PWG/URF run-length decoding into raw scanlines (bytes)."""
    bpl = width * bpp
    out = bytearray()
    y = 0
    read = f.read
    while y < height:
        rep = read(1)
        if not rep:
            break
        rep = rep[0] + 1
        line = bytearray()
        while len(line) < bpl:
            c = read(1)
            if not c:
                break
            c = c[0]
            if c == 128:                       # rest of the line is white
                line += white * ((bpl - len(line)) // bpp)
            elif c < 128:                      # next pixel repeated c+1 times
                line += read(bpp) * (c + 1)
            else:                              # 257-c literal pixels
                line += read((257 - c) * bpp)
        line = bytes(line[:bpl]).ljust(bpl, white[:1])
        for _ in range(min(rep, height - y)):
            out += line
        y += rep
    return bytes(out)


def decode_pwg(data):
    from PIL import Image
    f = io.BytesIO(data)
    if f.read(4) != b"RaS2":
        raise ValueError("not PWG raster")
    pages = []
    while True:
        h = f.read(1796)
        if len(h) < 1796:
            break
        xres, yres = struct.unpack(">II", h[276:284])
        width, height = struct.unpack(">II", h[372:380])
        bpc, bpp_bits = struct.unpack(">II", h[384:392])
        cspace = struct.unpack(">I", h[400:404])[0]
        if bpp_bits == 1:                      # black_1 / sgray_1, 8 pixels per byte
            wb = (width + 7) // 8
            fill = b"\x00" if cspace == 3 else b"\xff"
            raw = _unpack_lines(f, wb, height, 1, fill).ljust(wb * height, fill)
            im = Image.frombytes("1", (width, height), raw).convert("L")
            if cspace == 3:                        # black_1: 1 = ink
                from PIL import ImageOps
                im = ImageOps.invert(im)
            pages.append((im, xres or 300, yres or 300))
            continue
        bpp = bpp_bits // 8
        if bpc != 8 or bpp not in (1, 3):
            raise ValueError(f"unsupported PWG raster {bpc} bpc / {bpp_bits} bpp")
        white = b"\xff" * bpp if cspace in (18, 19, 1, 20) else b"\x00" * bpp
        raw = _unpack_lines(f, width, height, bpp, white)
        mode = "L" if bpp == 1 else "RGB"
        im = Image.frombytes(mode, (width, height), raw.ljust(width * height * bpp, white[:1]))
        if cspace == 3 and mode == "L":           # black-is-1 gray
            from PIL import ImageOps
            im = ImageOps.invert(im)
        pages.append((im, xres or 300, yres or 300))
    return pages


def decode_urf(data):
    from PIL import Image
    f = io.BytesIO(data)
    if f.read(8) != b"UNIRAST\x00":
        raise ValueError("not URF")
    npages = struct.unpack(">I", f.read(4))[0]
    pages = []
    for _ in range(npages or 1 << 30):
        h = f.read(32)
        if len(h) < 32:
            break
        bpp_bits = h[0]
        width, height, dpi = struct.unpack(">III", h[12:24])
        bpp = bpp_bits // 8
        if bpp not in (1, 3):
            raise ValueError(f"unsupported URF {bpp_bits} bpp")
        white = b"\xff" * bpp
        raw = _unpack_lines(f, width, height, bpp, white)
        mode = "L" if bpp == 1 else "RGB"
        pages.append((Image.frombytes(mode, (width, height), raw.ljust(width * height * bpp, b"\xff")),
                      dpi or 300, dpi or 300))
    return pages


def decode_image(data):
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    dpi = im.info.get("dpi", (0, 0))
    xd = float(dpi[0] or 0)
    yd = float(dpi[1] or 0) or xd
    # phone photos say 72 dpi: treat <=96 as "no real size", fit to width later
    if xd <= 96:
        xd = yd = 0
    return [(im, xd, yd)]


def decode_pdf(data, dpi=300):
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(data)
    pages = []
    for i in range(len(pdf)):
        page = pdf[i]
        im = page.render(scale=dpi / 72).to_pil()
        pages.append((im, dpi, dpi))
    return pages


def have_pdf():
    try:
        import pypdfium2  # noqa: F401
        return True
    except ImportError:
        return False


def sniff(data):
    if data[:4] == b"RaS2":
        return "image/pwg-raster"
    if data[:8] == b"UNIRAST\x00":
        return "image/urf"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return None


def decode_document(data, fmt):
    if fmt in (None, "application/octet-stream"):
        fmt = sniff(data)
    if fmt == "image/pwg-raster":
        return decode_pwg(data)
    if fmt == "image/urf":
        return decode_urf(data)
    if fmt == "application/pdf":
        return decode_pdf(data)
    if fmt in ("image/jpeg", "image/png"):
        return decode_image(data)
    raise ValueError(f"unsupported document format {fmt}")


# ------------------------------------------------------------------ page -> swaths
def trim(im, threshold=245):
    """Crop white margins. Returns None for an empty page."""
    from PIL import ImageOps
    g = im.convert("L")
    bbox = ImageOps.invert(g).point(lambda v: 255 if v > 255 - threshold else 0).getbbox()
    return im.crop(bbox) if bbox else None


def build_strip(pages, rgb, do_trim=True, gap_mm=5.0):
    """Turn decoded pages into one image (at a common dpi) + its physical width in mm.
    Pages are trimmed and stacked vertically: one long strip, printed as one job."""
    from PIL import Image
    mode = "RGB" if rgb else "L"
    parts = []
    for im, xd, yd in pages:
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            im = Image.alpha_composite(bg, im)
        im = im.convert(mode)
        if xd and yd and abs(xd - yd) > 0.5:          # make pixels square
            im = im.resize((im.width, max(1, round(im.height * xd / yd))), Image.LANCZOS)
        if do_trim:
            im = trim(im)
            if im is None:
                continue
        parts.append((im, xd))
    if not parts:
        return None, None
    # bring everything to the first page's dpi (or treat as "fit to width" when unknown)
    dpi = next((d for _, d in parts if d), 0)
    if dpi:
        parts = [(im if (not d or d == dpi) else im.resize(
            (max(1, round(im.width * dpi / d)), max(1, round(im.height * dpi / d))), Image.LANCZOS), d)
            for im, d in parts]
    width = max(im.width for im, _ in parts)
    gap = round(gap_mm / 25.4 * (dpi or 300)) if len(parts) > 1 else 0
    height = sum(im.height for im, _ in parts) + gap * (len(parts) - 1)
    strip = Image.new(mode, (width, height), "white")
    y = 0
    for im, _ in parts:
        strip.paste(im, (0, y))
        y += im.height + gap
    width_mm = width / dpi * 25.4 if dpi else None
    return strip, width_mm


# ------------------------------------------------------------------ jobs
class Job:
    def __init__(self, jid, name, user, fmt, color_mode):
        self.id = jid
        self.name = name or f"Job {jid}"
        self.user = user or "anonymous"
        self.format = fmt
        self.color_mode = color_mode
        self.state = J_PENDING
        self.reasons = ["none"]
        self.created = time.time()
        self.processing = None
        self.completed = None
        self.data = None
        self.cancel = False
        self.message = ""
        self.swaths_total = 0
        self.swaths_done = 0
        self.page_ranges = None


class PrintXServer:
    def __init__(self, args):
        self.args = args
        self.uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"printx-{args.name}-{args.printer}"))
        self.started = time.time()
        self.jobs = {}
        self.next_id = 1
        self.lock = threading.Lock()
        self.queue = queue.Queue()
        self.state = P_IDLE
        self.state_changed = time.time()
        self.state_reasons = ["none"]
        self.state_message = "Ready"
        self.host_ip = args.advertise_ip or local_ip(args.printer)
        self.pdf = have_pdf() and not args.no_pdf
        threading.Thread(target=self.worker, daemon=True).start()

    # -------------------------------------------------- formats
    @property
    def color(self):
        return self.args.cartridge == "color"

    def formats(self):
        f = ["application/octet-stream", "image/pwg-raster", "image/urf", "image/jpeg", "image/png"]
        if self.pdf:
            f.insert(1, "application/pdf")
        return f

    def uri(self, host=None):
        return f"ipp://{host or self.host_ip}:{self.args.port}/ipp/print"

    # -------------------------------------------------- printer attributes
    def printer_attrs(self, host=None):
        now = time.time()
        uptime = max(1, int(now - self.started))
        A4 = (21000, 29700)
        LETTER = (21590, 27940)
        STRIP = (18000, 29700)   # matches the physical print width

        def media_col(size, name, src=False):
            m = Col([a(BEGCOL, "media-size", Col([a(INTEGER, "x-dimension", size[0]),
                                                   a(INTEGER, "y-dimension", size[1])])),
                     a(KEYWORD, "media-size-name", name),
                     a(INTEGER, "media-top-margin", 0), a(INTEGER, "media-bottom-margin", 0),
                     a(INTEGER, "media-left-margin", 0), a(INTEGER, "media-right-margin", 0),
                     a(KEYWORD, "media-source", "main"), a(KEYWORD, "media-type", "stationery")])
            return m

        media = [("iso_a4_210x297mm", A4), ("na_letter_8.5x11in", LETTER),
                 ("om_printx_180x297mm", STRIP), ("iso_a5_148x210mm", (14800, 21000)),
                 ("iso_a6_105x148mm", (10500, 14800))]
        default_media = self.args.media
        dm = dict(media).get(default_media, A4)
        cm = ["auto", "monochrome", "color"] if self.color else ["auto", "monochrome"]
        urf = ["V1.4", "CP1", "W8", "RS300", "MT1"] + (["SRGB24"] if self.color else [])
        pwg_types = ["black_1", "sgray_8"] + (["srgb_8"] if self.color else [])
        state_msg = self.state_message
        attrs = [
            a(CHARSET, "charset-configured", "utf-8"),
            a(CHARSET, "charset-supported", "utf-8"),
            a(LANG, "natural-language-configured", "en"),
            a(LANG, "generated-natural-language-supported", "en"),
            a(KEYWORD, "compression-supported", "none", "gzip", "deflate"),
            a(MIME, "document-format-default", "application/octet-stream"),
            a(MIME, "document-format-supported", *self.formats()),
            a(KEYWORD, "ipp-versions-supported", "1.1", "2.0"),
            a(KEYWORD, "ipp-features-supported", "ipp-everywhere"),
            a(ENUM, "operations-supported", *OPERATIONS),
            a(URI, "printer-uri-supported", self.uri(host)),
            a(KEYWORD, "uri-security-supported", "none"),
            a(KEYWORD, "uri-authentication-supported", "none"),
            a(NAME, "printer-name", self.args.name),
            a(TEXT, "printer-info", self.args.name),
            a(TEXT, "printer-location", self.args.location),
            a(TEXT, "printer-make-and-model", "Evebot Print X"),
            a(TEXT, "printer-device-id",
              "MFG:Evebot;MDL:Print X;CMD:PWGRaster,URF,JPEG,PNG" + (",PDF" if self.pdf else "") + ";"),
            a(URI, "printer-more-info", f"http://{host or self.host_ip}:{self.args.port}/"),
            a(URI, "printer-supply-info-uri", f"http://{host or self.host_ip}:{self.args.port}/"),
            a(URI, "printer-uuid", f"urn:uuid:{self.uuid}"),
            a(ENUM, "printer-state", self.state),
            a(KEYWORD, "printer-state-reasons", *self.state_reasons),
            a(TEXT, "printer-state-message", state_msg),
            a(BOOLEAN, "printer-is-accepting-jobs", True),
            a(INTEGER, "queued-job-count", sum(1 for j in self.jobs.values() if j.state in (J_PENDING, J_PROCESSING))),
            a(INTEGER, "printer-up-time", uptime),
            a(DATETIME, "printer-current-time", now),
            a(INTEGER, "printer-config-change-time", 1),
            a(KEYWORD, "pdl-override-supported", "attempted"),
            a(KEYWORD, "printer-kind", "document", "photo", "label"),
            a(KEYWORD, "multiple-document-handling-supported", "separate-documents-uncollated-copies"),
            a(BOOLEAN, "multiple-document-jobs-supported", False),
            a(INTEGER, "multiple-operation-time-out", 60),
            a(KEYWORD, "multiple-operation-time-out-action", "process-job"),
            a(KEYWORD, "job-creation-attributes-supported", "copies", "media", "media-col",
              "print-color-mode", "print-quality", "printer-resolution", "sides",
              "orientation-requested", "print-scaling", "job-name", "page-ranges"),
            a(KEYWORD, "which-jobs-supported", "completed", "not-completed", "all"),
            a(BOOLEAN, "color-supported", self.color),
            a(KEYWORD, "print-color-mode-supported", *cm),
            a(KEYWORD, "print-color-mode-default", "color" if self.color else "monochrome"),
            a(KEYWORD, "output-mode-supported", *(["color", "monochrome"] if self.color else ["monochrome"])),
            a(RANGE, "copies-supported", (1, 1)),
            a(INTEGER, "copies-default", 1),
            a(KEYWORD, "media-supported", *[n for n, _ in media]),
            a(KEYWORD, "media-default", default_media),
            a(KEYWORD, "media-ready", default_media),
            a(KEYWORD, "media-col-supported", "media-size", "media-size-name", "media-top-margin",
              "media-bottom-margin", "media-left-margin", "media-right-margin", "media-source", "media-type"),
            a(BEGCOL, "media-col-default", media_col(dm, default_media)),
            a(BEGCOL, "media-col-ready", media_col(dm, default_media)),
            a(BEGCOL, "media-col-database", *[media_col(s, n) for n, s in media]),
            a(BEGCOL, "media-size-supported", *[Col([a(INTEGER, "x-dimension", s[0]),
                                                      a(INTEGER, "y-dimension", s[1])]) for _, s in media]),
            a(INTEGER, "media-top-margin-supported", 0),
            a(INTEGER, "media-bottom-margin-supported", 0),
            a(INTEGER, "media-left-margin-supported", 0),
            a(INTEGER, "media-right-margin-supported", 0),
            a(KEYWORD, "media-source-supported", "main"),
            a(KEYWORD, "media-type-supported", "stationery", "labels", "photographic"),
            a(KEYWORD, "output-bin-supported", "face-up"),
            a(KEYWORD, "output-bin-default", "face-up"),
            a(INTEGER, "pages-per-minute", 1),
            *([a(INTEGER, "pages-per-minute-color", 1)] if self.color else []),
            a(KEYWORD, "sides-supported", "one-sided"),
            a(KEYWORD, "sides-default", "one-sided"),
            a(ENUM, "orientation-requested-supported", 3, 4, 5, 6),
            a(ENUM, "orientation-requested-default", 3),
            a(ENUM, "print-quality-supported", 4),
            a(ENUM, "print-quality-default", 4),
            a(RESOLUTION, "printer-resolution-supported", (300, 300, 3)),
            a(RESOLUTION, "printer-resolution-default", (300, 300, 3)),
            a(KEYWORD, "print-scaling-supported", "auto", "auto-fit", "fit", "fill", "none"),
            a(KEYWORD, "print-scaling-default", "auto"),
            a(RESOLUTION, "pwg-raster-document-resolution-supported", (300, 300, 3)),
            a(KEYWORD, "pwg-raster-document-sheet-back", "normal"),
            a(KEYWORD, "pwg-raster-document-type-supported", *pwg_types),
            a(KEYWORD, "urf-supported", *urf),
            a(KEYWORD, "job-sheets-supported", "none"),
            a(KEYWORD, "job-sheets-default", "none"),
            a(KEYWORD, "printer-get-attributes-supported", "document-format"),
            a(KEYWORD, "identify-actions-supported", "display"),
            a(ENUM, "finishings-supported", 3),
            a(ENUM, "finishings-default", 3),
            a(KEYWORD, "job-hold-until-supported", "no-hold"),
            a(KEYWORD, "job-hold-until-default", "no-hold"),
            a(TEXT, "printer-firmware-string-version", f"printx_ipp {VERSION}"),
            a(KEYWORD, "identify-actions-default", "display"),
            a(BOOLEAN, "job-ids-supported", True),
            a(BOOLEAN, "preferred-attributes-supported", False),
            a(KEYWORD, "overrides-supported", "document-number", "pages"),
            a(BOOLEAN, "page-ranges-supported", True),
            a(KEYWORD, "print-content-optimize-supported", "auto", "graphic", "photo", "text",
              "text-and-graphic"),
            a(KEYWORD, "print-content-optimize-default", "auto"),
            a(KEYWORD, "print-rendering-intent-supported", "auto", "perceptual"),
            a(KEYWORD, "print-rendering-intent-default", "auto"),
            a(DATETIME, "printer-config-change-date-time", self.started),
            a(UNKNOWN, "printer-geo-location", None),
            a(TEXT, "printer-organization", ""),
            a(TEXT, "printer-organizational-unit", ""),
            a(DATETIME, "printer-state-change-date-time", self.state_changed),
            a(INTEGER, "printer-state-change-time", max(1, int(self.state_changed - self.started))),
            a(OCTETS, "printer-supply",
              ("index=1;class=supplyThatIsConsumed;type=inkCartridge;unit=percent;maxcapacity=100;"
               f"level=-2;colorantname={'multi-color' if self.color else 'black'};").encode()),
            a(TEXT, "printer-supply-description",
              "Tri-color ink cartridge" if self.color else "Black ink cartridge"),
            a(URI, "printer-icons", f"http://{host or self.host_ip}:{self.args.port}/icon.png"),
        ]
        return attrs

    # -------------------------------------------------- job attributes
    def job_attrs(self, j, host=None):
        attrs = [
            a(URI, "job-uri", f"{self.uri(host)}/{j.id}"),
            a(INTEGER, "job-id", j.id),
            a(ENUM, "job-state", j.state),
            a(KEYWORD, "job-state-reasons", *j.reasons),
            a(TEXT, "job-state-message", j.message or {J_PENDING: "Waiting", J_PROCESSING: "Printing",
                                                        J_COMPLETED: "Done", J_CANCELED: "Canceled",
                                                        J_ABORTED: "Failed"}.get(j.state, "")),
            a(URI, "job-printer-uri", self.uri(host)),
            a(NAME, "job-name", j.name),
            a(NAME, "job-originating-user-name", j.user),
            a(INTEGER, "time-at-creation", int(j.created - self.started)),
            a(INTEGER, "job-printer-up-time", max(1, int(time.time() - self.started))),
            a(INTEGER, "job-impressions-completed", j.swaths_done),
        ]
        if j.processing:
            attrs.append(a(INTEGER, "time-at-processing", int(j.processing - self.started)))
        else:
            attrs.append(a(NOVALUE, "time-at-processing", None))
        if j.completed:
            attrs.append(a(INTEGER, "time-at-completed", int(j.completed - self.started)))
        else:
            attrs.append(a(NOVALUE, "time-at-completed", None))
        return attrs

    # -------------------------------------------------- worker
    def worker(self):
        while True:
            j = self.queue.get()
            if j.cancel:
                continue
            try:
                self.run_job(j)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                j.state = J_ABORTED
                j.reasons = ["aborted-by-system"]
                j.message = str(e)[:200]
                self.state_reasons = ["none"]
            finally:
                j.completed = time.time()
                j.data = None
                self.state = P_IDLE
                self.state_changed = time.time()
                self.state_message = "Ready"

    def log(self, j, msg):
        print(f"[job {j.id}] {msg}", flush=True)
        j.message = msg.strip()[:120]

    def run_job(self, j):
        j.state = J_PROCESSING
        j.reasons = ["job-printing"]
        j.processing = time.time()
        self.state = P_PROCESSING
        self.state_changed = time.time()
        self.state_message = f"Job {j.id}: {j.name}"
        pages = decode_document(j.data, j.format)
        if j.page_ranges:
            pages = [pg for n, pg in enumerate(pages, 1)
                     if any(lo <= n <= hi for lo, hi in j.page_ranges)]
        rgb = self.color and j.color_mode != "monochrome"
        # A colour cartridge can still print greyscale jobs (composite CMY black)
        use_color_encoder = self.color
        strip, width_mm = build_strip(pages, rgb=use_color_encoder, do_trim=not self.args.no_trim)
        if strip is None:
            self.log(j, "empty document, nothing to print")
            j.state = J_COMPLETED
            j.reasons = ["job-completed-successfully"]
            return
        if use_color_encoder and not rgb:
            strip = strip.convert("L").convert("RGB")
        max_mm = self.args.max_width_mm
        if width_mm is None or self.args.fit or width_mm > max_mm:
            width_mm = max_mm
        self.log(j, f"{len(pages)} page(s) -> {strip.width}x{strip.height}px, {width_mm:.0f} mm wide, "
                    f"{'colour' if use_color_encoder else 'mono'}")
        if use_color_encoder:
            swaths, cols, rows = printx.image_to_color_swaths(strip, width_mm=width_mm)
        else:
            swaths, cols, rows = printx.image_to_swaths(strip, width_mm=width_mm)
        j.swaths_total = len(swaths)
        if self.args.save_swaths:
            os.makedirs(self.args.save_swaths, exist_ok=True)
            strip.save(os.path.join(self.args.save_swaths, f"job{j.id}.png"))
            for n, s in enumerate(swaths):
                with open(os.path.join(self.args.save_swaths, f"job{j.id}_{n:03d}.bin"), "wb") as f:
                    f.write(s)
        if self.args.dry_run:
            self.log(j, f"dry run: {len(swaths)} swaths encoded, not sent")
            j.state = J_COMPLETED
            j.reasons = ["job-completed-successfully"]
            return
        self.log(j, f"{len(swaths)} swaths - sweep the printer over the paper now")
        self.state_message = f"Sweep the printer: {len(swaths)} passes"
        p = printx.Printer(self.args.printer, self.args.printer_port)
        try:
            done = 0

            def log(m):
                nonlocal done
                if m.startswith("-> swath"):
                    done += 1
                    j.swaths_done = done - 1
                    self.state_message = f"Job {j.id}: pass {done}/{len(swaths)}"
                self.log(j, m)
            ok = p.print_swaths(swaths, mono=not use_color_encoder,
                                pass_timeout=self.args.pass_timeout,
                                cancel=lambda: j.cancel, log=log)
        finally:
            p.close()
        j.swaths_done = len(swaths) if ok else j.swaths_done
        if ok:
            j.state = J_COMPLETED
            j.reasons = ["job-completed-successfully"]
            self.log(j, "printed")
        else:
            j.state = J_CANCELED
            j.reasons = ["job-canceled-by-user"]

    # -------------------------------------------------- IPP dispatcher
    def handle(self, req, host):
        op = req.op
        hdr = [a(CHARSET, "attributes-charset", "utf-8"), a(LANG, "attributes-natural-language", "en")]
        version = req.version if req.version[0] in (1, 2) else (2, 0)
        if req.version[0] not in (1, 2):
            return encode_response((2, 0), VERSION_UNSUPPORTED, req.request_id, [(T_OP, hdr)])

        def resp(status, *groups, msg=None):
            h = list(hdr)
            if msg:
                h.append(a(TEXT, "status-message", msg))
            return encode_response(version, status, req.request_id, [(T_OP, h)] + list(groups))

        opg = req.group(T_OP)
        first = list(opg.keys())[:2]
        if (req.request_id == 0 or not req.groups or req.groups[0][0] != T_OP
                or first != ["attributes-charset", "attributes-natural-language"]):
            return resp(BAD_REQUEST, msg="Bad request header")
        if "printer-uri" not in opg and "job-uri" not in opg:
            return resp(BAD_REQUEST, msg="Missing printer-uri")

        if op == OP_GET_PRINTER_ATTRS:
            want = req.group(T_OP).get("requested-attributes", ["all"])
            attrs = self.printer_attrs(host)
            groups = {"all", "printer-description", "job-template", "media-col-database",
                      "printer-defaults", "printer-status", "printer-configuration"}
            if not groups.intersection(want):
                attrs = [x for x in attrs if x[1] in want]
            return resp(OK, (T_PRN, attrs))

        if op in (OP_PRINT_JOB, OP_VALIDATE_JOB, OP_CREATE_JOB):
            fmt = req.op_attr("document-format") or "application/octet-stream"
            if fmt not in self.formats():
                return resp(FORMAT_UNSUPPORTED, (T_UNSUP, [a(MIME, "document-format", fmt)]),
                            msg=f"Unsupported format {fmt}")
            if op == OP_VALIDATE_JOB:
                return resp(OK)
            with self.lock:
                jid = self.next_id
                self.next_id += 1
            j = Job(jid, req.op_attr("job-name"), req.op_attr("requesting-user-name"), fmt,
                    req.job_attr("print-color-mode", "auto"))
            j.page_ranges = req.group(T_JOB).get("page-ranges")
            self.jobs[jid] = j
            self._trim_history()
            if op == OP_PRINT_JOB:
                j.data = self._decompress(req.document, req.op_attr("compression", "none"))
                if j.format in (None, "application/octet-stream") and not sniff(j.data):
                    j.state = J_ABORTED
                    j.reasons = ["document-format-error"]
                    return resp(FORMAT_UNSUPPORTED, msg="Could not detect document format")
                print(f"[job {jid}] received '{j.name}' from {j.user}: {fmt}, {len(j.data)} bytes", flush=True)
                self.queue.put(j)
            else:
                j.reasons = ["job-incoming"]
                print(f"[job {jid}] created '{j.name}' from {j.user}", flush=True)
            return resp(OK, (T_JOB, [x for x in self.job_attrs(j, host)
                                     if x[1] in ("job-id", "job-uri", "job-state", "job-state-reasons",
                                                 "job-state-message")]))

        if op in (OP_SEND_DOCUMENT, OP_CANCEL_JOB, OP_GET_JOB_ATTRS, OP_CLOSE_JOB):
            jid = req.op_attr("job-id")
            if jid is None:
                ju = req.op_attr("job-uri", "")
                try:
                    jid = int(str(ju).rstrip("/").rsplit("/", 1)[-1])
                except ValueError:
                    jid = None
            j = self.jobs.get(jid)
            if j is None:
                return resp(NOT_FOUND, msg="No such job")
            if op == OP_SEND_DOCUMENT:
                if req.op_attr("last-document") is None:
                    return resp(BAD_REQUEST, msg="Missing last-document")
                if j.data is not None or j.state != J_PENDING:
                    return resp(NOT_POSSIBLE, msg="Job already has a document")
                fmt = req.op_attr("document-format") or j.format
                if fmt not in self.formats():
                    return resp(FORMAT_UNSUPPORTED, msg=f"Unsupported format {fmt}")
                j.format = fmt
                j.data = self._decompress(req.document, req.op_attr("compression", "none"))
                j.reasons = ["none"]
                print(f"[job {jid}] document: {fmt}, {len(j.data)} bytes", flush=True)
                self.queue.put(j)
                return resp(OK, (T_JOB, self.job_attrs(j, host)[:5]))
            if op == OP_CLOSE_JOB:
                return resp(OK, (T_JOB, self.job_attrs(j, host)[:5]))
            if op == OP_CANCEL_JOB:
                if j.state in (J_COMPLETED, J_CANCELED, J_ABORTED):
                    return resp(NOT_POSSIBLE, msg="Job is already finished")
                j.cancel = True
                if j.state == J_PENDING:
                    j.state = J_CANCELED
                    j.reasons = ["job-canceled-by-user"]
                    j.completed = time.time()
                print(f"[job {jid}] cancel requested", flush=True)
                return resp(OK)
            return resp(OK, (T_JOB, self._filter(self.job_attrs(j, host), req)))

        if op == OP_IDENTIFY:
            print("Identify-Printer requested", flush=True)
            return resp(OK)

        if op == OP_CANCEL_MY_JOBS:
            me = req.op_attr("requesting-user-name", "anonymous")
            for x in self.jobs.values():
                if x.user == me and x.state in (J_PENDING, J_PROCESSING):
                    x.cancel = True
                    if x.state == J_PENDING:
                        x.state, x.reasons, x.completed = J_CANCELED, ["job-canceled-by-user"], time.time()
            return resp(OK)

        if op == OP_GET_JOBS:
            which = req.op_attr("which-jobs", "not-completed")
            done = (J_CANCELED, J_ABORTED, J_COMPLETED)
            jobs = sorted(self.jobs.values(), key=lambda x: -x.id)
            if which == "completed":
                jobs = [x for x in jobs if x.state in done]
            elif which == "not-completed":
                jobs = [x for x in jobs if x.state not in done]
            ids = req.group(T_OP).get("job-ids")
            if ids:
                jobs = [x for x in jobs if x.id in ids]
            if req.op_attr("my-jobs"):
                me = req.op_attr("requesting-user-name", "anonymous")
                jobs = [x for x in jobs if x.user == me]
            limit = req.op_attr("limit")
            if limit:
                jobs = jobs[:limit]
            want = req.group(T_OP).get("requested-attributes", ["job-id", "job-uri"])
            groups = []
            for x in jobs:
                attrs = self.job_attrs(x, host)
                if "all" not in want:
                    attrs = [y for y in attrs if y[1] in want] or attrs[:2]
                groups.append((T_JOB, attrs))
            return resp(OK, *groups)

        return resp(OP_UNSUPPORTED, msg=f"Operation 0x{op:04x} not supported")

    def _filter(self, attrs, req):
        want = req.group(T_OP).get("requested-attributes", ["all"])
        if "all" in want or "job-description" in want or "job-template" in want:
            return attrs
        return [x for x in attrs if x[1] in want] or attrs

    def _decompress(self, data, comp):
        if comp == "gzip":
            return zlib.decompress(data, 16 + zlib.MAX_WBITS)
        if comp == "deflate":
            return zlib.decompress(data, -zlib.MAX_WBITS)
        return data

    def _trim_history(self, keep=50):
        done = sorted((j for j in self.jobs.values() if j.state in (J_COMPLETED, J_CANCELED, J_ABORTED)),
                      key=lambda j: j.id)
        for j in done[:-keep]:
            del self.jobs[j.id]


# ------------------------------------------------------------------ HTTP
def read_body(h):
    if h.headers.get("Transfer-Encoding", "").lower() == "chunked":
        out = bytearray()
        while True:
            line = h.rfile.readline()
            size = int(line.split(b";")[0].strip() or b"0", 16)
            if size == 0:
                while h.rfile.readline() not in (b"\r\n", b"\n", b""):
                    pass
                return bytes(out)
            out += h.rfile.read(size)
            h.rfile.readline()
    n = int(h.headers.get("Content-Length", 0))
    return h.rfile.read(n) if n else b""


def make_handler(srv):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = f"printx_ipp/{VERSION}"

        def log_message(self, fmt, *args):
            if srv.args.verbose:
                sys.stderr.write("%s - %s\n" % (self.client_address[0], fmt % args))

        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/ipp":
                body = read_body(self)
                return self._send(400, "text/plain", b"expected application/ipp")
            body = read_body(self)
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]") or None
            try:
                req = Request(body)
            except Exception as e:  # noqa: BLE001
                return self._send(400, "text/plain", f"bad IPP request: {e}".encode())
            try:
                out = srv.handle(req, host)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                out = encode_response((2, 0), INTERNAL, req.request_id,
                                      [(T_OP, [a(CHARSET, "attributes-charset", "utf-8"),
                                               a(LANG, "attributes-natural-language", "en")])])
            if srv.args.verbose:
                print(f"IPP op 0x{req.op:04x} from {self.client_address[0]} -> {len(out)} bytes", flush=True)
            self._send(200, "application/ipp", out)

        def do_GET(self):
            if self.path.startswith("/icon"):
                return self._send(200, "image/png", icon_png())
            rows = "".join(
                f"<tr><td>{j.id}</td><td>{html_escape(j.name)}</td><td>{html_escape(j.user)}</td>"
                f"<td>{JOB_STATES.get(j.state, j.state)}</td><td>{html_escape(j.message)}</td></tr>"
                for j in sorted(srv.jobs.values(), key=lambda x: -x.id))
            page = f"""<!doctype html><meta charset=utf-8><title>{html_escape(srv.args.name)}</title>
<style>body{{font:15px system-ui;margin:2em;max-width:52em}}td,th{{padding:.3em .8em;text-align:left}}
code{{background:#eee;padding:.1em .3em}}</style>
<h1>{html_escape(srv.args.name)}</h1>
<p>Status: <b>{html_escape(srv.state_message)}</b><br>Print X: <code>{srv.args.printer}:{srv.args.printer_port}</code>,
cartridge: <b>{srv.args.cartridge}</b><br>Printer URI: <code>{srv.uri(self.headers.get('Host','').rsplit(':',1)[0] or None)}</code></p>
<table><tr><th>Job</th><th>Name</th><th>User</th><th>State</th><th>Info</th></tr>{rows}</table>
<p><small>printx_ipp {VERSION} - <a href="https://github.com/theNorr/printx-liberated">printx-liberated</a></small></p>"""
            self._send(200, "text/html; charset=utf-8", page.encode())

    return H


JOB_STATES = {J_PENDING: "pending", J_HELD: "held", J_PROCESSING: "printing", J_STOPPED: "stopped",
              J_CANCELED: "canceled", J_ABORTED: "failed", J_COMPLETED: "completed"}


def html_escape(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_ICON = None


def icon_png():
    global _ICON
    if _ICON is None:
        from PIL import Image, ImageDraw
        im = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((14, 34, 114, 94), 18, fill=(40, 44, 52, 255))
        d.rectangle((30, 94, 98, 100), fill=(0, 170, 200, 255))
        d.ellipse((92, 50, 102, 60), fill=(80, 200, 120, 255))
        b = io.BytesIO()
        im.save(b, "PNG")
        _ICON = b.getvalue()
    return _ICON


# ------------------------------------------------------------------ mDNS
def local_ip(towards):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((towards, 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def advertise(srv):
    try:
        from zeroconf import IPVersion, ServiceInfo, Zeroconf
    except ImportError:
        print("zeroconf not installed: no auto-discovery (pip install zeroconf). "
              f"Add the printer manually with {srv.uri()}")
        return None
    args = srv.args
    props = {
        "txtvers": "1", "qtotal": "1", "rp": "ipp/print", "ty": "Evebot Print X",
        "product": "(Evebot Print X)", "note": args.location, "priority": "50",
        "pdl": ",".join(srv.formats()), "Color": "T" if srv.color else "F", "Duplex": "F",
        "Copies": "F", "Collate": "F", "Staple": "F", "Bind": "F", "Punch": "F", "Sort": "F",
        "Fax": "F", "Scan": "F", "Transparent": "T", "Binary": "T", "TBCP": "F",
        "URF": "V1.4,CP1,W8,RS300,MT1" + (",SRGB24" if srv.color else ""),
        "UUID": srv.uuid, "adminurl": f"http://{srv.host_ip}:{args.port}/",
        "kind": "document,photo,label", "PaperMax": "legal-A4", "mopria-certified": "2.0",
        "usb_MFG": "Evebot", "usb_MDL": "Print X", "print_wfds": "T",
    }
    name = f"{args.name}._ipp._tcp.local."
    zc = Zeroconf(ip_version=IPVersion.V4Only)
    host = f"printx-{srv.uuid[:8]}.local."
    # Registering the AirPrint subtype also publishes the plain _ipp._tcp record.
    try:
        info = ServiceInfo("_universal._sub._ipp._tcp.local.", name,
                           addresses=[socket.inet_aton(srv.host_ip)], port=args.port,
                           properties=props, server=host)
        zc.register_service(info, allow_name_change=True)
    except Exception as e:  # noqa: BLE001
        print(f"mDNS registration failed: {e}. Add the printer manually with {srv.uri()}")
        return zc
    print(f"Advertised via mDNS/DNS-SD as '{args.name}' (IPP Everywhere + AirPrint)")
    return zc


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="IPP Everywhere / AirPrint bridge for the Evebot Print X")
    ap.add_argument("--printer", default=printx.HOST, help="Print X address (default %(default)s)")
    ap.add_argument("--printer-port", type=int, default=printx.PORT)
    ap.add_argument("--cartridge", choices=["black", "color"], default="black",
                    help="which cartridge is installed: decides mono or colour printing")
    ap.add_argument("--port", type=int, default=8631, help="IPP port to listen on (default %(default)s)")
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--name", default="Evebot Print X", help="printer name shown to clients")
    ap.add_argument("--location", default="", help="free text location")
    ap.add_argument("--media", default="iso_a4_210x297mm",
                    choices=["iso_a4_210x297mm", "na_letter_8.5x11in", "om_printx_180x297mm"],
                    help="default paper size reported to clients")
    ap.add_argument("--max-width-mm", type=float, default=180.0,
                    help="widest print the head can sweep (default %(default)s)")
    ap.add_argument("--fit", action="store_true",
                    help="always scale to --max-width-mm (default: keep real size when it fits)")
    ap.add_argument("--no-trim", action="store_true", help="do not crop white page margins")
    ap.add_argument("--pass-timeout", type=float, default=300,
                    help="seconds to wait for each sweep before giving up (default %(default)s)")
    ap.add_argument("--advertise-ip", default=None, help="IP to advertise (default: auto)")
    ap.add_argument("--no-mdns", action="store_true", help="do not advertise via mDNS")
    ap.add_argument("--no-pdf", action="store_true", help="do not offer PDF even if pypdfium2 is installed")
    ap.add_argument("--dry-run", action="store_true", help="accept and encode jobs but do not print")
    ap.add_argument("--save-swaths", metavar="DIR", help="save the rendered strip and swaths of each job")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    srv = PrintXServer(args)
    httpd = ThreadingHTTPServer((args.bind, args.port), make_handler(srv))
    httpd.daemon_threads = True
    print(f"printx_ipp {VERSION}: {srv.uri()}  ->  Print X at {args.printer}:{args.printer_port} "
          f"({args.cartridge} cartridge{', dry run' if args.dry_run else ''})")
    print(f"Formats: {', '.join(srv.formats()[1:])}")
    print(f"Status page: http://{srv.host_ip}:{args.port}/")
    zc = None if args.no_mdns else advertise(srv)
    print("Ctrl+C to stop.", flush=True)
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    t.start()
    try:
        while t.is_alive():
            t.join(0.5)          # short joins keep Ctrl+C working on Windows
    except KeyboardInterrupt:
        print("stopping...")
    finally:
        if zc:
            try:
                zc.unregister_all_services()
                zc.close()
            except Exception:  # noqa: BLE001
                pass
        httpd.shutdown()


if __name__ == "__main__":
    main()
