#!/usr/bin/env python3
"""MRMS FLASH -> GRLevel2 placefile server.

Run it, then add a URL such as http://127.0.0.1:8765/ffg01.txt in the
GRLevel2 Placefile Manager. Open http://127.0.0.1:8765/ for the full list.

On Windows a "FLASH Readout" window also opens. Click its button (or press F8),
then hover over the GR map to see the value under the mouse.

Requires: Python 3.8+, numpy, pillow
"""
import argparse, ctypes, gzip, io, math, re, struct, sys, threading, time, urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import numpy as np
from PIL import Image

BASE = "https://mrms.ncep.noaa.gov/2D/FLASH/{p}/MRMS_FLASH_{p}.latest.grib2.gz"
HOME = (36.984, -77.007)   # used when GR does not send a radar location (KAKQ)
STALE_MIN = 30             # data older than this is hidden, not drawn
MAX_RECTS = 30000          # above this the grid is coarsened (keeps GR responsive)
BLOCK_RECTS = 1500         # GR allows 10,000 points per Triangles block (6 per rectangle)

# (r, g, b) from lowest to highest class
RAMP = [(0, 190, 0), (255, 255, 0), (255, 150, 0), (255, 0, 0),
        (190, 0, 90), (255, 0, 255), (255, 255, 255)]

KINDS = {
    #  kind:    (class lower bounds, value formatter)
    "ffg":  ([0.50, 0.75, 1.00, 1.50, 2.00, 3.00], lambda v: "%.0f%% of FFG" % (v * 100)),
    "ari":  ([2, 5, 10, 25, 50, 100, 200],         lambda v: "%.0f yr ARI" % v),
    "unit": ([1, 2, 3, 5, 7, 10, 20],              lambda v: "%.1f m3/s/km2" % v),
    "flow": ([25, 50, 100, 250, 500, 1000, 2500],  lambda v: "%.0f m3/s" % v),
    "sat":  ([50, 60, 70, 80, 90, 95, 99],         lambda v: "%.0f%% soil sat" % v),
}

PRODUCTS = {}  # url name -> (NCEP directory, kind, title)
for h in ("01", "03", "06"):
    PRODUCTS["ffg" + h] = ("QPE_FFG%sH" % h, "ffg", "%dh QPE/FFG" % int(h))
PRODUCTS["ffgmax"] = ("QPE_FFGMAX", "ffg", "Max QPE/FFG")
PRODUCTS["ari30m"] = ("QPE_ARI30M", "ari", "30min QPE ARI")
for h in ("01", "03", "06", "12", "24"):
    PRODUCTS["ari" + h] = ("QPE_ARI%sH" % h, "ari", "%dh QPE ARI" % int(h))
PRODUCTS["arimax"] = ("QPE_ARIMAX", "ari", "Max QPE ARI")
for tag, model, pre in (("crest", "CREST", ""), ("sac", "SAC", "sac_"), ("hp", "HP", "hp_")):
    PRODUCTS[pre + "unitq"] = (model + "_MAXUNITSTREAMFLOW", "unit", model + " unit streamflow")
    PRODUCTS[pre + "streamflow"] = (model + "_MAXSTREAMFLOW", "flow", model + " streamflow")
    if model != "HP":
        PRODUCTS[pre + "soilsat"] = (model + "_MAXSOILSAT", "sat", model + " soil saturation")


# ---------------------------------------------------------------- GRIB2 -------
def _signed(b):
    """GRIB2 sign-and-magnitude integer."""
    n = int.from_bytes(b, "big")
    top = 1 << (len(b) * 8 - 1)
    return -(n - top) if n & top else n


