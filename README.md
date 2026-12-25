# GRLevelX tools

Created by Ricky Matthews.

## MRMS FLASH placefiles ([mrms-flash](mrms-flash))

Plots NOAA MRMS FLASH flash-flood data in GR2Analyst / GRLevel2.

1. Install [Python](https://www.python.org/downloads/).
2. Download both files in `mrms-flash` into one folder (or use **Code > Download ZIP**).
3. Double-click `Start_FLASH.bat` and leave its window open.
4. In the Placefile Manager, add a URL such as `http://127.0.0.1:8765/ffg01.txt`.
   The full list of products is at `http://127.0.0.1:8765/`.

- Covers 250 km around the radar you are viewing; data older than 30 minutes is hidden.
- The FLASH Readout window (button or F8) shows the value under the mouse.
- Shows the latest data only; it does not step back with a radar loop.
- Unofficial tool. Do not rely on it alone for warnings or safety decisions.
