# Hurricane Hunter recon

![Helene, September 27, 2024](preview.gif)

*Helene, 0136Z to 0224Z on September 27, 2024. Drawn by a test renderer from the placefile, not a GR2Analyst screenshot.*

## Live, nothing to install

Add one of these in GR2Analyst's Placefile Manager, then start polling. Web placefiles only draw while GR2Analyst is polling.

| Placefile | Shows |
|---|---|
| https://raw.githubusercontent.com/wxrjm/GRLevelX/live/recon.txt | Everything |
| https://raw.githubusercontent.com/wxrjm/GRLevelX/live/surface.txt | Surface wind estimates |
| https://raw.githubusercontent.com/wxrjm/GRLevelX/live/flight.txt | Flight-level winds |
| https://raw.githubusercontent.com/wxrjm/GRLevelX/live/vortex.txt | Vortex only |

For GREarth 3, put `earth/` before the file name.

GitHub checks for flights about every 10 minutes. Once one is up it checks NHC every 75 seconds, and GitHub can hold an old copy for up to 5 minutes. For the fastest updates, run the tool on your own computer.

## On your own computer

Needs Python 3.8 or newer and nothing else. Download `recon_gr.py` and `Start_Recon.bat` into one folder, run the .bat, and open http://127.0.0.1:8766/.

- **Live:** the page lists the local placefile addresses.
- **Archive:** pick a storm or enter an end time, press **Build**, then add the saved file in the Placefile Manager with that storm's radar files loaded. If the marks are an hour off, change **Time shift** and build again.

## Reading it

- **Barbs:** flight-level wind in knots, colored by Saffir-Simpson category. They fade over 30 minutes.
- **Dots and numbers:** surface wind, in mph. Filled dots are SFMR measurements. Hollow dots are flight-level wind reduced to the surface, used when the SFMR has been out for 10 minutes. Gray means no surface wind.
- **Storm symbol:** the center from vortex messages, moving between fixes, with the eye drawn to size. A crosshair is an unofficial center found in the flight data before the vortex message arrives.

The reduced winds use the flight-level factors in Franklin et al. (2003), which assume open water, so they run high over land.

Data: [NHC reconnaissance archive](https://www.nhc.noaa.gov/archive/recon/). Not an official product. Use NHC advisories for decisions.
