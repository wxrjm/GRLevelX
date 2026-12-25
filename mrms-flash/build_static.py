#!/usr/bin/env python3
"""Write every FLASH placefile into a folder, for web hosting (GitHub Pages)."""
import os, sys
from datetime import timedelta

import mrms_flash_gr as m

SITE = m.HOME            # map center (KAKQ)
RADIUS_KM = 300


def add_time_range(text, valid):
    """Only show the shading on radar scans near the data's valid time, so an old
    file disappears from a live radar if the updates stop."""
    fmt = "%Y-%m-%dT%H:%M:%S"
    span = "TimeRange: %s %s" % ((valid - timedelta(minutes=15)).strftime(fmt),
                                 (valid + timedelta(minutes=45)).strftime(fmt))
    lines = text.splitlines()
    at = lines.index('Font: 1, 12, 1, "Arial"') + 1
    return "\n".join(lines[:at] + [span] + lines[at:]) + "\n"


def main(out, base_url):
    os.makedirs(out, exist_ok=True)
    cache, rows, good = m.Cache(), [], 0
    for name, (directory, _, title) in m.PRODUCTS.items():
        try:
            grid = cache.get(directory)
            text = add_time_range(m.build(grid, name, SITE[0], SITE[1], RADIUS_KM, 150, 8),
                                  grid["time"])
            good += 1
        except Exception as exc:
            print("%s failed: %s" % (name, exc))
            text = "\n".join(m.header("FLASH %s - DATA ERROR" % title)) + "\n"
        cache.items.clear()                     # one CONUS grid in memory at a time
        with open(os.path.join(out, name + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(text)
        print(text.splitlines()[1])
        url = "%s/%s.txt" % (base_url.rstrip("/"), name)
        rows.append('<li>%s<br><a href="%s">%s</a></li>' % (title, url, url))
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write('<!DOCTYPE html><meta charset="utf-8">'
                 '<meta name="viewport" content="width=device-width,initial-scale=1">'
                 '<title>MRMS FLASH placefiles</title><h2>MRMS FLASH placefiles</h2>'
                 '<p>Add a link in the GR Placefile Manager.</p><ul>%s</ul>' % "".join(rows))
    if not good:
        sys.exit("No product could be built; keeping the previous site.")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
