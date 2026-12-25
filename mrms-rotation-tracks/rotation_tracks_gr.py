#!/usr/bin/env python3
"""MRMS Rotation Tracks for GR2Analyst  -  Ricky Matthews

Draws NOAA's MRMS rotation tracks in GR2Analyst as a placefile: live, or built
for a past event back to October 2020.

  python rotation_tracks_gr.py               start (opens the page with the links)
  python rotation_tracks_gr.py --no-browser  start without opening the page

Live placefile, for example:  http://127.0.0.1:8768/low60.txt
  low or mid   0-2 km or 3-6 km AGL
  30 60 120 240 360 1440   minutes of track
  ?min=10      hide anything weaker, in 0.001/s

Needs Python 3.8+, numpy, pillow.
"""
import argparse, gzip, io, json, math, os, re, struct, sys, threading, time, traceback
import urllib.parse, urllib.request, webbrowser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None      # the MRMS grid is 14,000 x 7,000
UTC = timezone.utc
HERE = os.path.dirname(os.path.abspath(__file__))

# =============================================================== SETTINGS ====
# (lowest azimuthal shear in 0.001/s, (r, g, b)). NWS WDTD: above 10 in the 3-6 km
# layer indicates a moderate mesocyclone. The other steps are display choices.
SCALE = [(6,  (150, 155, 170)),
         (8,  (255, 235, 0)),
         (10, (255, 150, 0)),
         (15, (235, 0, 0)),
         (20, (255, 0, 210)),
         (30, (255, 255, 255))]
MINIMUM = 6                        # weakest rotation drawn unless ?min= says otherwise
OPACITY = 170                      # 0-255; the weakest color is drawn at about half this
LABELS = 6                         # peak values labeled on the map
LABEL_MIN = 10                     # only label peaks this strong
RADIUS_KM = 230                    # area drawn around the radar
HOME = (36.984, -77.007)           # KAKQ, used when GR2Analyst sends no radar position

MAX_RECTS = 30000                  # live: above this the grid is coarsened to keep GR2Analyst quick
MAX_ARCHIVE = 60000                # the same for a whole archived loop
BLOCK_RECTS = 1500                 # GR allows 10,000 points per Triangles block, 6 per rectangle

NCEP = os.environ.get("ROT_NCEP", "https://mrms.ncep.noaa.gov/2D")
AWS = os.environ.get("ROT_AWS", "https://noaa-mrms-pds.s3.amazonaws.com")
FIRST_DAY = datetime(2020, 10, 14, tzinfo=UTC)          # start of NOAA's archive on Amazon
AGENT = {"User-Agent": "mrms-rotation-tracks-placefile"}

