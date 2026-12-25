#!/usr/bin/env python3
"""Hurricane Hunter recon placefiles for GR2Analyst 3 (and GREarth 3).

Live:     run it, then add http://127.0.0.1:8766/recon.txt in the Placefile Manager.
Archive:  open http://127.0.0.1:8766/, build a storm, then add the saved .txt file.
          GR2Analyst only draws web placefiles while it is polling, so archived
          radar needs a placefile that is a file on your computer.

  python recon_gr.py                                         start the server
  python recon_gr.py --archive 202409270300 --hours 6        build files and exit

Data: NHC recon archive (HDOB flight data and Vortex Data Messages).
Requires: Python 3.8+ only. Nothing to install.
"""
import argparse, html, json, math, os, re, struct, subprocess, threading, time, urllib.error, urllib.request, zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, urlsplit

# =============================================================== SETTINGS ====
# Wind colors: (lowest speed in kt, (r, g, b), name). Icons follow this table.
SCALE = [(0,   (205, 210, 220), "Under 20 kt"),
         (20,  (90, 180, 255),  "20-33 kt"),
         (34,  (0, 220, 90),    "Tropical storm"),
         (50,  (255, 235, 0),   "50-63 kt"),
         (64,  (255, 160, 0),   "Category 1"),
         (83,  (255, 50, 40),   "Category 2"),
         (96,  (255, 0, 170),   "Category 3"),
         (113, (190, 90, 255),  "Category 4"),
         (137, (255, 255, 255), "Category 5")]

# Flight level -> surface factors, Franklin et al. (2003) Table 2:
# (pressure mb, eyewall, outer vortex). 1000 ft is taken as 977 mb.
FACTORS = [(700, 0.90, 0.85), (850, 0.80, 0.80), (925, 0.75, 0.75), (977, 0.80, 0.80)]

SFMR_GAP_MIN = 10     # SFMR must be out this long before flight-level estimates replace it
TRAIL_MIN = 30        # each barb stays on screen this long after it was measured
TRACK_HOURS = 3       # colored track dots stay this long
HOURS = 6             # hours of data loaded
HOLD_MIN = 180        # last vortex fix stays up this long with no new fix
PLANE_HOLD_MIN = 20   # aircraft icon stays this long after its last report
UNITS = "mph"         # numbers on the map: "mph" or "kt" (barbs are always kt)
FADE = True           # barbs dim in three steps as they age
SPIN_DEG_MIN = 7.5    # storm symbol turns this many degrees a minute, counterclockwise
STEP_MIN = 2          # storm symbol moves and turns this often

ARCHIVE = "https://www.nhc.noaa.gov/archive/recon"
LIVE = "https://www.nhc.noaa.gov/text/%s.shtml"
BASINS = {  # basin: (HDOB folder, vortex folder, live pages used if the archive is down)
    "al": ("AHONT1", "REPNT2", ("URNT15-USAF", "URNT15-NOAA", "MIAREPNT2")),
    "ep": ("AHOPN1", "REPPN2", ("URPN15-USAF", "URPN15-NOAA", "MIAREPPN2")),
}
AGENT = "recon-gr-placefile (+https://github.com/wxrjm/GRLevelX)"
UTC = timezone.utc
KT_MPH = 1.15078
KM_NM = 1.852
HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(HERE, "Placefiles")
SHEETS = ("barbs", "barbs2", "barbs3", "dots", "planes", "vortex")      # barbs2 and 3 are dimmed copies


# ================================================================ PARSING ====
OB_RE = re.compile(
    r"(\d{6})\s+(\d\d)(\d\d)([NS])\s+(\d{3})(\d\d)([EW])\s+(\S{4})\s+(\S{5})\s+(\S{4})\s+"
    r"(\S{4})\s+(\S{4})\s+(\S{3})(\S{3})\s+(\S{3})\s+(\S{3})\s+(\S{3})\s+(\d)(\d)(?!\d)")
HD_RE = re.compile(r"(\S+)\s+(\S+)\s+(\S+)\s+HDOB\s+(\d+)\s+(\d{8})")


def num(s, missing="999"):
    if "/" in s or s == missing:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def millibars(s):
    """4-character pressure in tenths; the leading 1 is dropped at 1000 mb and up."""
    v = num(s, "9999")
    return None if v is None else (v + 10000 if v < 1000 else v) / 10.0


def storm_key(code):
    """'1809A' -> '09A' (storm number and basin); anything else is kept whole."""
    return code[2:] if re.fullmatch(r"\d\d\d\d[A-Z]", code) else code


