"""
printx_proxy.py - logging TCP proxy between the PrinterX app and an Evebot Print X.

An app patched with `legacy/patch_apk.py --proxy-ip 192.168.4.9` (theNorr/printx-firmware) connects to 192.168.4.9:8266.
Give this PC the static IP 192.168.4.9 on the EVEBOT_xxxx Wi-Fi and run:

    python printx_proxy.py                  (printer on its own AP, 192.168.4.1)
    python printx_proxy.py 192.168.1.55     (printer on your LAN after printx-firmware)

Everything is forwarded to the printer at 192.168.4.1:8266 and logged as hex
to printx_log_<timestamp>.txt (plus the raw bytes per direction in .bin files).
Stop with Ctrl+C.
"""
import socket, threading, time, datetime, sys

LISTEN = ("0.0.0.0", 8266)
# printer address: first argument, default the printer's own AP
PRINTER = (sys.argv[1] if len(sys.argv) > 1 else "192.168.4.1", 8266)

stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
log = open(f"printx_log_{stamp}.txt", "w", encoding="utf-8")
raw = {"APP->PRN": open(f"printx_app2prn_{stamp}.bin", "wb"),
       "PRN->APP": open(f"printx_prn2app_{stamp}.bin", "wb")}
lock = threading.Lock()
t0 = time.time()


def write(direction, data):
    with lock:
        t = time.time() - t0
        line = f"{t:10.3f} {direction} {len(data):5d} {data.hex(' ')}"
        log.write(line + "\n"); log.flush()
        raw[direction].write(data); raw[direction].flush()
        short = data[:24].hex(" ") + (" ..." if len(data) > 24 else "")
        print(f"{t:8.3f} {direction} {len(data):5d}  {short}")


def pump(src, dst, direction):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            write(direction, data)
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(LISTEN)
    srv.listen(4)
    print(f"Listening on {LISTEN[0]}:{LISTEN[1]}, forwarding to {PRINTER[0]}:{PRINTER[1]}")
    print(f"Logging to {log.name}")
    srv.settimeout(0.5)  # lets Ctrl+C through on Windows
    while True:
        try:
            app, addr = srv.accept()
        except socket.timeout:
            continue
        app.settimeout(None)
        print(f"--- app connected from {addr[0]}:{addr[1]}")
        log.write(f"# connect {addr} at {time.time() - t0:.3f}\n")
        try:
            prn = socket.create_connection(PRINTER, timeout=5)
            prn.settimeout(None)
        except OSError as e:
            print(f"!!! could not reach printer: {e}")
            app.close()
            continue
        for s in (app, prn):
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=pump, args=(app, prn, "APP->PRN"), daemon=True).start()
        threading.Thread(target=pump, args=(prn, app, "PRN->APP"), daemon=True).start()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("stopped")
        sys.exit(0)