LAYERS = {"low": ("", "0-2 km"), "mid": ("ML", "3-6 km")}
WINDOWS = {30: "30 min", 60: "1 h", 120: "2 h", 240: "4 h", 360: "6 h", 1440: "24 h"}
SITES = json.loads(
    '{"KABR":[45.456,-98.413],"KABX":[35.15,-106.823],"KAKQ":[36.984,-77.007],"KAMA":[35.233,-101.709],"KAMX":[25.611'
    ',-80.413],"KAPX":[44.907,-84.72],"KARX":[43.823,-91.191],"KATX":[48.195,-122.494],"KBBX":[39.496,-121.632],"KBGM'
    '":[42.2,-75.985],"KBHX":[40.498,-124.292],"KBIS":[46.771,-100.76],"KBLX":[45.854,-108.606],"KBMX":[33.172,-86.77'
    '],"KBOX":[41.956,-71.138],"KBRO":[25.916,-97.419],"KBUF":[42.949,-78.737],"KBYX":[24.597,-81.703],"KCAE":[33.949'
    ',-81.119],"KCBW":[46.039,-67.807],"KCBX":[43.491,-116.234],"KCCX":[40.923,-78.004],"KCLE":[41.413,-81.86],"KCLX"'
    ':[32.656,-81.042],"KCRI":[35.238,-97.46],"KCRP":[27.784,-97.511],"KCXX":[44.511,-73.166],"KCYS":[41.152,-104.806'
    '],"KDAX":[38.501,-121.677],"KDDC":[37.761,-99.968],"KDFX":[29.273,-100.28],"KDGX":[32.28,-89.984],"KDIX":[39.947'
    ',-74.411],"KDLH":[46.837,-92.21],"KDMX":[41.731,-93.723],"KDOX":[38.826,-75.44],"KDTX":[42.7,-83.472],"KDVN":[41'
    '.612,-90.581],"KDYX":[32.538,-99.254],"KEAX":[38.81,-94.264],"KEMX":[31.894,-110.63],"KENX":[42.586,-74.064],"KE'
    'OX":[31.46,-85.459],"KEPZ":[31.873,-106.698],"KESX":[35.701,-114.891],"KEVX":[30.564,-85.921],"KEWX":[29.704,-98'
    '.028],"KEYX":[35.098,-117.56],"KFCX":[37.024,-80.274],"KFDR":[34.362,-98.976],"KFDX":[34.635,-103.629],"KFFC":[3'
    '3.363,-84.566],"KFSD":[43.588,-96.729],"KFSX":[34.574,-111.198],"KFTG":[39.787,-104.545],"KFWS":[32.573,-97.303]'
    ',"KGGW":[48.206,-106.624],"KGJX":[39.062,-108.213],"KGLD":[39.367,-101.7],"KGRB":[44.498,-88.111],"KGRK":[30.722'
    ',-97.383],"KGRR":[42.894,-85.545],"KGSP":[34.883,-82.22],"KGWX":[33.897,-88.329],"KGYX":[43.891,-70.257],"KHDC":'
    '[30.519,-90.407],"KHDX":[33.076,-106.122],"KHGX":[29.472,-95.079],"KHNX":[36.314,-119.631],"KHPX":[36.737,-87.28'
    '5],"KHTX":[34.931,-86.084],"KICT":[37.654,-97.442],"KICX":[37.591,-112.862],"KILN":[39.42,-83.822],"KILX":[40.15'
    '1,-89.337],"KIND":[39.708,-86.28],"KINX":[36.175,-95.564],"KIWA":[33.289,-111.669],"KIWX":[41.409,-85.7],"KJAX":'
    '[30.484,-81.702],"KJGX":[32.675,-83.351],"KJKL":[37.591,-83.313],"KLBB":[33.654,-101.814],"KLCH":[30.125,-93.216'
    '],"KLGX":[47.116,-124.107],"KLIX":[30.337,-89.825],"KLNX":[41.958,-100.576],"KLOT":[41.604,-88.085],"KLRX":[40.7'
    '4,-116.803],"KLSX":[38.699,-90.683],"KLTX":[33.989,-78.429],"KLVX":[37.975,-85.944],"KLWX":[38.976,-77.488],"KLZ'
    'K":[34.836,-92.262],"KMAF":[31.943,-102.189],"KMAX":[42.081,-122.716],"KMBX":[48.392,-100.864],"KMHX":[34.776,-7'
    '6.876],"KMKX":[42.968,-88.551],"KMLB":[28.113,-80.654],"KMOB":[30.679,-88.24],"KMPX":[44.849,-93.565],"KMQT":[46'
    '.531,-87.548],"KMRX":[36.168,-83.402],"KMSX":[47.041,-113.986],"KMTX":[41.263,-112.447],"KMUX":[37.155,-121.897]'
    ',"KMVX":[47.528,-97.325],"KMXX":[32.537,-85.79],"KNKX":[32.919,-117.042],"KNQA":[35.345,-89.873],"KOAX":[41.32,-'
    '96.366],"KOHX":[36.247,-86.562],"KOKX":[40.866,-72.864],"KOTX":[47.681,-117.626],"KPAH":[37.068,-88.772],"KPBZ":'
    '[40.532,-80.218],"KPDT":[45.691,-118.853],"KPOE":[31.155,-92.976],"KPUX":[38.459,-104.181],"KRAX":[35.665,-78.49'
    '],"KRGX":[39.754,-119.461],"KRIW":[43.066,-108.477],"KRLX":[38.312,-81.724],"KRTX":[45.715,-122.964],"KSFX":[43.'
    '106,-112.685],"KSGF":[37.235,-93.4],"KSHV":[32.451,-93.841],"KSJT":[31.371,-100.492],"KSOX":[33.818,-117.635],"K'
    'SRX":[35.291,-94.362],"KTBW":[27.705,-82.402],"KTFX":[47.46,-111.384],"KTLH":[30.398,-84.329],"KTLX":[35.333,-97'
    '.278],"KTWX":[38.997,-96.233],"KTYX":[43.756,-75.68],"KUDX":[44.125,-102.829],"KUEX":[40.321,-98.442],"KVAX":[30'
    '.89,-83.002],"KVBX":[34.838,-120.396],"KVNX":[36.741,-98.127],"KVTX":[34.412,-119.179],"KVWX":[38.26,-87.725],"K'
    'YUX":[32.495,-114.656],"TJFK":[40.567,-73.887],"TADW":[38.67,-76.845],"TATL":[33.643,-84.252],"TBNA":[35.977,-86'
    '.662],"TBOS":[42.151,-70.93],"TBWI":[39.087,-76.628],"TCLT":[35.327,-80.877],"TCMH":[39.988,-82.71],"TCVG":[38.8'
    '8,-84.574],"TDAL":[32.908,-96.957],"TDAY":[39.987,-84.11],"TDCA":[38.747,-76.951],"TDEN":[39.726,-104.543],"TDFW'
    '":[33.04,-96.897],"TDTW":[42.071,-83.47],"TEWR":[40.588,-74.25],"TFLL":[26.126,-80.348],"THOU":[29.533,-95.244],'
    '"TIAD":[39.068,-77.501],"TIAH":[30.03,-95.571],"TICH":[37.407,-97.476],"TIDS":[39.598,-86.409],"TLAS":[36.129,-1'
    '15.015],"TLVE":[41.281,-81.966],"TMCI":[39.449,-94.74],"TMCO":[28.258,-81.313],"TMDW":[41.69,-87.803],"TMEM":[34'
    '.887,-90.001],"TMIA":[25.756,-80.493],"TMKE":[42.762,-87.999],"TMSP":[44.82,-92.939],"TMSY":[29.939,-90.381],"TO'
    'KC":[35.247,-97.54],"TORD":[41.771,-87.836],"TPBI":[26.657,-80.259],"TPHL":[39.908,-75.043],"TPHX":[33.368,-112.'
    '158],"TPIT":[40.464,-80.47],"TRDU":[35.99,-78.679],"TSDF":[38.011,-85.6],"TSLC":[40.934,-111.921],"TSTL":[38.767'
    ',-90.47],"TTPA":[27.82,-82.518],"TTUL":[36.024,-95.817]}')