def decode_grib2(buf):
    """Decode one MRMS lat/lon GRIB2 message (PNG or simple packing).
    Returns dict: data (north->south, west->east), lat0, lon0 (NW cell center),
    dlat, dlon, time (UTC)."""
    if buf[:4] != b"GRIB" or buf[7] != 2:
        raise ValueError("not a GRIB2 file")
    pos, sec = 16, {}
    while pos < len(buf) - 4 and buf[pos:pos + 4] != b"7777":
        n = int.from_bytes(buf[pos:pos + 4], "big")
        if n < 5:
            raise ValueError("corrupt GRIB2 section")
        sec[buf[pos + 4]] = buf[pos:pos + n]
        if buf[pos + 4] == 7:
            break
        pos += n
    s1, s3, s5, s7 = sec[1], sec[3], sec[5], sec[7]

    when = datetime(int.from_bytes(s1[12:14], "big"), s1[14], s1[15], s1[16],
                    s1[17], s1[18], tzinfo=timezone.utc)
    if int.from_bytes(s3[12:14], "big") != 0:
        raise ValueError("grid is not regular lat/lon")
    ni, nj = (int.from_bytes(s3[i:i + 4], "big") for i in (30, 34))
    la1, lo1 = _signed(s3[46:50]) / 1e6, _signed(s3[50:54]) / 1e6
    la2 = _signed(s3[55:59]) / 1e6
    di, dj = (int.from_bytes(s3[i:i + 4], "big") / 1e6 for i in (63, 67))
    scan = s3[71]

    template = int.from_bytes(s5[9:11], "big")
    ref = struct.unpack(">f", s5[11:15])[0]
    e, d, nbits = _signed(s5[15:17]), _signed(s5[17:19]), s5[19]
    if 6 in sec and sec[6][5] != 255:
        raise ValueError("bitmap sections are not supported")

    raw = s7[5:]
    if nbits == 0:
        x = np.zeros(ni * nj, np.float32)
    elif template in (41, 40010):                       # PNG
        im = np.asarray(Image.open(io.BytesIO(raw)))
        if nbits == 24:
            x = im[..., 0] * 65536.0 + im[..., 1] * 256.0 + im[..., 2]
        elif nbits == 32:
            x = im[..., 0] * 16777216.0 + im[..., 1] * 65536.0 + im[..., 2] * 256.0 + im[..., 3]
        else:
            x = im
    elif template == 0 and nbits in (8, 16, 32):        # simple packing
        x = np.frombuffer(raw, ">u%d" % (nbits // 8), count=ni * nj)
    else:
        raise ValueError("unsupported packing template 5.%d (%d bit)" % (template, nbits))

    data = np.asarray(x, np.float32).reshape(nj, ni)
    data = (data * np.float32(2.0 ** e) + np.float32(ref)) / np.float32(10.0 ** d)
    if scan & 0x40:                                     # stored south->north
        data = data[::-1]
    lon0 = lo1 - 360 if lo1 > 180 else lo1
    return dict(data=data, lat0=max(la1, la2), lon0=lon0, dlat=dj, dlon=di, time=when)


# ------------------------------------------------------------ placefile -------
def crop(g, lat, lon, radius_km):
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(math.cos(math.radians(lat)), 0.2))
    nj, ni = g["data"].shape
    j0 = max(0, int((g["lat0"] - (lat + dlat)) / g["dlat"]))
    j1 = min(nj, int((g["lat0"] - (lat - dlat)) / g["dlat"]) + 1)
    i0 = max(0, int((lon - dlon - g["lon0"]) / g["dlon"]))
    i1 = min(ni, int((lon + dlon - g["lon0"]) / g["dlon"]) + 1)
    if j1 <= j0 or i1 <= i0:
        return np.zeros((0, 0), np.float32), 0.0, 0.0
    return g["data"][j0:j1, i0:i1], g["lat0"] - j0 * g["dlat"], g["lon0"] + i0 * g["dlon"]


def rectangles(cls):
    """Merge equal-class cells into rectangles: (class, row0, row1, col0, col1)."""
    done, open_ = [], {}
    for r in range(cls.shape[0]):
        row = cls[r]
        edges = np.flatnonzero(np.diff(row)) + 1
        starts = np.concatenate(([0], edges))
        ends = np.concatenate((edges, [row.size]))
        keep = row[starts] > 0
        now = {}
        for a, b, c in zip(starts[keep].tolist(), ends[keep].tolist(), row[starts][keep].tolist()):
            now[(c, a, b)] = open_.pop((c, a, b), r)
        done += [(c, r0, r, a, b) for (c, a, b), r0 in open_.items()]
        open_ = now
    done += [(c, r0, cls.shape[0], a, b) for (c, a, b), r0 in open_.items()]
    return done


def coarsen(v, f):
    """Block maximum, so small intense cores are never averaged away."""
    nj, ni = v.shape
    v = np.pad(v, ((0, -nj % f), (0, -ni % f)), constant_values=-999)
    return v.reshape(v.shape[0] // f, f, v.shape[1] // f, f).max(axis=(1, 3))


def peaks(v, floor, count, spacing):
    """Highest values, at least `spacing` cells apart."""
    w = v.copy()
    out = []
    while len(out) < count and w.size:
        j, i = divmod(int(np.argmax(w)), w.shape[1])
        if not w[j, i] >= floor:
            break
        out.append((j, i, float(w[j, i])))
        w[max(0, j - spacing):j + spacing, max(0, i - spacing):i + spacing] = -999
    return out


def header(title, refresh=60):
    return ["; MRMS FLASH (NOAA/NSSL) placefile",
            'Title: %s' % title, "RefreshSeconds: %d" % refresh, "Threshold: 999",
            'Font: 1, 12, 1, "Arial"']


def build(g, name, lat, lon, radius_km, alpha, labels, minimum=None, now=None):
    _, kind, title = PRODUCTS[name]
    bounds, fmt = KINDS[kind]
    if minimum is not None:
        bounds = [minimum] + [b for b in bounds if b > minimum]
    stamp = g["time"].strftime("%H%MZ %m/%d")
    age = ((now or datetime.now(timezone.utc)) - g["time"]).total_seconds() / 60
    if age > STALE_MIN:
        return "\n".join(header("FLASH %s - STALE (%s), hidden" % (title, stamp))) + "\n"

    v, top, left = crop(g, lat, lon, radius_km)
    f = 1
    while True:
        w = coarsen(v, f) if f > 1 else v
        cls = np.searchsorted(np.array(bounds, np.float32), w, side="right").astype(np.uint8)
        # offset colors so the top class always matches the top of the ramp
        rects = rectangles(cls) if cls.size else []
        if len(rects) <= MAX_RECTS:
            break
        f *= 2
    dy, dx = g["dlat"] * f, g["dlon"] * f
    north, west = top + g["dlat"] / 2, left - g["dlon"] / 2

    note = "" if rects else " - nothing >= %s" % fmt(bounds[0])
    res = "" if f == 1 else " [%dkm max]" % f
    out = header("FLASH %s %s%s%s" % (title, stamp, res, note))
    if rects:
        skipped = len(KINDS[kind][0]) - len(bounds)     # keeps colors fixed with ?min=
        for k, (c, r0, r1, a, b) in enumerate(rects):
            if k % BLOCK_RECTS == 0:
                if k:
                    out.append("End:")
                out.append("Triangles:")
            col = RAMP[max(0, min(len(RAMP) - 1, c - 1 + skipped))]
            rgba = "%d,%d,%d,%d" % (col + (alpha,))
            n, s = north - r0 * dy, north - r1 * dy
            wst, est = west + a * dx, west + b * dx
            nw = "%.4f,%.4f,%s" % (n, wst, rgba)
            ne = "%.4f,%.4f,%s" % (n, est, rgba)
            sw = "%.4f,%.4f,%s" % (s, wst, rgba)
            se = "%.4f,%.4f,%s" % (s, est, rgba)
            out += [nw, ne, sw, ne, se, sw]
        out.append("End:")
        for j, i, val in peaks(w, bounds[0], labels, max(1, 25 // f)):
            out.append('Color: 255 255 255')
            out.append('Text: %.4f,%.4f,1,"%s","%s: %s\\nValid %s"' % (
                north - (j + 0.5) * dy, west + (i + 0.5) * dx,
                fmt(val).split()[0], title, fmt(val), stamp))
    return "\n".join(out) + "\n"


# ------------------------------------------------------------- readout -------
LATLON = re.compile(r"^\s*([-+]?\d{1,2}\.\d{3,})\s*,\s*([-+]?\d{1,3}\.\d{3,})\s*$")
ACTIVE_SEC = 600     # a placefile GR asked for this recently counts as turned on
AUTO = "Auto (placefiles on in GR)"


def cursor_latlon(parts):
    """GR's status bar has a field like '36.962250, -76.364586'."""
    for text in parts:
        m = LATLON.match(text)
        if m:
            lat, lon = float(m[1]), float(m[2])
            if abs(lat) <= 90 and abs(lon) <= 180:
                return lat, lon
    return None


def sample(g, lat, lon):
    """Grid value at a point, or None outside the grid / no data."""
    j = int(round((g["lat0"] - lat) / g["dlat"]))
    i = int(round((lon - g["lon0"]) / g["dlon"]))
    nj, ni = g["data"].shape
    if not (0 <= j < nj and 0 <= i < ni):
        return None
    v = float(g["data"][j, i])
    return v if v >= 0 else None


def readout_lines(cache, active, lat, lon, now=None, only=None):
    """only = one product name to show, instead of whatever GR has asked for."""
    now = now or datetime.now(timezone.utc)
    lines = []
    for name, seen in [(only, time.time())] if only else list(active.items()):
        _, kind, title = PRODUCTS[name]
        item = cache.items.get(PRODUCTS[name][0])
        if time.time() - seen > ACTIVE_SEC or not item:
            continue
        g = item[1]
        v = sample(g, lat, lon)
        old = (now - g["time"]).total_seconds() / 60 > STALE_MIN
        lines.append("%s: %s%s" % (title, "no data" if v is None else KINDS[kind][1](v),
                                   "  (STALE)" if old else ""))
    return lines


class GRWindow:
    """Reads the status bar of GRLevel2 / GR2Analyst (Windows only). Changes nothing."""

    def __init__(self):
        from ctypes import wintypes as w
        self.w = w
        self.u = ctypes.WinDLL("user32")
        self.k = ctypes.WinDLL("kernel32")
        P, S = ctypes.c_void_p, ctypes.c_size_t
        self.PROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        for fn, res, args in (
            (self.u.EnumWindows, w.BOOL, [self.PROC, w.LPARAM]),
            (self.u.EnumChildWindows, w.BOOL, [w.HWND, self.PROC, w.LPARAM]),
            (self.u.IsWindow, w.BOOL, [w.HWND]),
            (self.u.IsWindowVisible, w.BOOL, [w.HWND]),
            (self.u.GetClassNameW, ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
            (self.u.GetWindowThreadProcessId, w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
            (self.u.GetCursorPos, w.BOOL, [ctypes.POINTER(w.POINT)]),
            (self.u.WindowFromPoint, w.HWND, [w.POINT]),
            (self.u.GetAsyncKeyState, ctypes.c_short, [ctypes.c_int]),
            (self.u.SendMessageTimeoutW, P, [w.HWND, w.UINT, S, P, w.UINT, w.UINT, ctypes.POINTER(S)]),
            (self.k.OpenProcess, w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
            (self.k.CloseHandle, w.BOOL, [w.HANDLE]),
            (self.k.VirtualAllocEx, P, [w.HANDLE, P, S, w.DWORD, w.DWORD]),
            (self.k.VirtualFreeEx, w.BOOL, [w.HANDLE, P, S, w.DWORD]),
            (self.k.ReadProcessMemory, w.BOOL, [w.HANDLE, P, P, S, ctypes.POINTER(S)]),
            (self.k.QueryFullProcessImageNameW, w.BOOL,
             [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]),
        ):
            fn.restype, fn.argtypes = res, args
        self.bars = {}      # GR process id -> status bar handle

    def _pid(self, h):
        p = self.w.DWORD()
        self.u.GetWindowThreadProcessId(h, ctypes.byref(p))
        return p.value

    def _exe(self, pid):
        hp = self.k.OpenProcess(0x1000, False, pid)
        if not hp:
            return ""
        b, n = ctypes.create_unicode_buffer(1024), self.w.DWORD(1024)
        self.k.QueryFullProcessImageNameW(hp, 0, b, ctypes.byref(n))
        self.k.CloseHandle(hp)
        return b.value.replace("\\", "/").rsplit("/", 1)[-1].lower()

    def _send(self, h, msg, wp=0, lp=None):
        r = ctypes.c_size_t()
        ok = self.u.SendMessageTimeoutW(h, msg, wp, lp, 2, 200, ctypes.byref(r))
        return r.value if ok else 0

    def find(self):
        def child(c, _):
            b = ctypes.create_unicode_buffer(256)
            self.u.GetClassNameW(c, b, 256)
            if "statusbar" in b.value.lower():
                self.bars[self._pid(c)] = c
            return True

        def top(h, _):
            if self.u.IsWindowVisible(h) and re.match(r"gr(level2|level3|2analyst)", self._exe(self._pid(h))):
                self.u.EnumChildWindows(h, kid_cb, 0)
            return True
        kid_cb, top_cb = self.PROC(child), self.PROC(top)
        self.bars = {}
        self.u.EnumWindows(top_cb, 0)

    def pid_under_mouse(self):
        p = self.w.POINT()
        self.u.GetCursorPos(ctypes.byref(p))
        h = self.u.WindowFromPoint(p)
        return self._pid(h) if h else 0

    def parts(self, pid):
        """Text of every status bar field in that GR window."""
        bar = self.bars.get(pid)
        if not bar or not self.u.IsWindow(bar):
            return []
        n = min(self._send(bar, 0x406), 32)                 # SB_GETPARTS
        hp = self.k.OpenProcess(0x0400 | 0x0008 | 0x0010, False, pid)
        if not hp:
            return []
        out, size = [], 2048
        mem = self.k.VirtualAllocEx(hp, None, size, 0x3000, 0x04)
        try:
            for i in range(n if mem else 0):
                length = self._send(bar, 0x40C, i) & 0xFFFF  # SB_GETTEXTLENGTHW
                if not 0 < length < size // 2 - 1:
                    continue
                self._send(bar, 0x40D, i, mem)               # SB_GETTEXTW
                b, got = ctypes.create_unicode_buffer(length + 1), ctypes.c_size_t()
                self.k.ReadProcessMemory(hp, mem, b, length * 2, ctypes.byref(got))
                out.append(b.value)
        finally:
            if mem:
                self.k.VirtualFreeEx(hp, mem, 0, 0x8000)
            self.k.CloseHandle(hp)
        return out


def run_window(cache, active, gr=None):
    """Small always-on-top button; when on, a readout follows the mouse over GR."""
    import tkinter as tk
    if gr is None:
        ctypes.windll.user32.SetProcessDPIAware()
        gr = GRWindow()
    root = tk.Tk()
    root.title("FLASH Readout")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    tip = tk.Toplevel(root)
    tip.overrideredirect(True)
    tip.attributes("-topmost", True)
    tip.withdraw()
    text = tk.Label(tip, font=("Segoe UI", 11, "bold"), bg="#10161d", fg="#ffffff",
                    justify="left", padx=8, pady=4)
    text.pack()
    state = {"on": False, "key": False, "found": 0.0}

    def toggle():
        state["on"] = not state["on"]
        button.config(text="Readout ON (F8)" if state["on"] else "Readout OFF (F8)",
                      bg="#2e9e4f" if state["on"] else "#555555")
        status.config(text="")
        tip.withdraw()

    button = tk.Button(root, text="Readout OFF (F8)", command=toggle, width=22,
                       font=("Segoe UI", 12, "bold"), bg="#555555", fg="white")
    button.pack(padx=10, pady=(10, 4))
    status = tk.Label(root, font=("Segoe UI", 9))
    status.pack(pady=(0, 6))
    names = {p[2]: n for n, p in PRODUCTS.items()}
    choice = tk.StringVar(value=AUTO)
    picker = tk.OptionMenu(root, choice, AUTO, *names)
    picker.config(width=26)
    picker.pack(padx=10, pady=(0, 8))
    picked = {"name": None}
    choice.trace_add("write", lambda *_: picked.update(name=names.get(choice.get())))

    def load_picked():
        """Keep the picked product fresh even if GR never asks for it."""
        while True:
            if picked["name"]:
                try:
                    cache.get(PRODUCTS[picked["name"]][0])
                except Exception as exc:
                    print("Readout fetch failed: %s" % exc)
            time.sleep(2)           # cache.get only downloads once a minute

    threading.Thread(target=load_picked, daemon=True).start()

    def step():
        if not state["on"]:
            return
        pid = gr.pid_under_mouse()
        if pid not in gr.bars and time.time() - state["found"] > 2:
            state["found"] = time.time()
            gr.find()
        if pid not in gr.bars:
            tip.withdraw()
            status.config(text="Move the mouse over the radar map" if gr.bars else "GR radar program not found")
            return
        point = cursor_latlon(gr.parts(pid))
        if not point:
            tip.withdraw()
            status.config(text="No lat/lon in the GR status bar")
            return
        only = picked["name"]
        lines = readout_lines(cache, active, *point, only=only) or [
            "Loading..." if only else "Reload the FLASH placefile, or pick a product"]
        text.config(text="\n".join(lines))
        status.config(text="%.3f, %.3f" % point)
        tip.geometry("+%d+%d" % (root.winfo_pointerx() + 22, root.winfo_pointery() + 22))
        tip.deiconify()

    def poll():
        down = bool(gr.u.GetAsyncKeyState(0x77) & 0x8000)     # F8
        if down and not state["key"]:
            toggle()
        state["key"] = down
        try:
            step()
        except OSError as exc:
            status.config(text="Can't read GR: %s" % exc)
        root.after(100, poll)

    poll()
    root._test = (toggle, text, tip, status, choice)
    root.mainloop()


# --------------------------------------------------------------- server -------
class Cache:
    def __init__(self):
        self.items, self.locks = {}, {}
        self.guard = threading.Lock()

    def get(self, directory):
        with self.guard:
            lock = self.locks.setdefault(directory, threading.Lock())
        with lock:
            item = self.items.get(directory)
            if item and time.time() - item[0] < 60:
                return item[1]
            try:
                req = urllib.request.Request(BASE.format(p=directory),
                                             headers={"User-Agent": "mrms-flash-placefile"})
                with urllib.request.urlopen(req, timeout=45) as r:
                    grid = decode_grib2(gzip.decompress(r.read()))
            except Exception as exc:
                print("Fetch failed for %s: %s" % (directory, exc))
                if not item:
                    raise
                grid = item[1]          # keep last good grid; STALE rule still applies
            self.items[directory] = (time.time(), grid)
            return grid


def make_handler(args, cache, active=None):
    active = {} if active is None else active
    class Handler(BaseHTTPRequestHandler):
        def reply(self, body, ctype="text/plain"):
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            # GR appends ?lat=..&lon=..&version=.. to placefile URLs
            url = urlsplit(self.path.replace("?", "&").replace("&", "?", 1))
            q = dict(parse_qsl(url.query))
            name = url.path.strip("/").replace(".txt", "")
            if not name:
                rows = "".join('<li><a href="/%s.txt">http://127.0.0.1:%d/%s.txt</a> - %s</li>'
                               % (n, args.port, n, p[2]) for n, p in PRODUCTS.items())
                return self.reply("<h3>MRMS FLASH placefiles</h3><ul>%s</ul>" % rows, "text/html")
            if name not in PRODUCTS:
                return self.send_error(404)
            active[name] = time.time()
            try:
                lat, lon = float(q.get("lat", HOME[0])), float(q.get("lon", HOME[1]))
                minimum = float(q["min"]) if "min" in q else None
                grid = cache.get(PRODUCTS[name][0])
                text = build(grid, name, lat, lon, args.radius, args.alpha, args.labels, minimum)
            except Exception as exc:
                print("Error building %s: %s" % (name, exc))
                text = "\n".join(header("FLASH %s - DATA ERROR" % PRODUCTS[name][2])) + "\n"
            self.reply(text)

        def log_message(self, fmt, *a):
            print(time.strftime("%H:%M:%S"), fmt % a)

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--radius", type=float, default=250, help="km around the radar (default 250)")
    ap.add_argument("--alpha", type=int, default=150, help="fill opacity 0-255 (default 150)")
    ap.add_argument("--labels", type=int, default=8, help="number of peak-value labels (default 8)")
    ap.add_argument("--no-window", action="store_true", help="serve placefiles only")
    args = ap.parse_args()
    cache, active = Cache(), {}
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args, cache, active))
    print("Serving. Open http://127.0.0.1:%d/ for the placefile list. Ctrl+C to stop." % args.port)
    if args.no_window or sys.platform != "win32":
        return server.serve_forever()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    run_window(cache, active)       # closing the window stops the program


if __name__ == "__main__":
    main()
