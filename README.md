# GRLevelX tools

Created by Ricky Matthews.

## MRMS FLASH placefiles ([mrms-flash](mrms-flash))

Plots NOAA MRMS FLASH flash-flood data in GR2Analyst / GRLevel2.

### Web links (nothing to install)

Pick a product at https://wxrjm.github.io/GRLevelX/ and add its link in the Placefile Manager,
for example `https://wxrjm.github.io/GRLevelX/ffg01.txt`.

- Fixed area: 300 km around KAKQ. No hover readout.
- Rebuilt about every 5 minutes; GitHub can run late.
- Shading only shows on radar scans from 15 minutes before to 45 minutes after the data time.
- GitHub pauses the schedule after 60 days with no repository activity.

### Run on your PC (follows your radar, has the hover readout)

1. Install [Python](https://www.python.org/downloads/).
2. Download both files in `mrms-flash` into one folder (or use **Code > Download ZIP**).
3. Double-click `Start_FLASH.bat` and leave its window open.
4. In the Placefile Manager, add a URL such as `http://127.0.0.1:8765/ffg01.txt`.
   The full list of products is at `http://127.0.0.1:8765/`.

- Covers 250 km around the radar you are viewing; data older than 30 minutes is hidden.
- The FLASH Readout window (button or F8) shows the value under the mouse.
- Shows the latest data only; it does not step back with a radar loop.
- Unofficial tool. Do not rely on it alone for warnings or safety decisions.

## MRMS rotation tracks ([mrms-rotation-tracks](mrms-rotation-tracks))

Draws NOAA MRMS rotation tracks in GR2Analyst, live or for past events back to October 14, 2020.

1. Install [Python](https://www.python.org/downloads/).
2. Download both files in `mrms-rotation-tracks` into one folder (or use **Code > Download ZIP**).
3. Double-click `Start_Rotation_Tracks.bat` and leave its window open.
4. In the Placefile Manager, add `http://127.0.0.1:8768/low60.txt`.
   For 3-6 km tracks, other lengths (30 minutes to 24 hours) and past events, open `http://127.0.0.1:8768/`.

- Past events: press **Build**, load the radar files in GR2Analyst, then add a placefile from the `Placefiles` folder.
  One follows the scan time. The `_ALL` one shows the whole event at once.
- Map numbers are peak azimuthal shear in 0.001/s, so 24 means 0.024 /s.
- The 30 and 60 minute tracks update every 2 minutes, the longer ones every 30.
- Unofficial tool. Tracks can include noise and bad velocity data, so check them against the radar.