def product(layer, minutes):
    return "RotationTrack%s%dmin" % (LAYERS[layer][0], minutes)


def cadence(minutes):
    """Minutes between files: 30 and 60 min tracks come every 2, the longer ones every 30."""
    return 2 if minutes <= 60 else 30


def name_of(layer, minutes):
    return "%s rotation %s" % (LAYERS[layer][1], WINDOWS[minutes])


# ================================================================== GRIB2 ====
def _signed(b):
    """GRIB2 sign-and-magnitude integer."""
    n = int.from_bytes(b, "big")
    top = 1 << (len(b) * 8 - 1)
    return -(n - top) if n & top else n


class Grid:
    """One MRMS file. The picture is only unpacked for the area asked for."""

    def __init__(self, buf):
        if buf[:2] == b"\x1f\x8b":
            buf = gzip.decompress(buf)
        if buf[:4] != b"GRIB" or buf[7] != 2:
            raise ValueError("not a GRIB2 file")
        pos, sec = 16, {}
        while pos < len(buf) - 4 and buf[pos:pos + 4] != b"7777":
            n = int.from_bytes(buf[pos:pos + 4], "big")
            if n < 5 or pos + n > len(buf):
                raise ValueError("incomplete GRIB2 file")
            sec[buf[pos + 4]] = buf[pos:pos + n]
            pos += n
        s1, s3, s5 = sec[1], sec[3], sec[5]
        self.time = datetime(int.from_bytes(s1[12:14], "big"), *s1[14:19], tzinfo=UTC)
        if int.from_bytes(s3[12:14], "big") != 0 or s3[71] & 0xF0:
            raise ValueError("unexpected grid layout")
        self.ni, self.nj = (int.from_bytes(s3[i:i + 4], "big") for i in (30, 34))
        self.lat0, lon = _signed(s3[46:50]) / 1e6, _signed(s3[50:54]) / 1e6      # center of the NW cell
        self.lon0 = lon - 360 if lon > 180 else lon
        self.dlon, self.dlat = (int.from_bytes(s3[i:i + 4], "big") / 1e6 for i in (63, 67))
        self.ref = struct.unpack(">f", s5[11:15])[0]
        self.e, self.d, self.bits = _signed(s5[15:17]), _signed(s5[17:19]), s5[19]
        if self.bits and (int.from_bytes(s5[9:11], "big") not in (41, 40010) or self.bits not in (8, 16)):
            raise ValueError("unexpected packing")
        if 6 in sec and sec[6][5] != 255:
            raise ValueError("unexpected bitmap")
        self.png = sec[7][5:]

    def box(self, lat, lon, km):
        """Rows and columns within km of a point, cut at the grid's edge."""
        dy, dx = km / 111.2, km / (111.2 * max(math.cos(math.radians(lat)), 0.2))
        c = lambda v, hi: max(0, min(hi, v))
        return (c(int((self.lat0 - lat - dy) / self.dlat), self.nj), c(int((self.lat0 - lat + dy) / self.dlat) + 1, self.nj),
                c(int((lon - dx - self.lon0) / self.dlon), self.ni), c(int((lon + dx - self.lon0) / self.dlon) + 1, self.ni))

    def crop(self, lat, lon, km):
        """(values in 0.001/s, latitude of the north edge, longitude of the west edge)"""
        j0, j1, i0, i1 = self.box(lat, lon, km)
        north, west = self.lat0 - (j0 - 0.5) * self.dlat, self.lon0 + (i0 - 0.5) * self.dlon
        if j1 <= j0 or i1 <= i0:
            return np.zeros((0, 0), np.float32), north, west
        if self.bits == 0:
            x = np.zeros((j1 - j0, i1 - i0), np.float32)
        else:
            with Image.open(io.BytesIO(self.png)) as im:
                if im.size != (self.ni, self.nj):
                    raise ValueError("picture does not match the grid")
                x = np.asarray(im.crop((i0, j0, i1, j1))).astype(np.float32)
        return (x * np.float32(2.0 ** self.e) + np.float32(self.ref)) / np.float32(10.0 ** self.d), north, west


# ================================================================ DRAWING ====
def levels(minimum):
    """Class lower bounds and their colors, starting at `minimum`."""
    under = [c for b, c in SCALE if b <= minimum]
    return ([minimum] + [b for b, _ in SCALE if b > minimum],
            [under[-1] if under else SCALE[0][1]] + [c for b, c in SCALE if b > minimum])


def classify(v, bounds):
    return np.searchsorted(np.array(bounds, np.float32), v, side="right").astype(np.uint8)