def parse_hdob(text):
    """List of observations from every HDOB message in the text."""
    out, heads = [], list(HD_RE.finditer(text))
    for n, h in enumerate(heads):
        aircraft, code, name, _, day = h.groups()
        body = text[h.end():heads[n + 1].start() if n + 1 < len(heads) else len(text)]
        try:
            base = datetime.strptime(day, "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            continue
        first = None
        for m in OB_RE.finditer(body):
            g = m.groups()
            sec = int(g[0][:2]) * 3600 + int(g[0][2:4]) * 60 + int(g[0][4:])
            first = sec if first is None else first
            t = base + timedelta(seconds=sec, days=1 if sec < first - 43200 else 0)
            qpos, qmet = int(g[17]), int(g[18])
            if qpos in (1, 3):                      # position questionable
                continue
            lat = (int(g[1]) + int(g[2]) / 60) * (1 if g[3] == "N" else -1)
            lon = (int(g[4]) + int(g[5]) / 60) * (1 if g[6] == "E" else -1)
            p = millibars(g[7])
            fl_ok = qmet not in (2, 4, 6, 9)
            sf_ok = qmet not in (3, 5, 6, 9)
            td_ok = qmet not in (1, 4, 5, 9)
            temp, dew = (num(g[10], "9999"), num(g[11], "9999")) if td_ok else (None, None)
            out.append(dict(
                t=t, lat=lat, lon=lon, p=p, alt=num(g[8], "99999"),
                slp=millibars(g[9]) if p and p >= 550 else None,
                temp=None if temp is None else temp / 10.0,
                dew=None if dew is None else dew / 10.0,
                wdir=num(g[12]), wspd=num(g[13]) if fl_ok else None,
                wmax=num(g[14]) if fl_ok else None,
                sfmr=num(g[15]) if sf_ok else None, rain=num(g[16]) if sf_ok else None,
                aircraft=aircraft, code=code,
                name="" if re.fullmatch(r"\d+|[A-Z]*WX[A-Z]*", name) else name))
    return out


def near_time(ref, day, hms):
    """Date for a day-of-month and hhmmss, no later than about a day after ref."""
    h, m, s = hms
    for back in range(0, 3):
        y, mo = ref.year, ref.month - back
        if mo < 1:
            y, mo = y - 1, mo + 12
        try:
            t = datetime(y, mo, day, h, m, s, tzinfo=UTC)
        except ValueError:
            continue
        if t <= ref + timedelta(days=1):
            return t
    return None


def clock(s, fix):
    m = re.search(r"(\d\d):(\d\d):(\d\d)Z", s or "")
    if not m:
        return None
    t = fix.replace(hour=int(m[1]), minute=int(m[2]), second=int(m[3]))
    if t - fix > timedelta(hours=12):
        t -= timedelta(days=1)
    elif fix - t > timedelta(hours=12):
        t += timedelta(days=1)
    return t


def parse_vdm(text, ref):
    """List of vortex fixes. ref is the message time (UTC), used for the month."""
    out = []
    for chunk in re.split(r"VORTEX DATA MESSAGE", text)[1:]:
        chunk = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", chunk)).split())
        items, pos, found = {}, 0, []
        for c in "ABCDEFGHIJKLMNOPQRSTU":
            m = re.compile(r"(?:^|\s)%s\.\s" % c).search(chunk, pos)
            if m:
                found.append((c, m.start(), m.end()))
                pos = m.end() - 1
        for n, (c, _, b) in enumerate(found):
            items[c] = chunk[b:found[n + 1][1] if n + 1 < len(found) else len(chunk)].strip()

        a = re.search(r"(\d\d)/(\d\d):(\d\d):(\d\d)", items.get("A", ""))
        b = items.get("B", "")
        pt = re.search(r"([\d.]+) deg(?: ([\d.]+) min)? ([NS])\D*([\d.]+) deg(?: ([\d.]+) min)? ([EW])", b)
        if not a or not pt:
            continue
        t = near_time(ref, int(a[1]), (int(a[2]), int(a[3]), int(a[4])))
        if t is None:
            continue
        lat = (float(pt[1]) + float(pt[2] or 0) / 60) * (1 if pt[3] == "N" else -1)
        lon = (float(pt[4]) + float(pt[5] or 0) / 60) * (1 if pt[6] == "E" else -1)

        def kt(c):
            m = re.search(r"(\d+) kt", items.get(c, ""), re.I)
            return int(m[1]) if m else None

        def offset(c):
            m = re.search(r"(\d+) deg (\d+) nm", items.get(c, ""), re.I)
            return (int(m[1]), int(m[2])) if m else None

        f = dict(t=t, lat=lat, lon=lon, kind="vdm", items=items, eye=None, mslp=None,
                 drop_wind=None, extrap=False, sfc=[], fl=[], rmw=None)
        if pt[2]:                                   # message format used before 2018
            f["sfc"] = [(kt("D"), offset("E"), t)]
            m = re.search(r"\d+ deg (\d+) kt", items.get("F", ""))
            f["fl"] = [(int(m[1]) if m else None, offset("G"), t)]
            pressure, shape = items.get("H", ""), items.get("M", "")
        else:
            f["sfc"] = [(kt("H"), offset("I"), clock(items.get("I"), t) or t),
                        (kt("L"), offset("M"), clock(items.get("M"), t) or t)]
            f["fl"] = [(kt("J"), offset("K"), clock(items.get("K"), t) or t),
                       (kt("N"), offset("O"), clock(items.get("O"), t) or t)]
            pressure, shape = items.get("D", ""), items.get("G", "")
            f["drop_wind"] = kt("E")
        m = re.search(r"(\d{3,4}) mb", pressure, re.I)
        f["mslp"] = int(m[1]) if m else None
        f["extrap"] = "EXTRAP" in pressure.upper()
        f["sfc"] = [x for x in f["sfc"] if x[0]]
        f["fl"] = [x for x in f["fl"] if x[0]]
        best = max((x for x in f["fl"] if x[1]), default=None, key=lambda x: x[0])
        f["rmw"] = best[1][1] if best else None
        m = re.match(r"C(?:O)?(\d+)(?:-(\d+))?", shape)
        if m:                                       # circular, or concentric inner-outer
            f["eye"] = (0, float(m[1]), float(m[1]))
        m = re.match(r"E(\d+)/(\d+)/(\d+)", shape)
        if m:                                       # elliptical: axis (tens of deg)/long/short
            f["eye"] = (int(m[1]) * 10, float(m[2]), float(m[3]))
        level = re.search(r"(\d{3}) mb", items.get("C", ""), re.I)
        f["level"] = int(level[1]) if level else None

        u = re.match(r"(\S+)\s+(\S+)\s+(\S+)", items.get("U", items.get("Q", "")))
        f["aircraft"], f["code"], f["name"] = u.groups() if u else ("", "", "")
        s = re.match(r"\s*(AL|EP|CP)(\d\d)\d{4}", chunk)
        f["storm"] = s[2] + {"AL": "A", "EP": "E", "CP": "C"}[s[1]] if s else storm_key(f["code"])
        out.append(f)
    return out


# ============================================================== DOWNLOADS ====
def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("latin-1")


class Store:
    """Downloads each archive message once and keeps the parsed result."""

    def __init__(self, base, fetch=http_get):
        self.base, self.fetch = base.rstrip("/"), fetch
        self.files, self.lists = {}, {}
        self.jobs, self.guard = {}, threading.Lock()
        self.error = ""

    def listing(self, folder, day):
        """Archive file names for one UTC day, re-read every 45 s while the day is recent."""
        key = (folder, day)
        got = self.lists.get(key)
        old = datetime.now(UTC) - day > timedelta(hours=36)
        if got and (old or time.time() - got[0] < 45):
            return got[1]
        stamp = day.strftime("%Y%m%d")
        url = "%s/%d/%s/?P=%s" % (self.base, day.year, folder, quote("%s-*.%s*" % (folder, stamp), "*"))
        try:
            page = self.fetch(url)
        except urllib.error.HTTPError as e:
            if e.code != 404:                       # 404: folder not created yet this year
                raise
            page = ""
        names = sorted(set(re.findall(r'href="(%s-\w+\.%s\d{4}\.txt)"' % (folder, stamp), page)))
        self.lists[key] = (time.time(), names)
        return names

    def load(self, basins, start, end):
        """Download anything new between start and end."""
        want, self.error = [], ""
        first = (start - timedelta(hours=1)).strftime("%Y%m%d%H%M")
        last = (end + timedelta(minutes=30)).strftime("%Y%m%d%H%M")
        for b in basins:
            hdob, vdm, pages = BASINS[b]
            try:
                day = datetime(start.year, start.month, start.day, tzinfo=UTC)
                while day <= end:
                    for folder in (hdob, vdm):
                        for name in self.listing(folder, day):
                            if first <= name.split(".")[1] <= last and name not in self.files:
                                want.append((day.year, folder, name))
                    day += timedelta(days=1)
            except Exception as e:
                self.error = "NHC archive unavailable"
                print("Archive listing failed: %s" % e)
                if datetime.now(UTC) - end < timedelta(hours=1):
                    self.load_live(pages)

        def one(item):
            year, folder, name = item
            try:
                self.add(name, self.fetch("%s/%d/%s/%s" % (self.base, year, folder, name)))
            except Exception as e:
                self.error = "some messages missing"
                print("Fetch failed for %s: %s" % (name, e))    # retried on the next refresh
        if want:
            with ThreadPoolExecutor(6) as pool:
                list(pool.map(one, sorted(want, key=lambda w: w[2].split(".")[1], reverse=True)))

    def add(self, name, text):
        ref = datetime.strptime(name.split(".")[1], "%Y%m%d%H%M").replace(tzinfo=UTC)
        self.files[name] = (parse_hdob(text), parse_vdm(text, ref))

    def load_live(self, pages):
        for page in pages:
            try:
                text = self.fetch(LIVE % page)
                key = (page, zlib.crc32(text.encode("latin-1", "replace")))
                self.files[key] = (parse_hdob(html.unescape(text)), parse_vdm(text, datetime.now(UTC)))
            except Exception as e:
                print("Live page %s failed: %s" % (page, e))

    def ensure(self, basins, start, end, wait):
        """Refresh in the background; wait a few seconds. True when finished."""
        key = (tuple(basins), start.strftime("%Y%m%d%H"), end.strftime("%Y%m%d%H"))
        with self.guard:
            job = self.jobs.get(key)
            if not job or not job.is_alive():
                job = threading.Thread(target=self.load, args=(basins, start, end), daemon=True)
                self.jobs = {k: j for k, j in self.jobs.items() if j.is_alive()}
                self.jobs[key] = job
                job.start()
        job.join(wait)
        return not job.is_alive()

    def select(self, start, end):
        obs, fixes = {}, {}
        for ob_list, fix_list in list(self.files.values()):
            for o in ob_list:
                if start <= o["t"] <= end:
                    obs[(o["aircraft"], o["code"], o["t"])] = o
            for f in fix_list:
                if start - timedelta(hours=3) <= f["t"] <= end:
                    fixes[(f["storm"], f["aircraft"], f["t"])] = f   # corrections replace originals
        missions = {}
        for (aircraft, code, _), o in sorted(obs.items(), key=lambda kv: kv[0][2]):
            missions.setdefault((aircraft, code), []).append(o)
        return missions, sorted(fixes.values(), key=lambda f: f["t"])


# =============================================================== ANALYSIS ====
def distance(a, b, c, d):
    """Nautical miles between (a, b) and (c, d)."""
    x = math.radians(d - b) * math.cos(math.radians((a + c) / 2))
    return math.hypot(x, math.radians(c - a)) * 3440.065


def bearing(a, b, c, d):
    x = (d - b) * math.cos(math.radians((a + c) / 2))
    return math.degrees(math.atan2(x, c - a)) % 360


def move(lat, lon, deg, nm):
    la = lat + nm / 60.0 * math.cos(math.radians(deg))
    return la, lon + nm / 60.0 * math.sin(math.radians(deg)) / math.cos(math.radians((lat + la) / 2))


def find_centers(obs):
    """Center crossings seen in the flight data itself: a wind minimum with the
    pressure rising and the wind direction reversed on either side."""
    good = [o for o in obs if o["wspd"] is not None and o["wdir"] is not None and o["slp"]]
    hits, span = [], timedelta(minutes=20)
    for i, o in enumerate(good):
        if o["wspd"] > 30:
            continue
        j, k = i, i
        while j > 0 and o["t"] - good[j - 1]["t"] <= span:
            j -= 1
        while k + 1 < len(good) and good[k + 1]["t"] - o["t"] <= span:
            k += 1
        before, after = good[j:i], good[i + 1:k + 1]
        if len(before) < 8 or len(after) < 8:
            continue
        b, a = max(before, key=lambda x: x["wspd"]), max(after, key=lambda x: x["wspd"])
        side = min(b["wspd"], a["wspd"])
        turn = abs((b["wdir"] - a["wdir"] + 180) % 360 - 180)
        if side >= 20 and o["wspd"] <= side * 0.4 and turn >= 90 and \
                b["slp"] - o["slp"] >= 2 and a["slp"] - o["slp"] >= 2:
            hits.append((o, min(x["slp"] for x in good[max(0, i - 4):i + 5])))
    out = []
    for o, slp in hits:
        if out and o["t"] - out[-1][0]["t"] < timedelta(minutes=25):
            if o["wspd"] < out[-1][0]["wspd"]:
                out[-1] = (o, slp)
        else:
            out.append((o, slp))
    return [dict(t=o["t"], lat=o["lat"], lon=o["lon"], kind="est", mslp=round(slp), extrap=True,
                 eye=None, rmw=None, sfc=[], fl=[], items={}, drop_wind=None, level=None,
                 aircraft=o["aircraft"], code=o["code"], name=o["name"], storm=storm_key(o["code"]))
            for o, slp in out]


def build_tracks(missions, fixes):
    """storm key -> time-ordered centers (official fixes plus flight-data estimates)."""
    tracks = {}
    for f in fixes:
        tracks.setdefault(f["storm"], []).append(f)
    for obs in missions.values():
        for c in find_centers(obs):
            official = [f for f in fixes if f["storm"] == c["storm"]
                        and abs(f["t"] - c["t"]) <= timedelta(minutes=20)]
            if not official:
                tracks.setdefault(c["storm"], []).append(c)
    for storm, tr in tracks.items():
        tr.sort(key=lambda f: f["t"])
        keep = []
        for f in tr:                                # two aircraft can fix the same pass
            if keep and f["t"] - keep[-1]["t"] < timedelta(minutes=5):
                continue
            keep.append(f)
        rmw = None
        for n, f in enumerate(keep):
            rmw = f["rmw"] or rmw
            f["rmw_used"] = rmw
            f["motion"] = None
            for g in keep[:n]:
                hrs = (f["t"] - g["t"]).total_seconds() / 3600
                if 1 <= hrs <= 6:                   # longest baseline up to 6 h
                    f["motion"] = (bearing(g["lat"], g["lon"], f["lat"], f["lon"]),
                                   distance(g["lat"], g["lon"], f["lat"], f["lon"]) / hrs)
                    break
        tracks[storm] = keep
    return tracks


def center_at(track, t):
    """(lat, lon, fix in effect) at time t, moving evenly between fixes."""
    prev = nxt = None
    for f in track:
        if f["t"] <= t:
            prev = f
        else:
            nxt = f
            break
    if prev is None:
        if nxt and nxt["t"] - t <= timedelta(minutes=90):
            return nxt["lat"], nxt["lon"], nxt
        return None
    if nxt and nxt["t"] - prev["t"] <= timedelta(hours=6):
        w = (t - prev["t"]) / (nxt["t"] - prev["t"])
        return (prev["lat"] + w * (nxt["lat"] - prev["lat"]),
                prev["lon"] + w * (nxt["lon"] - prev["lon"]), prev)
    return (prev["lat"], prev["lon"], prev) if t - prev["t"] <= timedelta(minutes=HOLD_MIN) else None


def factor(p, eyewall):
    """Flight-level to surface factor for a flight pressure (mb), or None if too high up."""
    if p is None or p < 650:
        return None
    col = 1 if eyewall else 2
    if p <= FACTORS[0][0]:
        return FACTORS[0][col]
    for lo, hi in zip(FACTORS, FACTORS[1:]):
        if p <= hi[0]:
            return lo[col] + (hi[col] - lo[col]) * (p - lo[0]) / (hi[0] - lo[0])
    return FACTORS[-1][col]


def surface_winds(missions, tracks):
    """Adds the surface wind to every observation: sfc (kt) and sfc_src ("SFMR"/"est").
    red and red_f are the flight-level wind reduced to the surface and its factor.
    The reduced wind is only used when the SFMR is really out (SFMR_GAP_MIN), so a
    brief dropout never puts a mismatched value in the middle of measured winds."""
    gap = timedelta(minutes=SFMR_GAP_MIN)
    for obs in missions.values():
        track = tracks.get(storm_key(obs[0]["code"]), [])
        measured = [o["t"] for o in obs if o["sfmr"] is not None]
        for o in obs:
            c = center_at(track, o["t"]) if track else None
            eyewall = bool(c) and distance(c[0], c[1], o["lat"], o["lon"]) <= 1.5 * (c[2]["rmw_used"] or 25)
            k = factor(o["p"], eyewall)
            o["red"] = int(o["wmax"] * k + 0.5) if k and o["wmax"] is not None else None
            o["red_f"] = k
            o["sfc"], o["sfc_src"] = o["sfmr"], "SFMR"
            if o["sfmr"] is None and not any(abs(t - o["t"]) <= gap for t in measured):
                o["sfc"], o["sfc_src"] = o["red"], "est"


# ================================================================== ICONS ====
def color_index(kt):
    n = 0
    for i, (lo, _, _) in enumerate(SCALE):
        if kt >= lo:
            n = i
    return n


def rgb(kt):
    return SCALE[color_index(kt)][1]


BARBS = []                       # (color index, barb speed) for each barb icon
for _kt in range(0, 201):
    _pair = (color_index(_kt), int((_kt + 2.5) // 5) * 5)
    if _pair not in BARBS:
        BARBS.append(_pair)


def barb_icon(kt):
    return BARBS.index((color_index(min(kt, 200)), int((min(kt, 200) + 2.5) // 5) * 5)) + 1


class Sheet:
    """Anti-aliased icon sheet drawn from distance fields; no imaging library needed."""

    def __init__(self, cell, cols, count, scale):
        self.s, self.n = scale, int(round(cell * scale / 2)) * 2
        self.cols, self.rows = cols, -(-count // cols)
        self.w, self.h = self.n * cols, self.n * self.rows
        self.px = bytearray(self.w * self.h * 4)

    def draw(self, index, shapes, color, halo=1.3, halo_color=(0, 0, 0)):
        """shapes: ('line', x1, y1, x2, y2, half-width), ('poly', points), ('ring', x, y, r, half-width).
        Coordinates are pixels from the icon center, y up."""
        n, s = self.n, self.s
        ox, oy = (index % self.cols) * n, (index // self.cols) * n
        dist = {}
        for sh in shapes:
            pts = sh[1] if sh[0] == "poly" else \
                [(sh[1], sh[2]), (sh[3], sh[4])] if sh[0] == "line" else \
                [(sh[1] - sh[3], sh[2] - sh[3]), (sh[1] + sh[3], sh[2] + sh[3])]
            pad = (halo + 2.5 + (sh[-1] if sh[0] != "poly" else 0)) * s
            xs, ys = [p[0] * s for p in pts], [p[1] * s for p in pts]
            for j in range(max(0, int(n / 2 - max(ys) - pad)), min(n, int(n / 2 - min(ys) + pad) + 1)):
                for i in range(max(0, int(n / 2 + min(xs) - pad)), min(n, int(n / 2 + max(xs) + pad) + 1)):
                    d = self.sdf(sh, (i + 0.5 - n / 2) / s, (n / 2 - j - 0.5) / s) * s
                    if d < dist.get((i, j), 1e9):
                        dist[(i, j)] = d
        for (i, j), d in dist.items():
            fill = min(1.0, max(0.0, 0.5 - d))
            edge = min(1.0, max(0.0, 0.5 - (d - halo * s)))
            if edge <= 0:
                continue
            k = ((oy + j) * self.w + ox + i) * 4
            for c in range(3):
                self.px[k + c] = int(color[c] * fill + halo_color[c] * (1 - fill) + 0.5)
            self.px[k + 3] = int(edge * 255 + 0.5)

    @staticmethod
    def sdf(sh, x, y):
        def seg(x1, y1, x2, y2):
            dx, dy = x2 - x1, y2 - y1
            q = dx * dx + dy * dy
            u = 0 if q == 0 else max(0, min(1, ((x - x1) * dx + (y - y1) * dy) / q))
            return math.hypot(x - x1 - u * dx, y - y1 - u * dy)
        if sh[0] == "line":
            return seg(*sh[1:5]) - sh[5]
        if sh[0] == "ring":
            return abs(math.hypot(x - sh[1], y - sh[2]) - sh[3]) - sh[4]
        pts, inside, best = sh[1], False, 1e9
        for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
            best = min(best, seg(x1, y1, x2, y2))
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
        return -best if inside else best

    def png(self, alpha=1.0):
        px = bytearray(self.px)
        px[3::4] = px[3::4].translate(bytes(int(a * alpha + 0.5) for a in range(256)))
        raw = b"".join(b"\0" + bytes(px[r * self.w * 4:(r + 1) * self.w * 4]) for r in range(self.h))

        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 6, 0, 0, 0)) \
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def barb_shapes(kt):
    """Wind barb for a north wind: shaft up, feathers clockwise (Northern Hemisphere)."""
    if kt < 5:
        return [("ring", 0, 0, 5, 0.9)]
    flags, rest = divmod(int(kt), 50)
    fulls, halves = divmod(rest, 10)
    need = flags * 7.5 + (2 if flags else 0) + (fulls + (1 if halves else 0)) * 5
    top, w, k = 33.0, 1.0, min(1.0, 36.0 / need)    # squeeze very high winds onto the shaft
    y, shapes = top, [("line", 0, 0, 0, top, w)]
    for _ in range(flags):
        shapes.append(("poly", [(0, y), (13, y + 3), (0, y - 6 * k)]))
        y -= 7.5 * k
    if flags:
        y -= 2 * k
    for _ in range(fulls):
        shapes.append(("line", 0, y, 13, y + 5, w))
        y -= 5 * k
    if halves:
        if not flags and not fulls:
            y -= 5
        shapes.append(("line", 0, y, 6.5, y + 2.5, w))
    return shapes


def mirror(half):
    return half + [(-x, y) for x, y in reversed(half) if x]


C130 = mirror([(0, 15), (1.8, 13), (2, 5), (17, 4), (17, 1.5), (2, 0.5), (1.6, -9), (7, -11), (7, -13), (0, -13.5)])
P3 = mirror([(0, 15), (1.5, 13), (1.7, 5), (15, 3), (15, 1), (1.7, -0.5), (1.4, -8), (6.5, -10), (6.5, -12), (0.8, -12), (0, -17)])
JET = mirror([(0, 16), (1.5, 13), (1.6, 4), (14, -6), (14, -8.5), (1.6, -3.5), (1.4, -9), (6, -13), (6, -14.5), (0, -14)])
ENGINES = [("line", s * x, 3, s * x, 7, 0.9) for s in (-1, 1) for x in (6, 11)]


def spiral():
    """Rotating storm symbol, Northern Hemisphere."""
    out = [("ring", 0, 0, 6, 2.2)]
    for turn in (0, 180):
        pts = [(6.5 + 9 * u * u, math.radians(180 - 125 * u + turn)) for u in (k / 10.0 for k in range(11))]
        pts = [(r * math.cos(a), r * math.sin(a)) for r, a in pts]
        out += [("line",) + p + q + (2.2 - 0.12 * k,) for k, (p, q) in enumerate(zip(pts, pts[1:]))]
    return out


def make_icons(scale):
    """name -> (sheet, png bytes)"""
    sheets = {}
    b = Sheet(82, 10, len(BARBS), scale)
    for i, (c, kt) in enumerate(BARBS):
        b.draw(i, barb_shapes(kt), SCALE[c][1])
    d = Sheet(16, 10, 20, scale)                    # row 1 filled, row 2 hollow, last = no data
    for i, col in enumerate([x[1] for x in SCALE] + [(130, 130, 130)]):
        d.draw(i, [("line", 0, 0, 0, 0, 3.4)], col, 1.2)
        d.draw(10 + i, [("ring", 0, 0, 3.4, 1.0)], col, 1.2)
    p = Sheet(42, 3, 3, scale)
    p.draw(0, [("poly", C130)] + ENGINES, (255, 255, 255), 1.6)
    p.draw(1, [("poly", P3)] + ENGINES, (150, 215, 255), 1.6)
    p.draw(2, [("poly", JET)], (150, 215, 255), 1.6)
    v = Sheet(42, 3, 3, scale)
    v.draw(0, spiral(), (255, 40, 40), 1.8, (255, 255, 255))
    v.draw(1, [("ring", 0, 0, 7, 1.2), ("line", -11, 0, -4, 0, 1.0), ("line", 4, 0, 11, 0, 1.0),
               ("line", 0, -11, 0, -4, 1.0), ("line", 0, 4, 0, 11, 1.0)], (255, 90, 90), 1.4, (255, 255, 255))
    v.draw(2, [("line", -3.5, -3.5, 3.5, 3.5, 1.0), ("line", -3.5, 3.5, 3.5, -3.5, 1.0)], (255, 90, 90), 1.3)
    for name, s, alpha in (("barbs", b, 1), ("barbs2", b, 0.6), ("barbs3", b, 0.3), ("dots", d, 1), ("planes", p, 1), ("vortex", v, 1)):
        sheets[name] = (s, s.png(alpha))
    return sheets


def plane_icon(aircraft):
    if aircraft in ("NOAA2", "NOAA3"):
        return 2                                    # P-3 Orion
    if aircraft == "NOAA9":
        return 3                                    # Gulfstream
    return 1                                        # C-130


# =========================================================== DRAWING LIST ====
# Every item: (type, t0, t1, view range nm, ...). Two writers turn the list into
# GRLevel2 or GREarth text, so both programs always show the same thing.
def fmt_wind(kt, units):
    return "%.0f %s" % ((kt * KT_MPH, "mph") if units == "mph" else (kt, "kt"))


def both(kt):
    return "%.0f mph / %d kt" % (kt * KT_MPH, kt)


COMPASS = "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split()


def ob_hover(o):
    rows = ["%s %s  %s" % (o["aircraft"], o["name"], o["t"].strftime("%H:%M:%SZ %m/%d"))]
    if o["sfc"] is not None:
        rows.append("Surface: %s (%s)" % (both(o["sfc"]), "SFMR" if o["sfc_src"] == "SFMR" else "estimate"))
    if o["wspd"] is not None:
        rows.append("Flight level: %s from %03d deg" % (both(o["wspd"]), o["wdir"] or 0))
        if o["wmax"] is not None:
            rows.append("10-sec peak: %s" % both(o["wmax"]))
        if o["red"] is not None:
            rows.append("Reduced to surface: %s (%.0f%%)" % (both(o["red"]), o["red_f"] * 100))
    if o["alt"] is not None and o["p"]:
        rows.append("Altitude: {:,.0f} ft ({:.1f} mb)".format(o["alt"] * 3.28084, o["p"]))
    if o["slp"]:
        rows.append("Extrap SLP: %.1f mb" % o["slp"])
    if o["temp"] is not None:
        rows.append("Temp: %.1f C" % o["temp"] + (", dewpoint %.1f C" % o["dew"] if o["dew"] is not None else ""))
    if o["rain"]:
        rows.append("Rain rate: %d mm/hr" % o["rain"])
    return "\\n".join(rows)


def vortex_hover(f):
    if f["kind"] == "est":
        rows = ["%s center from flight data" % (f["name"] or f["storm"]), f["t"].strftime("%H:%MZ %m/%d") + " " + f["aircraft"],
                "Unofficial: wind minimum, no vortex message yet", "Extrap SLP: %d mb" % f["mslp"]]
    else:
        rows = ["%s vortex fix  %s" % (f["name"], f["t"].strftime("%H:%M:%SZ %m/%d")),
                "%s  %.2f, %.2f" % (f["aircraft"], f["lat"], f["lon"])]
        if f["mslp"]:
            rows.append("Min SLP: %d mb%s" % (f["mslp"], " (extrap)" if f["extrap"] else " (sonde)"))
            if f["drop_wind"] and not f["extrap"]:
                rows.append("Est. MSLP: %d mb (sonde had %d kt)" % (f["mslp"] - int(f["drop_wind"] / 10.0 + 0.5), f["drop_wind"]))
        for title, key in (("Max surface", "sfc"), ("Max flight level", "fl")):
            if f[key]:
                kt, off, _ = max(f[key], key=lambda x: x[0])
                rows.append("%s: %s%s" % (title, both(kt), ", %d deg %d nm" % off if off else ""))
        est = vortex_surface_est(f)
        if est:
            rows.append("Surface est. from flight level: %s" % both(est))
        if f["items"].get("G", "NA") != "NA" and f["eye"]:
            a, big, small = f["eye"]
            rows.append("Eye: %s, %s" % (f["items"].get("F", "").title() or "NA", "%g nm" % big if big == small else "%g x %g nm" % (big, small)))
        q, p = (re.match(r"-?\d+", f["items"].get(c, "")) for c in "QP")
        if q and p:
            rows.append("Temp inside/outside: %s C / %s C" % (q[0], p[0]))
    if f.get("motion"):
        deg, kt = f["motion"]
        rows.append("Motion between fixes: %s %s" % (COMPASS[int((deg + 11.25) // 22.5) % 16], both(int(kt + 0.5))))
    return "\\n".join(rows)


def vortex_surface_est(f):
    if not f["fl"]:
        return None
    return int(max(x[0] for x in f["fl"]) * (factor(f["level"] or 700, True) or 0.9) + 0.5)


def thin(obs, value):
    """Detail level 0-4 for each observation. The strongest wind in each block of
    2, 4, 8, 16 reports survives zooming out, so peaks are never thinned away."""
    level = [0] * len(obs)
    for k in range(1, 5):
        blocks = {}
        for i, o in enumerate(obs):
            v = value(o)
            if v is not None:
                key = int(o["t"].timestamp() // 30) >> k
                if key not in blocks or v > blocks[key][0]:
                    blocks[key] = (v, i)
        for _, i in blocks.values():
            level[i] = max(level[i], k)
    return level


BARB_RANGE = (60, 120, 240, 480, 999)
DOT_RANGE = (200, 400, 999, 999, 999)


def draw_track(items, obs, track_hours, dot_value):
    lv = thin(obs, dot_value)
    for i, o in enumerate(obs):
        kt = dot_value(o)
        icon = 10 if kt is None else color_index(kt) + 1
        if kt is not None and o["sfc_src"] == "est" and dot_value(o) == o["sfc"]:
            icon += 10
        items.append(("icon", o["t"], o["t"] + timedelta(hours=track_hours), DOT_RANGE[lv[i]],
                      o["lat"], o["lon"], 0, "dots", icon, ob_hover(o)))


def draw_barbs(items, obs, trail, value, fade):
    lv = thin(obs, value)
    parts = 3 if fade else 1
    for i, o in enumerate(obs):
        kt = value(o)
        if kt is None or o["wdir"] is None:
            continue
        for k in range(parts):
            items.append(("icon", o["t"] + timedelta(minutes=trail * k / parts), o["t"] + timedelta(minutes=trail * (k + 1) / parts),
                          BARB_RANGE[lv[i]], o["lat"], o["lon"], o["wdir"] % 360, SHEETS[k], barb_icon(kt), ""))


def draw_numbers(items, obs, trail, units):
    """Surface wind next to each barb, opposite the shaft, until the barb is nearly gone."""
    lv = thin(obs, lambda o: o["sfc"])
    for i, o in enumerate(obs):
        if o["sfc"] is None or o["wdir"] is None or lv[i] < 1:
            continue
        a = math.radians(o["wdir"])
        v = o["sfc"] * (KT_MPH if units == "mph" else 1)
        items.append(("text", o["t"], o["t"] + timedelta(minutes=trail * 2 / 3), BARB_RANGE[lv[i]] / 2,
                      o["lat"], o["lon"], -17 * math.sin(a), -14 * math.cos(a), 1, rgb(o["sfc"]), "%.0f" % v, ""))


def draw_plane(items, obs):
    heading, last = 0.0, obs[-1]
    for n, o in enumerate(obs):
        q = obs[max(0, n - 2)]                      # positions are whole minutes of arc: use a longer leg
        if distance(q["lat"], q["lon"], o["lat"], o["lon"]) > 1.5:
            heading = bearing(q["lat"], q["lon"], o["lat"], o["lon"])
        hold = timedelta(minutes=PLANE_HOLD_MIN)
        t1 = min(obs[n + 1]["t"], o["t"] + hold) if o is not last else o["t"] + hold
        items.append(("icon", o["t"], t1, 999, o["lat"], o["lon"], round(heading), "planes",
                      plane_icon(o["aircraft"]), ob_hover(o)))
        items.append(("text", o["t"], t1, 999, o["lat"], o["lon"], 0, -28, 1, (255, 255, 255), o["aircraft"], ""))


def draw_peak(items, obs, value, tag, units, dy, hours=3):
    """Label on the strongest wind of the last few hours; it moves when beaten."""
    runs, span = [], timedelta(hours=hours)
    for i, o in enumerate(obs):
        best = None
        for q in reversed(obs[:i + 1]):
            if o["t"] - q["t"] > span:
                break
            if value(q) is not None and (best is None or value(q) > value(best)):
                best = q
        if best is None or value(best) < 34:
            continue
        if runs and runs[-1][0] is best:
            runs[-1][2] = o["t"]
        else:
            if runs:
                runs[-1][2] = o["t"]
            runs.append([best, o["t"], o["t"]])
    for n, (q, a, b) in enumerate(runs):
        if n == len(runs) - 1:
            b = q["t"] + span
        elif b - a < timedelta(minutes=3):
            continue
        kt = value(q)
        items.append(("text", a, b, 999, q["lat"], q["lon"], 0, dy, 2, rgb(kt),
                      "%s %s" % (tag, fmt_wind(kt, units)), ob_hover(q)))


def ellipse(lat, lon, eye):
    axis, big, small = eye
    pts = []
    for k in range(37):
        a = math.radians(k * 10)
        x, y = small / 2 * math.sin(a), big / 2 * math.cos(a)     # y along the long axis
        pts.append(move(lat, lon, axis + math.degrees(math.atan2(x, y)), math.hypot(x, y)))
    return pts


def draw_vortex(items, track, end, units, winds):
    step = timedelta(minutes=STEP_MIN)
    for n, f in enumerate(track):
        nxt = track[n + 1] if n + 1 < len(track) else None
        stop = nxt["t"] if nxt and nxt["t"] - f["t"] <= timedelta(hours=6) else f["t"] + timedelta(minutes=HOLD_MIN)
        hover, t = vortex_hover(f), f["t"]
        icon = 1 if f["kind"] == "vdm" else 2
        eye = f["eye"]
        while t < stop:
            t1 = min(t + step, stop)
            spin = round(-SPIN_DEG_MIN * t.timestamp() / 60) % 360 if icon == 1 else 0
            lat, lon, _ = center_at(track, t)
            if t > f["t"] and (lat, lon) != (f["lat"], f["lon"]):
                items.append(("line", t, t1, 999, 2, (255, 90, 90), [(f["lat"], f["lon"]), (lat, lon)], ""))
            if eye and eye[1] == eye[2]:
                items.append(("ring", t, t1, 300, 2, (255, 255, 255), lat, lon, eye[1] / 2))
            elif eye:
                items.append(("line", t, t1, 300, 2, (255, 255, 255), ellipse(lat, lon, eye), ""))
            items.append(("icon", t, t1, 999, lat, lon, spin, "vortex", icon, hover))
            if f["mslp"]:
                items.append(("text", t, t1, 999, lat, lon, 0, -26, 2, (255, 255, 255),
                              "%d mb%s" % (f["mslp"], "" if f["kind"] == "vdm" else " est"), ""))
            t = t1
        late = end + timedelta(hours=6)
        items.append(("icon", stop, late, 400, f["lat"], f["lon"], 0, "vortex", 3, hover))
        if nxt and stop == nxt["t"]:
            items.append(("line", nxt["t"], late, 999, 2, (255, 90, 90),
                          [(f["lat"], f["lon"]), (nxt["lat"], nxt["lon"])], ""))
        if winds:                                   # max winds reported in the vortex message
            for key, tag in (("sfc", "SFC"), ("fl", "FL")):
                for kt, off, when in f[key]:
                    if off:
                        la, lo = move(f["lat"], f["lon"], *off)
                        a = max(when, f["t"])
                        if a < stop:
                            hv = "%s max %s\\n%s\\n%d deg %d nm from center" % (
                                "Surface" if key == "sfc" else "Flight level", when.strftime("%H:%MZ"), both(kt), off[0], off[1])
                            items.append(("icon", a, stop, 400, la, lo, 0, "dots", color_index(kt) + 1, hv))
                            items.append(("text", a, stop, 250, la, lo, 0, 14 if key == "sfc" else -14, 1, rgb(kt),
                                          "%s %s" % (tag, fmt_wind(kt, units)), hv))


PRODUCTS = {
    "recon":   "Everything: flight-level barbs, surface wind dots and numbers, aircraft, vortex",
    "surface": "Surface wind estimate barbs (SFMR, or reduced flight level) and aircraft",
    "flight":  "Flight-level wind barbs and aircraft",
    "vortex":  "Vortex fixes, eye, pressure and reported max winds",
}


def build_items(product, missions, tracks, end, trail, track_hours, units, fade):
    items = []
    sfc, fl = (lambda o: o["sfc"]), (lambda o: o["wspd"])
    if product != "vortex":
        for obs in missions.values():
            draw_track(items, obs, track_hours, fl if product == "flight" else sfc)
        for obs in missions.values():
            draw_barbs(items, obs, trail, sfc if product == "surface" else fl, fade)
            if product == "recon":
                draw_numbers(items, obs, trail, units)
    if product in ("recon", "vortex"):
        for track in tracks.values():
            draw_vortex(items, track, end, units, product == "vortex")
    if product != "vortex":
        for obs in missions.values():
            draw_plane(items, obs)
            if product in ("recon", "surface"):
                if any(o["sfmr"] is not None for o in obs):
                    draw_peak(items, obs, lambda o: o["sfmr"], "SFC", units, 17)
                else:
                    draw_peak(items, obs, sfc, "SFC est", units, 17)
            if product in ("recon", "flight"):
                draw_peak(items, obs, lambda o: o["wmax"], "FL", units, -17)
    return items


# ================================================================ WRITERS ====
def clean(s):
    return s.replace('"', "'")


def write_gr(items, title, refresh, icons, root, at=None, ring=False, shift=0):
    """GR2Analyst text (classic placefile format).
    at:    write one still frame for this time, with no times in the file
    ring:  use the Ring statement (GR2Analyst 3.5.0.1 and later, placefile version 1.6)
    root:  web address of the icons, or None for a file on disk with its icons beside it
    shift: hours added to every time, for archived scans that come out an hour off"""
    out = ["; Hurricane Hunter recon - NHC HDOB and vortex messages", "Title: " + title]
    if root:
        out.append("RefreshSeconds: %d" % refresh)
    out += ['Font: 1, 12, 1, "Arial"', 'Font: 2, 15, 1, "Arial"']
    files = {}
    for n, name in enumerate(SHEETS, 1):
        s = icons[name][0]
        files[name] = n
        out.append('IconFile: %d, %d, %d, %d, %d, "%s.png"' % (n, s.n, s.n, s.n // 2, s.n // 2, (root + "/icons/" if root else "recon_") + name))
    now, stamp = {}, lambda t: (t + timedelta(hours=shift)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def state(key, value, line):
        if now.get(key) != value:
            now[key] = value
            out.append(line)
    for it in items:
        kind, t0, t1, rng = it[:4]
        if at:
            if not t0 <= at < t1:
                continue
        else:
            span = stamp(t0) + " " + stamp(t1)
            state("t", span, "TimeRange: " + span)
        state("r", rng, "Threshold: %g" % rng)
        if kind == "icon":
            _, _, _, _, lat, lon, ang, sheet, idx, hover = it
            out.append("Icon: %.4f, %.4f, %03d, %d, %d%s" % (lat, lon, ang, files[sheet], idx, ', "%s"' % clean(hover) if hover else ""))
        elif kind == "text":
            _, _, _, _, lat, lon, dx, dy, font, col, text, hover = it
            state("c", col, "Color: %d %d %d" % col)
            out += ["Object: %.4f, %.4f" % (lat, lon),
                    ' Text: %.0f, %.0f, %d, "%s"%s' % (dx, dy, font, clean(text), ', "%s"' % clean(hover) if hover else ""), "End:"]
        elif kind == "ring" and ring:
            _, _, _, _, width, col, lat, lon, nm = it
            state("c", col, "Color: %d %d %d" % col)
            out.append("Ring: %.4f, %.4f, %.2f, %d" % (lat, lon, nm * KM_NM, width))
        else:
            if kind == "ring":
                it = it[:6] + (ellipse(it[6], it[7], (0, it[8] * 2, it[8] * 2)), "")
            _, _, _, _, width, col, pts, hover = it
            state("c", col, "Color: %d %d %d" % col)
            out.append("Line: %d, 0%s" % (width, ', "%s"' % clean(hover) if hover else ""))
            out += [" %.4f, %.4f" % p for p in pts] + ["End:"]
    return "\r\n".join(out) + "\r\n"


def write_earth(items, title, refresh, icons, root, at=None):
    """GREarth 3 text (Placefile { ... } block format)."""
    out = ["// Hurricane Hunter recon - NHC HDOB and vortex messages", "Placefile", "{",
           ' Title = "%s"' % clean(title), " Refresh = %d" % refresh]
    for h, size in (("f1", 13), ("f2", 17)):
        out.append(' Define Font { Handle = "%s" Face = "Arial" Size = %d Bold = true }' % (h, size))
    for name in SHEETS:
        s = icons[name][0]
        out.append(' Define Iconsheet { Handle = "%s" File = "%s/icons/%s.png" nIcons = { %d, %d } Center = { %d, %d } }'
                   % (name, root, name, s.cols, s.rows, s.n // 2, s.n // 2))
    now = {}

    def state(key, value, line):
        if now.get(key) != value:
            now[key] = value
            out.append(line)
    for it in items:
        kind, t0, t1, rng = it[:4]
        if at:
            if not t0 <= at < t1:
                continue
        else:
            span = '"%s", "%s"' % (t0.strftime("%Y-%m-%dT%H:%M:%SZ"), t1.strftime("%Y-%m-%dT%H:%M:%SZ"))
            state("t", span, " TimeRange = { %s }" % span)
        state("r", rng, " MaxMpp = %d" % (9999 if rng >= 999 else rng * 1852 / 800))
        if kind == "icon":
            _, _, _, _, lat, lon, ang, sheet, idx, hover = it
            out.append(' Icon { Sheet = "%s" Index = %d Pos = { %.4f, %.4f }%s%s }' % (
                sheet, idx - 1, lat, lon, " Azimuth = %d" % ang if ang else "", ' Hover = "%s"' % clean(hover) if hover else ""))
        elif kind == "text":
            _, _, _, _, lat, lon, dx, dy, font, col, text, hover = it
            text = clean(text)                      # v3 has no pixel offsets, so pad with a line or spaces
            if abs(dy) >= abs(dx):
                text, val, hal = (text + "\\n ", "Bottom", "Center") if dy > 0 else (" \\n" + text, "Top", "Center")
            else:
                text, val, hal = ("   " + text, "Center", "Left") if dx > 0 else (text + "   ", "Center", "Right")
            out.append(' Text { Font = "f%d" Pos = { %.4f, %.4f } String = "%s" Color = { %d, %d, %d } Valign = %s Halign = %s%s }' % (
                (font, lat, lon, text) + col + (val, hal, ' Hover = "%s"' % clean(hover) if hover else "")))
        elif kind == "ring":
            _, _, _, _, width, col, lat, lon, nm = it
            out.append(" Ring { Center = { %.4f, %.4f } Radius = %.2f LineWidth = %d LineColor = { %d, %d, %d } BorderWidth = 1 }" % (
                (lat, lon, nm * KM_NM, width) + col))
        else:
            _, _, _, _, width, col, pts, hover = it
            out.append(" Line { LineWidth = %d LineColor = { %d, %d, %d } BorderWidth = 1 Points = { %s }%s }" % (
                (width,) + col + (", ".join("{ %.4f, %.4f }" % p for p in pts), ' Hover = "%s"' % clean(hover) if hover else "")))
    return "\n".join(out + ["}"]) + "\n"


# ================================================================= SERVER ====
CASES = [("Helene, FL Big Bend (2024)", "202409270330", 6), ("Isaias, Carolinas (2020)", "202008040400", 5),
         ("Dorian, Cape Hatteras (2019)", "201909061430", 6), ("Florence, NC landfall (2018)", "201809141130", 6)]

PAGE = """<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Recon placefiles</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font:15px/1.45 "Segoe UI",Arial,sans-serif;background:#12161d;color:#e8ecf2;max-width:820px;margin:24px auto;padding:0 16px}
h1{font-size:22px}h2{margin:30px 0 8px;font-size:18px}a{color:#7cc4ff}p{margin:6px 0}.dim{color:#9aa8b8}
.u{display:grid;grid-template-columns:1fr auto;gap:4px 12px;align-items:center;padding:9px 0;border-bottom:1px solid #2a3340}
.u code{font:14px Consolas,monospace;overflow-wrap:anywhere}.u span{grid-column:1;color:#9aa8b8;font-size:13px}
.k{display:inline-block;padding:4px 9px;margin:2px;color:#000;font-weight:600;border-radius:3px}
form{display:flex;flex-wrap:wrap;gap:10px;align-items:end}label{font-size:13px;color:#9aa8b8}
input,select{display:block;font:15px "Segoe UI",Arial;padding:7px 9px;background:#1c232d;color:#e8ecf2;border:1px solid #38424f;border-radius:5px}
button{font:600 14px "Segoe UI",Arial;padding:8px 14px;background:#33404f;color:#fff;border:0;border-radius:5px;cursor:pointer}.go{background:#2f74d0}
button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid #9cc2ff}#msg{margin-top:12px}summary{cursor:pointer}</style>
<h1>Hurricane Hunter recon</h1>
<h2>Live</h2><p class="dim">Draws only while GR2Analyst is polling.</p>%(live)s
<h2>Archive</h2><p class="dim">Saves placefiles to add in GR2Analyst with that storm's radar files loaded.</p>
<form id="f"><label>Storm<select id="c">%(cases)s<option value="">Custom</option></select></label>
<label>End (UTC)<input id="e" size="13" placeholder="YYYYMMDDHHMM"></label><label>Hours<input id="h" size="3"></label>
<label>Time shift<select id="s"><option value="0">None</option><option value="-1">-1 hour</option><option value="1">+1 hour</option></select></label>
<button class="go">Build</button><button type="button" id="open">Open folder</button></form><div id="msg" role="status"></div><div id="out"></div>
<h2>Wind colors</h2>%(legend)s
<details style="margin-top:26px"><summary>Options and GREarth</summary>
<p>Add to a live link after <b>?</b>, joined with <b>&amp;</b>: units=kt, trail=60 (minutes each barb stays), track=6 (hours of dots), hours=12, mission=AF306, fade=0, static=1 (no times).</p>
%(earth)s</details>
<script>const $=i=>document.getElementById(i),post=(u,b)=>fetch(u,{method:'POST',headers:{'X-Recon':'1'},body:JSON.stringify(b||{})}).then(r=>r.json());
function copies(){document.querySelectorAll('[data-t]').forEach(b=>b.onclick=()=>navigator.clipboard.writeText(b.dataset.t).then(()=>{b.textContent='Copied';setTimeout(()=>b.textContent='Copy',1200)}))}
function pick(){const v=$('c').value.split(' ');if(v[0]){$('e').value=v[0];$('h').value=v[1]}}$('c').onchange=pick;pick();copies();
$('e').oninput=$('h').oninput=()=>$('c').value='';
$('open').onclick=()=>post('/open').then(r=>{if(r.error)$('msg').textContent=r.error});
$('f').onsubmit=async v=>{v.preventDefault();$('out').textContent='';$('msg').textContent='Downloading from NHC...';let r;
try{r=await post('/build',{end:$('e').value,hours:$('h').value,shift:$('s').value})}catch(e){r={error:'The recon window is closed. Start it again.'}}
$('msg').textContent=r.error||r.title;(r.files||[]).forEach(f=>{const d=document.createElement('div');d.className='u';
d.innerHTML='<code></code><button>Copy</button><span></span>';d.children[0].textContent=f[0];d.children[1].dataset.t=f[1];d.children[2].textContent=f[2];$('out').append(d)});copies()}</script></html>"""


def index_page(root):
    row = lambda u, t: '<div class="u"><code>%s</code><button data-t="%s">Copy</button><span>%s</span></div>' % (u, u, t)
    return PAGE % dict(live="".join(row("%s/%s.txt" % (root, n), t) for n, t in PRODUCTS.items()),
                       earth="".join(row("%s/earth/%s.txt" % (root, n), "GREarth 3") for n in PRODUCTS),
                       cases="".join('<option value="%s %d">%s</option>' % (e, h, html.escape(n)) for n, e, h in CASES),
                       legend="".join('<span class="k" style="background:rgb%s">%s</span>' % (c, n) for _, c, n in SCALE))


def limited(q, key, default, lo, hi):
    try:
        return min(hi, max(lo, float(q[key])))
    except (KeyError, ValueError, TypeError):
        return default


def end_time(text):
    text = re.sub(r"\D", "", str(text or ""))
    try:
        return datetime.strptime(text.ljust(12, "0"), "%Y%m%d%H%M").replace(tzinfo=UTC) if len(text) in (10, 12) else None
    except ValueError:
        return None


def collect(store, start, end, mission=""):
    missions, fixes = store.select(start, end)
    if mission:
        missions = {k: v for k, v in missions.items() if mission.upper() in k}
    tracks = build_tracks(missions, fixes)
    surface_winds(missions, tracks)
    return missions, {s: tr for s, tr in tracks.items() if tr}


def describe(product, missions, tracks):
    label = {"recon": "Recon", "surface": "Recon surface wind", "flight": "Recon flight-level wind", "vortex": "Recon vortex"}[product]
    who = ", ".join("%s %s %s" % (a, v[-1]["name"], v[-1]["t"].strftime("%H%MZ")) for (a, _), v in missions.items())
    if product == "vortex" and tracks:
        who = ", ".join("%s %s" % (tr[-1]["name"] or s, tr[-1]["t"].strftime("%H%MZ")) for s, tr in tracks.items())
    return label, who


def respond(product, earth, q, store, icons, root, basins, wait=8):
    """Text for one web placefile."""
    now = datetime.now(UTC)
    hours = limited(q, "hours", HOURS, 1, 24)
    replay = end_time(q.get("end"))
    end = replay or now
    start = end - timedelta(hours=hours)
    done = store.ensure(basins, start, end, wait)
    missions, tracks = collect(store, start, end, q.get("mission", ""))
    items = build_items(product, missions, tracks, end, limited(q, "trail", TRAIL_MIN, 2, 1440),
                        limited(q, "track", TRACK_HOURS, 0, 24), q.get("units", UNITS), FADE and q.get("fade") != "0")
    label, who = describe(product, missions, tracks)
    title = "%s - %s" % (label, who or ("no flights in the last %g h" % hours if done and not store.error else "waiting for data"))
    if not done:
        title += " (loading)"
    elif store.error:
        title += " (%s)" % store.error
    refresh = 10 if not done else 3600 if replay and now - end > timedelta(days=1) else 60
    version = limited(q, "version", 1.5, 0, 99)
    still = end if version < 1.5 or q.get("static") == "1" else None      # no TimeRange support before 1.5
    if earth:
        return write_earth(items, title, refresh, icons, root, still)
    return write_gr(items, title, refresh, icons, root, still, ring=version >= 1.6)


def save_archive(store, icons, basins, end, hours=HOURS, shift=0, folder=FOLDER, units=UNITS):
    """Build placefiles on disk for an archived storm. Returns (title, [(file name, full path, note)])."""
    start = end - timedelta(hours=hours)
    if not store.ensure(basins, start, end, 240):
        raise ValueError("NHC is slow to answer. Press Build again to continue.")
    missions, tracks = collect(store, start, end)
    if not missions and not tracks:
        raise ValueError((store.error or "No recon flights in that window").capitalize())
    names = sorted({o["name"] for v in missions.values() for o in v[-1:] if o["name"]} | {t[-1]["name"] for t in tracks.values() if t[-1]["name"]})
    base = "%s_%s" % (re.sub(r"[^A-Za-z0-9]+", "-", "-".join(names[:3])).strip("-") or "Recon", end.strftime("%Y%m%d_%H%MZ"))
    os.makedirs(folder, exist_ok=True)

    def save(name, data):
        path = os.path.join(folder, name)
        with open(path + ".part", "wb") as fh:
            fh.write(data)
        os.replace(path + ".part", path)
        return path
    for sheet in SHEETS:
        save("recon_%s.png" % sheet, icons[sheet][1])
    files = []
    for product, note in list(PRODUCTS.items()) + [("all", "Whole flight at once, no times. Use it if the others stay blank.")]:
        kind, every = "recon" if product == "all" else product, product == "all"
        items = build_items(kind, missions, tracks, end, 1440 if every else TRAIL_MIN, 24 if every else TRACK_HOURS, units, FADE and not every)
        title = "%s ARCHIVE%s - %s %s" % (describe(kind, missions, tracks)[0], " ALL" if every else "", " ".join(names), end.strftime("%m/%d/%y"))
        name = "%s_%s.txt" % (base, product.upper() if every else product)
        path = save(name, write_gr(items, title, 0, icons, None, end if every else None, ring=True, shift=shift).encode("utf-8"))
        files.append((name, path, note))
    count = sum(len(v) for v in missions.values())
    fixes = sum(f["kind"] == "vdm" for tr in tracks.values() for f in tr)
    return "%s: %d aircraft, %d reports, %d vortex fixes%s" % (" ".join(names) or "Recon", len(missions), count, fixes,
                                                             " (%s)" % store.error if store.error else ""), files


def publish(store, icons, basins, folder, root):
    """Write the live placefiles as plain files for a web host. Returns (anything changed, a flight is up)."""
    now = datetime.now(UTC)
    end = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)      # whole hours, so quiet files stay identical
    start = end - timedelta(hours=HOURS + 1)
    if not store.ensure(basins, start, end, 240) or "unavailable" in store.error and not store.files:
        raise RuntimeError(store.error or "NHC is slow to answer")
    missions, tracks = collect(store, start, end)
    files = {"icons/%s.png" % n: icons[n][1] for n in SHEETS}
    for product in PRODUCTS:
        items = build_items(product, missions, tracks, end, TRAIL_MIN, TRACK_HOURS, UNITS, FADE)
        label, who = describe(product, missions, tracks)
        title = "%s - %s" % (label, who or "no recent flights")
        files[product + ".txt"] = write_gr(items, title, 60, icons, root).encode("utf-8")
        files["earth/%s.txt" % product] = write_earth(items, title, 60, icons, root).encode("utf-8")
    changed = False
    for name, data in files.items():
        path = os.path.join(folder, *name.split("/"))
        try:
            with open(path, "rb") as fh:
                if fh.read() == data:
                    continue
        except OSError:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        changed = True
    return changed, any(now - v[-1]["t"] < timedelta(minutes=90) for v in missions.values())


def publish_loop(store, icons, basins, folder, root, then, minutes):
    """Publish once, then every 75 s for as long as a flight is up (used by the GitHub workflow)."""
    stop, sent = time.time() + minutes * 60, True
    while True:
        up = True                                   # after an error, try again rather than give up
        try:
            changed, up = publish(store, icons, basins, folder, root)
            if changed or not sent:
                sent = not then or subprocess.run(then, shell=True).returncode == 0
            print("%s %s, %s" % (time.strftime("%H:%M:%S"), "published" if changed else "no change",
                                 "flight up" if up else "no flight"), flush=True)
        except (RuntimeError, OSError) as e:
            print("Publish failed: %s" % e, flush=True)
            if minutes == 0:
                raise SystemExit(1)
        if (not up and sent) or time.time() + 75 > stop:
            return
        time.sleep(75)


def make_handler(args, store, icons):
    basins = [b for b in args.basins.split(",") if b in BASINS] or ["al"]
    hosts = {"127.0.0.1:%d" % args.port, "localhost:%d" % args.port}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, data, ctype="application/json", code=200):
            data = data if isinstance(data, bytes) else data.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            # GR adds ?lat=..&lon=..&version=.. even when the address already has a query
            url = urlsplit(self.path.replace("?", "&").replace("&", "?", 1))
            q, path = dict(parse_qsl(url.query)), url.path.strip("/")
            root = "http://127.0.0.1:%d" % args.port
            if not path:
                return self.reply(index_page(root), "text/html; charset=utf-8")
            m = re.fullmatch(r"icons/(\w+)\.png", path)
            if m and m[1] in icons:
                return self.reply(icons[m[1]][1], "image/png")
            m = re.fullmatch(r"(earth/)?(\w+)\.txt", path)
            if not m or m[2] not in PRODUCTS:
                return self.send_error(404)
            try:
                text = respond(m[2], bool(m[1]), q, store, icons, root, basins)
            except Exception as e:
                print("Error building %s: %r" % (path, e))
                writer = write_earth if m[1] else write_gr
                text = writer([], "Recon - ERROR, see the server window", 60, icons, root)
            self.reply(text, "text/plain; charset=utf-8")

        def do_POST(self):
            # only this tool's own page may press the buttons
            if (self.headers.get("Host") or "").lower() not in hosts or self.headers.get("X-Recon") != "1":
                return self.reply('{"error": "refused"}', code=403)
            try:
                b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path == "/open":
                    os.makedirs(FOLDER, exist_ok=True)
                    if not hasattr(os, "startfile"):
                        raise ValueError("Files are in " + FOLDER)
                    os.startfile(FOLDER)
                    return self.reply("{}")
                if self.path != "/build":
                    return self.send_error(404)
                end = end_time(b.get("end"))
                if not end:
                    raise ValueError("Enter the end time as YYYYMMDDHHMM, in UTC")
                title, files = save_archive(store, icons, basins, end, limited(b, "hours", HOURS, 1, 24), limited(b, "shift", 0, -12, 12))
                self.reply(json.dumps(dict(title=title, files=files)))
            except (ValueError, OSError) as e:
                self.reply(json.dumps(dict(error=str(e))))
            except Exception as e:
                print("Error building the archive files: %r" % e)
                self.reply('{"error": "Something went wrong. See the recon window."}')

        def log_message(self, fmt, *a):
            print(time.strftime("%H:%M:%S"), fmt % a)

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--basins", default="al,ep", help="al, ep or al,ep (default)")
    ap.add_argument("--size", type=float, default=1.0, help="icon size multiplier, e.g. 1.5 for a 4K screen")
    ap.add_argument("--archive", metavar="YYYYMMDDHHMM", help="build archive files ending at this UTC time, then exit")
    ap.add_argument("--hours", type=float, default=HOURS, help="hours to include with --archive")
    ap.add_argument("--shift", type=float, default=0, help="hours to add to every time with --archive")
    ap.add_argument("--publish", metavar="FOLDER", help="write the live placefiles as files for a web host, then exit")
    ap.add_argument("--root", help="web address FOLDER is served from, with --publish")
    ap.add_argument("--then", help="command to run after each change, with --publish")
    ap.add_argument("--minutes", type=float, default=0, help="keep publishing this long while a flight is up")
    ap.add_argument("--base", default=ARCHIVE, help=argparse.SUPPRESS)
    args = ap.parse_args()
    icons, store = make_icons(args.size), Store(args.base)
    if args.publish:
        if not args.root:
            ap.error("--publish needs --root")
        return publish_loop(store, icons, [b for b in args.basins.split(",") if b in BASINS], args.publish, args.root.rstrip("/"), args.then, args.minutes)
    if args.archive:
        end = end_time(args.archive)
        if not end:
            ap.error("--archive needs YYYYMMDDHHMM")
        try:
            title, files = save_archive(store, icons, [b for b in args.basins.split(",") if b in BASINS], end, args.hours, args.shift)
        except ValueError as e:
            raise SystemExit(str(e))
        print(title)
        return print("\n".join(f[1] for f in files))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args, store, icons))
    except OSError:
        raise SystemExit("Port %d is in use. The recon tool may already be running." % args.port)
    print("Ready. Open http://127.0.0.1:%d/ and keep this window open. Ctrl+C to stop." % args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
