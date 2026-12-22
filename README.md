# cyd-weather-data

Data files (every 30 minutes) for the CYD Weather boards (ESP32 "Cheap Yellow Display"), cut down to Thailand and the
countries around it, so each small board downloads a few KB over plain http instead of large files over HTTPS.

- `collect.py` (standard library only) gathers the files; `.github/workflows/collect.yml` runs it every 30 minutes and
  publishes them on GitHub Pages: https://sfttech2000.github.io/cyd-weather-data/meta.json
- `worker/` is a Cloudflare Worker that serves them over http: `http://sft-data.sft-unlock.workers.dev/d/<file>`
  (older than 6 hours = 503, and the board asks the original source itself).

| file | source | licence / credit |
|---|---|---|
| `quakes.json` | USGS earthquakes, M4.5+, 7 days | public domain |
| `fires.csv` | NASA FIRMS MODIS, 24 h | credit "NASA FIRMS" |
| `storms.json`, `track_<id>.json` | GDACS tropical cyclones now (tracks: the lines only) | credit "GDACS" |
| `water.csv`, `dams.json` | ThaiWater (HII) river stations and big dams | thaiwater.net |
| `heat.bin` | Open-Meteo: the daily highest heat index (NWS formula, from hourly temperature + humidity) and max air temperature, 3 days back + 7 ahead, 20x15 grid | Open-Meteo (CC BY 4.0) |
| `tmd_r1..7.xml`, `tmd_rain.txt`, `tmd_warn.txt` | Thai Meteorological Department (region forecasts, rain so far today per station, the bulletins on the home page: number, regions, warning bits, summary) | TMD |
| `tmd_st_<wmo>.json` | Thai Meteorological Department station reports (temperature, humidity, wind, rain, sunrise/sunset) with the region's forecast and the CAP warnings for the station's province; stations in `tmd_st_index.json` | TMD |

`tmd_stations.csv`: TMD station numbers and places (NOAA isd-history).

by tee & claude