def coarsen(v, f):
    """Block maximum, so a small intense core is never averaged away."""
    if f == 1 or not v.size:
        return v
    nj, ni = v.shape
    v = np.pad(v, ((0, -nj % f), (0, -ni % f)))
    return v.reshape(v.shape[0] // f, f, v.shape[1] // f, f).max(axis=(1, 3))


def rectangles(cls):
    """Merge equal neighbours into rectangles: array of (class, row0, row1, col0, col1)."""
    if not cls.any():
        return np.zeros((0, 5), np.int64)
    p = np.pad(cls.astype(np.int16), ((0, 0), (1, 1)))
    edge = p[:, 1:] != p[:, :-1]
    a = np.argwhere(edge & (p[:, 1:] > 0))                  # row, first column of each run
    b = np.argwhere(edge & (p[:, :-1] > 0))                 # row, one past the last column
    c = cls[a[:, 0], a[:, 1]].astype(np.int64)
    r = np.stack([c, a[:, 1], b[:, 1], a[:, 0]], 1)
    r = r[np.lexsort((r[:, 3], r[:, 2], r[:, 1], r[:, 0]))]
    new = np.ones(len(r), bool)                             # same run on the next row down: extend it
    new[1:] = (r[1:, :3] != r[:-1, :3]).any(1) | (r[1:, 3] != r[:-1, 3] + 1)
    i = np.flatnonzero(new)
    last = np.r_[i[1:], len(r)] - 1
    return np.stack([r[i, 0], r[i, 3], r[last, 3] + 1, r[i, 1], r[i, 2]], 1)


def triangles(rects, colors, north, west, dy, dx):
    """Placefile lines for a set of rectangles."""
    out = []
    ink = ["%d,%d,%d,%d" % (c + (OPACITY if c != SCALE[0][1] else OPACITY * 55 // 100,)) for c in colors]
    for k, (c, r0, r1, a, b) in enumerate(rects.tolist()):
        if k % BLOCK_RECTS == 0:
            out += ["End:", "Triangles:"] if k else ["Triangles:"]
        q = ink[c - 1]
        n, s, w, e = "%.4f" % (north - r0 * dy), "%.4f" % (north - r1 * dy), "%.4f" % (west + a * dx), "%.4f" % (west + b * dx)
        out.append("{0},{2},{4}\n{0},{3},{4}\n{1},{2},{4}\n{0},{3},{4}\n{1},{3},{4}\n{1},{2},{4}".format(n, s, w, e, q))
    return out + ["End:"] if out else out


def peaks(v, floor, count, spacing):
    """Strongest values, at least `spacing` cells apart."""
    w, out = v.copy(), []
    while len(out) < count and w.size:
        j, i = divmod(int(np.argmax(w)), w.shape[1])
        if w[j, i] < floor:
            break
        out.append((j, i, float(w[j, i])))
        w[max(0, j - spacing):j + spacing + 1, max(0, i - spacing):i + spacing + 1] = 0
    return out


def label_lines(v, floor, north, west, dy, dx, title, when, cell_km):
    out = []
    for j, i, val in peaks(v, max(floor, LABEL_MIN), LABELS, max(1, int(round(25 / cell_km)))):
        # 16 pixels above the peak, so the number does not cover the track
        out += ["Object: %.4f, %.4f" % (north - (j + 0.5) * dy, west + (i + 0.5) * dx),
                ' Text: 0, 16, 1, "%.0f", "%s\\n%.3f /s\\n%s"' % (val, title, val / 1000, when), "End:"]
    return ["Color: 255 255 255"] + out if out else out


def header(title, refresh=None):
    out = ["; MRMS rotation tracks (NOAA/NSSL)", "Title: " + title]
    return out + (["RefreshSeconds: %d" % refresh] if refresh else []) + ["Threshold: 999", 'Font: 1, 14, 1, "Arial"']


def text_of(lines):
    return "\n".join(lines).replace("\n", "\r\n") + "\r\n"


def fit(v, bounds, limit):
    """Coarsen until the shapes fit the limit. Returns (factor, values, rectangles)."""
    f = 1
    while True:
        w = coarsen(v, f)
        rects = rectangles(classify(w, bounds))
        if len(rects) <= limit:
            return f, w, rects
        f *= 2


def draw(v, north, west, dlat, dlon, title, when, minimum, refresh=None, limit=MAX_RECTS):
    """A complete placefile for one grid, with no time limits on it."""
    bounds, colors = levels(minimum)
    f, w, rects = fit(v, bounds, limit)
    dy, dx = dlat * f, dlon * f
    note = "" if len(rects) else " - none at %g+" % minimum
    out = header("%s - %s%s" % (title, when, note), refresh)
    out += triangles(rects, colors, north, west, dy, dx)
    return text_of(out + label_lines(w, minimum, north, west, dy, dx, title, when, dlat * f * 111.2))


# =================================================================== DATA ====
def http_get(url, timeout=45, tries=1):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout) as r:
                return r.read()
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(1 + k)


def key_time(key):
    m = re.search(r"_(\d{8})-(\d{6})\.grib2", key)
    return datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S").replace(tzinfo=UTC) if m else None


def aws_keys(prod, start, end):
    """[(time, key)] between two times, oldest first."""
    out, day = [], start.date()
    while day <= end.date():
        token = ""
        while True:
            q = {"list-type": "2", "prefix": "CONUS/%s_00.50/%s/" % (prod, day.strftime("%Y%m%d"))}
            if token:
                q["continuation-token"] = token
            root = ET.fromstring(http_get(AWS + "/?" + urllib.parse.urlencode(q), 30, 3))
            ns = root.tag[:root.tag.index("}") + 1] if "}" in root.tag else ""
            out += [(key_time(k.text), k.text) for k in root.iter(ns + "Key") if key_time(k.text)]
            token = root.findtext(ns + "NextContinuationToken") or ""
            if not token:
                break
        day += timedelta(days=1)
    return sorted(k for k in out if start <= k[0] <= end)


class Live:
    """Newest file for each product, and the last placefile built from it."""

    def __init__(self):
        self.items, self.built, self.locks, self.guard = {}, {}, {}, threading.Lock()

    @staticmethod
    def stale_after(minutes):
        return 30 if cadence(minutes) == 2 else 100          # 30-minute files are normally up to 70 min old

    def fetch(self, layer, minutes):
        prod, late, best, err = product(layer, minutes), self.stale_after(minutes), None, None
        try:
            best = Grid(http_get("%s/%s/MRMS_%s.latest.grib2.gz" % (NCEP, prod, prod)))
        except Exception as exc:
            err = exc
        now = datetime.now(UTC)
        if best is None or now - best.time > timedelta(minutes=late):      # NCEP is down or behind: use Amazon's copy
            try:
                keys = aws_keys(prod, now - timedelta(minutes=late * 2), now)
                if keys and (best is None or keys[-1][0] > best.time):
                    best = Grid(http_get(AWS + "/" + keys[-1][1]))
            except Exception as exc:
                err = err or exc
        if best is None:
            raise err or LookupError("no files found")
        return best

    def grid(self, layer, minutes):
        key = (layer, minutes)
        with self.guard:
            lock = self.locks.setdefault(key, threading.Lock())
        with lock:
            item = self.items.get(key)
            if item and time.time() - item[0] < 50:
                return item[1]
            try:
                g = self.fetch(layer, minutes)
            except Exception as exc:
                print("Download failed, %s: %s" % (product(layer, minutes), exc))
                if not item:
                    raise
                g = item[1]                                # keep the last good one; the age rule still applies
            self.items[key] = (time.time(), g)
            return g

    def placefile(self, layer, minutes, lat, lon, minimum):
        g, title = self.grid(layer, minutes), name_of(layer, minutes)
        when, refresh = g.time.strftime("%H%MZ %m/%d"), 60 if cadence(minutes) == 2 else 180
        if datetime.now(UTC) - g.time > timedelta(minutes=self.stale_after(minutes)):
            return text_of(header("%s - OLD DATA (%s), hidden" % (title, when), refresh))
        key, sig = (layer, minutes), (g.time, round(lat, 2), round(lon, 2), minimum)
        if self.built.get(key, (None,))[0] != sig:
            v, north, west = g.crop(lat, lon, RADIUS_KM)
            self.built[key] = (sig, draw(v, north, west, g.dlat, g.dlon, title, when, minimum, refresh))
        return self.built[key][1]


# ================================================================ ARCHIVE ====
def thin(keys, start, end):
    """The files to use: the newest at the start time, then evenly on, 31 at most or so."""
    before = [k for k in keys if k[0] <= start]
    keys = before[-1:] + [k for k in keys if start < k[0] <= end]
    step = timedelta(minutes=2 * max(1, math.ceil((end - start).total_seconds() / 3600)))
    out = []
    for k in keys:
        if not out or k[0] - out[-1][0] >= step or k is keys[-1]:
            out.append(k)
    return out


def spells(stack):
    """A cell's color rarely changes from one file to the next, so draw it once for as long as it lasts.

    Yields (first frame, last frame, class grid) covering every cell and frame exactly once."""
    n = len(stack)
    last = np.empty(stack.shape, np.uint8)
    last[-1] = n - 1
    for t in range(n - 2, -1, -1):
        last[t] = np.where(stack[t + 1] == stack[t], last[t + 1], t)
    for s in range(n):
        begins = stack[s] > 0
        if s:
            begins &= stack[s - 1] != stack[s]
        for e in np.unique(last[s][begins]):
            yield s, int(e), np.where(begins & (last[s] == e), stack[s], 0).astype(np.uint8)


def archive_text(frames, times, north, west, dlat, dlon, title, minimum, tail, shift=0):
    """Placefile whose tracks are tied to scan times. frames: (time, row, column) values."""
    bounds, colors = levels(minimum)
    f, limit = 1, MAX_ARCHIVE
    while True:
        vals = np.stack([coarsen(v, f) for v in frames])
        parts = [(s, e, rectangles(c)) for s, e, c in spells(classify(vals, bounds))]
        if sum(len(p[2]) for p in parts) <= limit:
            break
        f *= 2
    dy, dx = dlat * f, dlon * f
    ends = times[1:] + [times[-1] + tail]
    z = lambda t: (t + timedelta(hours=shift)).strftime("%Y-%m-%dT%H:%M:%SZ")
    span = lambda s, e: "TimeRange: %s %s" % (z(times[s]), z(ends[e] - timedelta(seconds=1)))
    out = header(title)
    for s, e, rects in parts:
        out += [span(s, e)] + triangles(rects, colors, north, west, dy, dx)
    for k, v in enumerate(vals):
        lab = label_lines(v, minimum, north, west, dy, dx, title.split(" - ")[0], times[k].strftime("%H%MZ %m/%d/%y"), dlat * f * 111.2)
        out += [span(k, k)] + lab if lab else []
    return text_of(out), f, sum(len(p[2]) for p in parts)


class Archive:
    """Builds placefiles on disk. GR2Analyst does not draw a web placefile while it shows archived radar."""

    def __init__(self, folder):
        self.folder, self.busy = folder, threading.Lock()
        self.state = {"state": "idle", "note": "", "done": 0, "files": []}

    def set(self, **kw):
        self.state = dict(self.state, **kw)

    def start(self, **kw):
        if not self.busy.acquire(blocking=False):
            raise ValueError("Still building the last one")
        self.state = {"state": "busy", "note": "Finding files", "done": 0, "files": []}
        threading.Thread(target=self._run, kwargs=kw, daemon=True).start()

    def _run(self, **kw):
        try:
            files, note = self.build(**kw)
            self.set(state="done", note=note, files=files, done=1)
        except Exception as exc:
            if not isinstance(exc, LookupError):
                traceback.print_exc()
            self.set(state="error", note=str(exc)[:160])
        finally:
            self.busy.release()

    def build(self, site, layer, minutes, start, end, minimum=MINIMUM, shift=0):
        lat, lon = SITES[site]
        gap = cadence(minutes)
        found = aws_keys(product(layer, minutes), start - timedelta(minutes=max(10, gap)), end)
        keys = thin(found, start, end)
        if not keys:
            raise LookupError("NOAA's archive has no files for that time")
        rows, bad, place, done = [], 0, None, 0

        def load(k):
            g = Grid(http_get(AWS + "/" + k[1], 60, 3))
            return g.time, g.crop(lat, lon, RADIUS_KM), g.dlat, g.dlon
        with ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(load, k) for k in keys]
            for job in jobs:
                try:
                    t, (v, north, west), dlat, dlon = job.result()
                    if place not in (None, (v.shape, north, west)):
                        raise ValueError("grid changed")
                    place = (v.shape, north, west)
                    rows.append((t, v))
                except Exception as exc:
                    bad += 1
                    print("Skipped a file: %s" % exc)
                done += 1
                self.set(note="Downloading %d of %d" % (done, len(keys)), done=0.9 * done / len(keys))
        if not rows:
            raise LookupError("None of the files could be downloaded. Check your connection")
        self.set(note="Drawing")
        rows.sort(key=lambda r: r[0])
        times, frames = [r[0] for r in rows], [r[1] for r in rows]
        _, north, west = place
        label = name_of(layer, minutes)
        when = "%s %s-%s" % (site, times[0].strftime("%m/%d/%y %H%M"), times[-1].strftime("%H%MZ"))
        tail = timedelta(minutes=max(6, gap))
        timed, f, count = archive_text(frames, times, north, west, dlat, dlon, "%s - %s%s" % (
            label, when, " (%+d h)" % shift if shift else ""), minimum, tail, shift)
        whole = draw(np.max(frames, axis=0), north, west, dlat, dlon, label + " ALL", when, minimum)
        os.makedirs(self.folder, exist_ok=True)
        base = os.path.join(self.folder, "%s_%s-%sZ_%s%d" % (site, start.strftime("%Y%m%d_%H%M"), end.strftime("%H%M"), layer, minutes))
        for path, text in ((base + ".txt", timed), (base + "_ALL.txt", whole)):
            with open(path + ".part", "w", encoding="ascii", newline="") as fh:
                fh.write(text)
            os.replace(path + ".part", path)
        top = max(float(v.max()) if v.size else 0 for v in frames)
        note = "%d frames, peak %.3f /s" % (len(rows), top / 1000) if top >= minimum else "%d frames, nothing at %g or above" % (len(rows), minimum)
        if f > 1:
            note += ", drawn at %.0f km" % (f * dlat * 111.2)
        if bad:
            note += ", %d files missing" % bad
        print("%s: %s, %d shapes" % (os.path.basename(base), note, count))
        return [base + ".txt", base + "_ALL.txt"], note


# =================================================================== PAGE ====
PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>MRMS Rotation Tracks</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
:root{--bg:#10141a;--card:#1a212b;--line:#2b3542;--fg:#eef2f6;--dim:#9aa8b8;--go:#3b82f6}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 "Segoe UI",system-ui,sans-serif}
main{max-width:660px;margin:0 auto;padding:28px 20px 48px}h1{font-size:22px;margin:0 0 20px}h2{font-size:16px;margin:0 0 12px}
section{background:var(--card);border-radius:10px;padding:18px;margin-bottom:16px}
label,.lab{display:block;color:var(--dim);font-size:13px}
input,select{font:15px "Segoe UI",system-ui,sans-serif;width:100%;margin-top:3px;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px 9px;color-scheme:dark}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(128px,1fr));gap:10px;margin-bottom:12px}
.seg{display:flex;flex-wrap:wrap;gap:3px;background:var(--bg);border-radius:8px;padding:3px}
.seg button{flex:1;background:none;color:var(--dim);padding:8px 6px;white-space:nowrap}.seg button[aria-pressed=true]{background:#33404f;color:var(--fg)}
button{font:600 14px "Segoe UI",system-ui,sans-serif;border:0;border-radius:6px;padding:10px 16px;color:#fff;background:#33404f;cursor:pointer}
button.go{background:#2563eb}button:disabled{opacity:.5;cursor:default}
:focus-visible{outline:2px solid #9cc2ff;outline-offset:1px}
.out{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center;margin-top:10px}
.out code{font:14px Consolas,monospace;overflow-wrap:anywhere}.out small{display:block;color:var(--dim);font:13px "Segoe UI",sans-serif}
.key{display:flex;margin-top:14px}.key div{flex:1;font-size:13px}.key i{display:block;height:12px}
#note{margin:12px 0 0;min-height:22px}#bar{height:4px;background:var(--bg);border-radius:2px;margin-top:8px}#bar i{display:block;height:100%;width:0;background:var(--go);border-radius:2px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#64748b;margin-right:7px}#gr{color:var(--dim);font-size:13px;margin-top:12px}
</style></head><body><main><h1>MRMS Rotation Tracks</h1>
<section><div class="row"><div class="lab">Layer<div class="seg" id="layer"><button data-v="low">0-2 km</button><button data-v="mid">3-6 km</button></div></div>
<label>Minimum (0.001/s)<select id="min"><option>6</option><option>8</option><option>10</option><option>15</option></select></label></div>
<div class="lab">Track length<div class="seg" id="mins"></div></div><div class="key" id="key"></div></section>
<section><h2>Live</h2><div class="out"><code id="url"></code><button id="cu">Copy</button></div><div id="gr"><span class="dot"></span><span id="grt"></span></div></section>
<section><h2>Archive</h2><div class="row"><label>Event<select id="case"></select></label><label>Radar<input id="site" maxlength="4"></label></div>
<div class="row"><label>Date (UTC)<input id="date" type="date" min="2020-10-14"></label><label>From (Z)<input id="t0" maxlength="5"></label><label>To (Z)<input id="t1" maxlength="5"></label>
<label>Time shift<select id="shift"><option value="0">None</option><option value="-1">1 h earlier</option><option value="1">1 h later</option></select></label></div>
<button class="go" id="build">Build</button> <button id="folder">Open folder</button><p id="note" role="status"></p><div id="bar"><i></i></div><div id="files"></div></section>
</main><script>
const $=i=>document.getElementById(i),WIN=__WINDOWS__,SCALE=__SCALE__;
const CASES=[["Barnsdall OK EF4 (2024)","KINX","2024-05-07","02:00","03:30"],["Virginia Beach EF3 (2023)","KAKQ","2023-04-30","21:30","22:15"],["Upstate SC squall line (2024)","KGSP","2024-12-29","12:45","13:45"],
["Charlotte squall line (2024)","KGSP","2024-12-29","14:00","14:50"],["Columbia SC tornadoes (2024)","KCAE","2024-12-29","13:05","14:05"],["Mississippi squall line (2022)","KGWX","2022-03-30","23:40","00:30"]];
let layer="low",mins=60;
WIN.forEach(w=>{const b=document.createElement("button");b.dataset.v=w[0];b.textContent=w[1];$("mins").append(b)});
$("key").innerHTML=SCALE.map(s=>'<div><i style="background:rgb('+s[1]+')"></i>'+s[0]+'+</div>').join("");
function show(){document.querySelectorAll("#layer button").forEach(b=>b.setAttribute("aria-pressed",b.dataset.v==layer));document.querySelectorAll("#mins button").forEach(b=>b.setAttribute("aria-pressed",b.dataset.v==mins));
 const m=$("min").value;$("url").textContent=location.origin+"/"+layer+mins+".txt"+(m=="6"?"":"?min="+m)}
$("layer").onclick=e=>{if(e.target.dataset.v){layer=e.target.dataset.v;show()}};$("mins").onclick=e=>{if(e.target.dataset.v){mins=+e.target.dataset.v;show()}};$("min").onchange=show;show();
function copy(b,t){navigator.clipboard.writeText(t).then(()=>{b.textContent="Copied";setTimeout(()=>b.textContent="Copy",1200)})}
$("cu").onclick=e=>copy(e.target,$("url").textContent);
CASES.forEach((c,i)=>$("case").add(new Option(c[0],i)));$("case").add(new Option("Custom","x"));
function fill(){const c=CASES[$("case").value];if(c)["site","date","t0","t1"].forEach((k,i)=>$(k).value=c[i+1])}$("case").onchange=fill;fill();
["site","date","t0","t1"].forEach(k=>$(k).oninput=()=>$("case").value="x");
const post=(u,b)=>fetch(u,{method:"POST",headers:{"Content-Type":"application/json","X-Rotation-Tracks":"1"},body:JSON.stringify(b||{})}).then(r=>r.json()).then(r=>{if(r.error){$("note").textContent=r.error;hold=Date.now()+6000}else tick()});
let hold=0,seen="";
$("build").onclick=()=>{hold=0;post("/build",{site:$("site").value,layer,minutes:mins,date:$("date").value,from:$("t0").value,to:$("t1").value,min:+$("min").value,shift:+$("shift").value})};
$("folder").onclick=()=>post("/folder");
async function tick(){let s;try{s=await(await fetch("/state")).json()}catch(e){$("note").textContent="The tool is not running. Start it again.";return}
 $("build").disabled=s.state=="busy";if(Date.now()>hold)$("note").textContent=s.note;$("bar").firstElementChild.style.width=(s.state=="busy"?s.done*100:0)+"%";
 document.querySelector(".dot").style.background=s.gr?"#22c55e":"#64748b";$("grt").textContent=s.gr?"GR2Analyst connected":"GR2Analyst has not loaded it yet";
 const k=s.files.join();if(k!=seen){seen=k;$("files").replaceChildren(...s.files.map((f,i)=>{const d=document.createElement("div"),t=document.createElement("div"),b=document.createElement("button");d.className="out";
  const m=document.createElement("small"),c=document.createElement("code");m.textContent=i?"Whole event at once":"Follows the scan time";c.textContent=f.split(/[\\/]/).pop();c.title=f;t.append(m,c);b.textContent="Copy";b.setAttribute("aria-label","Copy path");b.onclick=()=>copy(b,f);d.append(t,b);return d}))}}
tick();setInterval(tick,1000);
</script></body></html>"""


# ================================================================= SERVER ====
class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):      # a program hanging up early is normal
            super().handle_error(request, client_address)


def parse_build(b):
    site = str(b["site"]).strip().upper()
    site = "K" + site if len(site) == 3 else site
    if site not in SITES:
        raise ValueError("%s is not a radar in the lower 48" % (site or "That"))
    if b["layer"] not in LAYERS or int(b["minutes"]) not in WINDOWS:
        raise ValueError("Pick a layer and track length")
    try:
        t0, t1 = (datetime.strptime(b["date"] + b[k].replace(":", "").strip().zfill(4), "%Y-%m-%d%H%M").replace(tzinfo=UTC) for k in ("from", "to"))
    except ValueError:
        raise ValueError("Enter a date and both times")
    if t1 <= t0:
        t1 += timedelta(days=1)
    if t0 < FIRST_DAY:
        raise ValueError("NOAA's archive starts October 14, 2020")
    if t0 > datetime.now(UTC):
        raise ValueError("That time is in the future")
    if t1 - t0 > timedelta(hours=6):
        raise ValueError("Keep it to 6 hours or less")
    return dict(site=site, layer=b["layer"], minutes=int(b["minutes"]), start=t0, end=t1,
                minimum=max(3.0, min(50.0, float(b.get("min", MINIMUM)))), shift=max(-1, min(1, int(b.get("shift", 0)))))


def make_handler(live, archive, port):
    hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
    seen = {"gr": 0}
    page = PAGE.replace("__WINDOWS__", json.dumps(list(WINDOWS.items()))).replace("__SCALE__", json.dumps(SCALE))

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body, ctype="application/json", code=200):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def log_message(self, *a):
            pass

        def ours(self):
            return (self.headers.get("Host") or "").lower() in hosts

        def do_GET(self):
            # GR2Analyst adds ?lat=..&lon=..&version=.. even when the address already has a question mark
            url = urllib.parse.urlsplit(self.path.replace("?", "&").replace("&", "?", 1))
            q, name = dict(urllib.parse.parse_qsl(url.query)), url.path.strip("/")
            m = re.fullmatch(r"(low|mid)(\d+)\.txt", name)
            if m and int(m[2]) in WINDOWS:                   # public weather data: answer however GR2Analyst asks
                if "version" in q or "lat" in q:
                    if not seen["gr"]:
                        print("GR2Analyst has loaded the placefile")
                    seen["gr"] = time.time()
                return self.reply(self.placefile(m[1], int(m[2]), q), "text/plain")
            if not self.ours():
                return self.reply("", "text/plain", 403)
            if name == "":
                return self.reply(page, "text/html; charset=utf-8")
            if name == "state":
                return self.reply(json.dumps(dict(archive.state, gr=time.time() - seen["gr"] < 400)))
            self.reply("", "text/plain", 404)

        do_HEAD = do_GET

        def placefile(self, layer, minutes, q):
            def num(key, default, lo, hi):
                try:
                    v = float(q.get(key, default))
                    return v if lo <= v <= hi else default
                except ValueError:
                    return default
            try:
                return live.placefile(layer, minutes, num("lat", HOME[0], -90, 90), num("lon", HOME[1], -180, 180), num("min", MINIMUM, 3, 50))
            except Exception as exc:
                print("Error, %s%d: %s" % (layer, minutes, exc))
                return text_of(header("%s - NO DATA, see the tool's window" % name_of(layer, minutes), 60))

        def do_POST(self):
            if not self.ours() or self.headers.get("X-Rotation-Tracks") != "1":
                return self.reply('{"error":"refused"}', code=403)      # other web pages cannot press the buttons
            try:
                b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path == "/build":
                    archive.start(**parse_build(b))
                elif self.path == "/folder":
                    os.makedirs(archive.folder, exist_ok=True)
                    if not hasattr(os, "startfile"):
                        raise ValueError("Files are in " + archive.folder)
                    os.startfile(archive.folder)
                else:
                    raise ValueError("unknown request")
                self.reply('{"ok":true}')
            except (ValueError, KeyError, TypeError) as exc:
                self.reply(json.dumps({"error": str(exc)[:160] or "Check the entries"}))

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8768)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    try:
        server = Server(("127.0.0.1", args.port), make_handler(Live(), Archive(os.path.join(HERE, "Placefiles")), args.port))
    except OSError:
        sys.exit("Port %d is in use. Rotation Tracks may already be running." % args.port)
    url = "http://127.0.0.1:%d/" % args.port
    print("Page:            " + url)
    print("Live placefile:  " + url + "low60.txt")
    print("Keep this window open. Ctrl+C to quit.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
