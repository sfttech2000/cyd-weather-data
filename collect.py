#!/usr/bin/env python3
"""cyd-weather-data: the slow-changing data for the CYD Weather boards, gathered once an hour.

Each board used to fetch these itself over HTTPS (big files, a lot of memory on a small ESP32). Here they are
fetched once, cut down to Thailand and the countries around it (3-24 N, 86-114 E, the board's wide map) and
published on GitHub Pages; a Cloudflare Worker (worker/) hands them to the boards over plain http.

The files keep the shapes the board already reads (GeoJSON-like lists, the FIRMS CSV, the TMD RSS). A source that
fails leaves its file out: the board then falls back to the source itself.

Sources (please keep the credits on the boards' screens):
  USGS earthquakes (public domain), NASA FIRMS MODIS (credit "NASA FIRMS"), GDACS tropical cyclones (credit
  "GDACS"), Thai Meteorological Department RSS (tmd.go.th).
Standard library only. usage: python collect.py OUTDIR [LIVE_URL]
"""
import csv
import datetime as dt
import io
import json
import math
import os
import re
import sys
import time
import urllib.request

OUT = sys.argv[1] if len(sys.argv) > 1 else "out"
LIVE = sys.argv[2] if len(sys.argv) > 2 else "https://sfttech2000.github.io/cyd-weather-data/"
UA = {"User-Agent": "cyd-weather-data/1.0 (+https://github.com/sfttech2000/cyd-weather-data)"}
LAT0, LAT1, LON0, LON1 = 2.0, 25.0, 85.0, 115.0  # (the board's wide map is 3.2-23.6 N, 85.8-113.9 E)
now = dt.datetime.now(dt.timezone.utc)
report = {}


def get(url, timeout=60, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return e.code, b""
            err = e
        except Exception as e:  # (timeouts, resets)
            err = e
        time.sleep(3 + 5 * i)
    raise err


def put(name, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    with open(os.path.join(OUT, name), "wb") as f:
        f.write(data)
    report[name] = len(data)


def compact(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def quakes():
    start = (now - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    code, body = get("https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&minlatitude=-2&maxlatitude=28"
                     "&minlongitude=90&maxlongitude=112&minmagnitude=4.5&orderby=time&limit=40&starttime=" + start)
    if code != 200:
        raise RuntimeError(f"USGS http {code}")
    out = []
    for f in json.loads(body)["features"]:
        p = f["properties"]
        out.append({"properties": {"mag": p.get("mag"), "place": p.get("place"), "time": p.get("time")},
                    "geometry": {"coordinates": f["geometry"]["coordinates"]}})
    put("quakes.json", compact({"features": out}))


def fires():
    code, body = get("https://firms.modaps.eosdis.nasa.gov/data/active_fire/modis-c6.1/csv/"
                     "MODIS_C6_1_SouthEast_Asia_24h.csv", timeout=120)
    if code != 200:
        raise RuntimeError(f"FIRMS http {code}")
    lines = body.decode("utf-8", "replace").splitlines()
    keep = [lines[0]]
    for row in lines[1:]:
        f = row.split(",")
        try:
            la, lo = float(f[0]), float(f[1])
        except (ValueError, IndexError):
            continue
        if LAT0 <= la <= LAT1 and LON0 <= lo <= LON1:
            keep.append(row)
    put("fires.csv", "\n".join(keep) + "\n")


def storms():
    d0 = (now - dt.timedelta(days=14)).strftime("%Y-%m-%d")
    d1 = (now + dt.timedelta(days=1)).strftime("%Y-%m-%d")
    code, body = get("https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH?eventlist=TC"
                     f"&alertlevel=green;orange;red&fromdate={d0}&todate={d1}", timeout=120)
    if code == 204 or (code == 200 and not body.strip()):
        put("storms.json", '{"features":[]}')
        return
    if code != 200:
        raise RuntimeError(f"GDACS http {code}")
    out = []
    for f in json.loads(body).get("features", []):
        p = f["properties"]
        cur = p.get("iscurrent")
        if not (cur is True or str(cur).lower() == "true"):
            continue
        out.append({"properties": {"eventname": p.get("eventname"), "eventid": p.get("eventid"),
                                   "episodeid": p.get("episodeid"), "alertlevel": p.get("alertlevel"),
                                   "iscurrent": "true",
                                   "severitydata": {"severity": (p.get("severitydata") or {}).get("severity")}},
                    "geometry": {"coordinates": f["geometry"]["coordinates"]}})
    put("storms.json", compact({"features": out}))
    for s in out:  # each storm's track: only the lines of the GDACS shapes (150-200 KB there, a few KB here)
        p = s["properties"]
        try:
            code, body = get("https://www.gdacs.org/gdacsapi/api/polygons/getgeometry?eventtype=TC"
                             f"&eventid={p['eventid']}&episodeid={p['episodeid']}", timeout=90)
            if code != 200:
                continue
            lines = [{"geometry": {"type": "LineString", "coordinates": g["geometry"]["coordinates"]}}
                     for g in json.loads(body).get("features", [])
                     if (g.get("geometry") or {}).get("type") == "LineString"]
            if lines:
                put(f"track_{p['eventid']}.json", compact({"features": lines}))
        except Exception as e:
            print("track", p["eventid"], e)


def tmd_regions():
    got = 0
    for r in range(1, 8):
        code, body = get(f"https://www.tmd.go.th/api/xml/region-daily-forecast?regionid={r}")
        if code == 200 and len(body) > 100:
            REGION_XML[r] = body
            put(f"tmd_r{r}.xml", body)
            got += 1
    if not got:
        raise RuntimeError("TMD: no region")


def warn_bits(t):
    """The same warning words as the board (tmd.cpp warnOf): 1 rain, 2 flood, 4 waves, 8 storm, 32 very hot."""
    w = 0
    lo = t.lower()
    if "ฝนตกหนัก" in t or "heavy rain" in lo: w |= 1
    if any(k in t for k in ("น้ำท่วม", "น้ำป่า", "ดินถล่ม", "น้ำไหลหลาก")) or "flood" in lo: w |= 2
    if any(k in t for k in ("งดออกจากฝั่ง", "คลื่นสูง 2", "คลื่นสูง 3", "คลื่นสูง 4", "คลื่นสูงมากกว่า")) or "high waves" in lo: w |= 4
    if any(k in t for k in ("พายุโซนร้อน", "พายุดีเปรสชัน", "ไต้ฝุ่น", "ไซโคลน")) or "tropical storm" in lo: w |= 8
    if "ร้อนจัด" in t or "very hot" in lo or "extremely hot" in lo: w |= 32  # (TW_HEAT: TMD's word for about 40C+)
    return w


def regions_of(t):
    """TMD regions 1 North, 2 Northeast, 3 Central, 4 East, 5 South (Gulf), 6 South (Andaman), 7 Bangkok + around."""
    r = set()
    upper = "ประเทศไทยตอนบน" in t
    if "ภาคเหนือ" in t or upper: r.add(1)
    if "ภาคตะวันออกเฉียงเหนือ" in t or upper: r.add(2)
    if "ภาคกลาง" in t or upper: r |= {3, 7}
    if re.search("ภาคตะวันออก(?!เฉียงเหนือ)", t) or upper: r.add(4)
    if "กรุงเทพ" in t: r.add(7)
    if re.search("ภาคใต้(?!ฝั่งตะวันตก)", t) or "อ่าวไทย" in t: r.add(5)
    if re.search("ภาคใต้(?!ฝั่งตะวันออก)", t) or "อันดามัน" in t: r.add(6)
    return r


def tmd_warn():
    """The bulletins now on the TMD home page (heavy rain, storms, ...; not in any RSS): a line each,
    "number|regions|warning bits|title. summary" (the summary cut to fit the board's 768 bytes)."""
    import html
    code, body = get("https://www.tmd.go.th/")
    if code != 200:
        raise RuntimeError(f"TMD home http {code}")
    t = body.decode("utf-8", "replace")
    i = t.find('id="warning-carousel"')
    out = [f"# {now:%Y-%m-%dT%H:%MZ}"]
    if i >= 0:
        seg = t[i:t.find("carousel-control", i)]
        for it in seg.split('class="carousel-item')[1:]:
            title = re.search(r'warning-title[^>]*>(.*?)</h4>', it, re.S)
            if not title:
                continue
            clean = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()
            title = clean(title.group(1))
            text = clean(it[it.find("</h4>"):])
            text = re.sub(r"^.*?ลงวันที่ \S+ \S+ \d{4}\s*", "", text)  # (the "issue N of <date>" line)
            text = text.replace("อ่านต่อ", "").strip()
            num = re.search(r"\((\d+/\d{4})\)", title)
            if not num:  # (only the numbered bulletins: the home page also shows small quake news)
                continue
            regs = regions_of(title) or regions_of(text)
            full = ""
            link = re.search(r"location\.href='([^']+)'", it)
            if link:  # the whole bulletin (waves, boats ashore, ... are often only there)
                try:
                    from urllib.parse import quote
                    c2, b2 = get("https://www.tmd.go.th/" + quote(html.unescape(link.group(1))), tries=2)
                    if c2 == 200:
                        full = clean(re.sub(r"<script.*?</script>|<style.*?</style>", " ", b2.decode("utf-8", "replace"), flags=re.S))
                        k = full.find("ประกาศกรมอุตุนิยมวิทยา")
                        full = full[k:full.find("ลงชื่อ", k)] if k >= 0 else ""
                except Exception as e:
                    print("bulletin page", e)
            bits = warn_bits(title + " " + text + " " + full)
            summary = title + ". " + text
            while len(summary.encode()) > 600:  # (what fits the board's box)
                summary = summary[:summary.rfind(" ")] if " " in summary[200:] else summary[:-20]
            out.append(f"{num.group(1)}|{','.join(map(str, sorted(regs)))}|{bits}|{summary.replace('|', ' ')}")
    put("tmd_warn.txt", "\n".join(out) + "\n")


RAIN = "ฝนสะสม"


def tmd_rain():
    """Rain so far today at every TMD station: one line "48550 12.3". The stations report every 3 hours, so they are
    asked only on the hours after a report (Thai 02, 05, .., 23 + ~1 h) and otherwise the live file is kept."""
    old = {}
    try:
        code, body = get(LIVE + "tmd_rain.txt", tries=1)
        if code == 200:
            for ln in body.decode().splitlines()[1:]:
                k, v = ln.split()
                old[k] = v
    except Exception:
        pass
    thai_h = (now.hour + 7) % 24
    if old and (thai_h % 3 != 0 or now.minute >= 30) and "--all" not in sys.argv:
        put("tmd_rain.txt", "\n".join([f"# {now:%Y-%m-%dT%H:%MZ} (kept)"] + [f"{k} {v}" for k, v in old.items()]) + "\n")
        return
    here = os.path.dirname(os.path.abspath(__file__))
    rows = [ln.split(",")[0] for ln in open(os.path.join(here, "tmd_stations.csv"), encoding="utf-8") if ln[:1].isdigit()]
    vals, bad = {}, 0
    for st in rows:
        if st in STATION_XML:  # (tmd_st read it a moment ago)
            code, body = 200, STATION_XML[st]
        else:
            try:
                code, body = get(f"https://www.tmd.go.th/api/xml/weather-report?stationnumber={st}", timeout=30, tries=2)
            except Exception:
                code, body = 0, b""
        t = body.decode("utf-8", "replace")
        i = t.find(RAIN)
        m = re.search(r"\d+(\.\d+)?", t[i:i + 200]) if i >= 0 else None
        if code == 200 and m:
            vals[st] = m.group(0)
        elif st in old:
            vals[st] = old[st]
        else:
            bad += 1
        if st not in STATION_XML:
            time.sleep(0.3)  # (polite)
    if not vals:
        raise RuntimeError("TMD: no station")
    put("tmd_rain.txt", "\n".join([f"# {now:%Y-%m-%dT%H:%MZ}"] + [f"{k} {v}" for k, v in vals.items()]) + "\n")
    print(f"tmd stations: {len(vals)} ok, {bad} missing")


# ---- TMD station reports for the boards' weather page: one small JSON per station (tmd_st_<wmo>.json), the shape
# the board read from line47588/get-market data/tmd/st/ (that Action stopped on 2026-10-24: it needed the station
# list of data.tmd.go.th first; here the list is tmd_st_index.json, kept in the repo).
STATION_XML = {}  # wmo -> the weather-report body of this run (tmd_rain reads the same pages)
REGION_XML = {}   # region id -> the region-daily-forecast body of this run
REGION_NAMES = {1: "ภาคเหนือ", 2: "ภาคตะวันออกเฉียงเหนือ", 3: "ภาคกลาง", 4: "ภาคตะวันออก", 5: "ภาคใต้ฝั่งตะวันออก",
                6: "ภาคใต้ฝั่งตะวันตก", 7: "กทม.และปริมณฑล"}
PROVINCE_REGION = {}
for _reg, _names in {
    1: "เชียงราย เชียงใหม่ น่าน พะเยา แพร่ แม่ฮ่องสอน ลำปาง ลำพูน อุตรดิตถ์ ตาก สุโขทัย พิษณุโลก พิจิตร กำแพงเพชร เพชรบูรณ์",
    2: "เลย หนองคาย บึงกาฬ หนองบัวลำภู อุดรธานี สกลนคร นครพนม มุกดาหาร ขอนแก่น กาฬสินธุ์ มหาสารคาม ร้อยเอ็ด ชัยภูมิ ยโสธร "
       "อำนาจเจริญ นครราชสีมา บุรีรัมย์ สุรินทร์ ศรีสะเกษ อุบลราชธานี",
    3: "นครสวรรค์ อุทัยธานี ชัยนาท สิงห์บุรี อ่างทอง ลพบุรี สระบุรี พระนครศรีอยุธยา สุพรรณบุรี กาญจนบุรี ราชบุรี สมุทรสงคราม",
    4: "นครนายก ปราจีนบุรี ฉะเชิงเทรา สระแก้ว ชลบุรี ระยอง จันทบุรี ตราด",
    5: "เพชรบุรี ประจวบคีรีขันธ์ ชุมพร สุราษฎร์ธานี นครศรีธรรมราช พัทลุง สงขลา ปัตตานี ยะลา นราธิวาส",
    6: "ระนอง พังงา ภูเก็ต กระบี่ ตรัง สตูล",
    7: "กรุงเทพมหานคร นนทบุรี ปทุมธานี สมุทรปราการ สมุทรสาคร นครปฐม",
}.items():
    for _n in _names.split():
        PROVINCE_REGION[_n] = _reg
WIND_DIR = [("เหนือค่อนไปทางตะวันออก", 22.5), ("ตะวันออกเฉียงเหนือ", 45), ("ตะวันออกค่อนไปทางเหนือ", 67.5),
            ("ตะวันออกค่อนไปทางใต้", 112.5), ("ตะวันออกเฉียงใต้", 135), ("ใต้ค่อนไปทางตะวันออก", 157.5),
            ("ใต้ค่อนไปทางตะวันตก", 202.5), ("ตะวันตกเฉียงใต้", 225), ("ตะวันตกค่อนไปทางใต้", 247.5),
            ("ตะวันตกค่อนไปทางเหนือ", 292.5), ("ตะวันตกเฉียงเหนือ", 315), ("เหนือค่อนไปทางตะวันตก", 337.5),
            ("ตะวันออก", 90), ("ตะวันตก", 270), ("เหนือ", 0), ("ใต้", 180)]  # (single words last)
EVENT_TH = {"Heavy Rain": "ฝนตกหนัก", "Very Heavy Rain": "ฝนตกหนักมาก", "Storm": "พายุ", "Strong Wind": "ลมแรง",
            "High Waves": "คลื่นลมแรง"}


def _cdata(x):
    m = re.search(r"<!\[CDATA\[([\s\S]*?)\]\]>", x)
    return m.group(1) if m else ""


def _tag(x, t):
    m = re.search(rf"<{t}>([\s\S]*?)</{t}>", x)
    return m.group(1).strip() if m else ""


def _num(v):
    m = re.search(r"-?\d+(\.\d+)?", str(v or ""))
    if not m:
        return None
    f = float(m.group(0))
    return int(f) if f == int(f) and "." not in m.group(0) else f


def _clean(v):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", v).replace("&nbsp;", " ")).strip()


def _station_report(body):
    """A weather-report page -> the board's fields, or None (a station without a live report)."""
    x = body.decode("utf-8", "replace")
    item = _tag(x, "item")
    if not item:
        return None
    f = {}
    for line in re.split(r"<br\s*/?>", _cdata(item), flags=re.I):
        t = _clean(line)
        i = t.find(":")
        if i > 0:
            f[t[:i].strip()] = t[i + 1:].strip()

    def val(k):
        for key in f:
            if k in key:
                return f[key]
        return ""
    if _num(val("อุณหภูมิ")) is None:
        return None
    title = _tag(item, "title")  # "รายงานสภาวะอากาศ - เกาะสมุย : ... วันที่ : 06/10/2026 เวลา 07:00 นาฬิกา"
    name = re.search(r"-\s*([^:]+?)\s*:", title)
    when = re.search(r"(\d{2}/\d{2}/\d{4})\s*เวลา\s*(\d{2}:\d{2})", title)
    wind = re.sub(r"\s+", " ", val("ทิศทางลม"))
    if not wind or "สงบ" in wind:
        wdir, wspd = None, 0
    else:
        d = re.search(r"ทิศ(\S+)", wind)
        d = d.group(1) if d else ""
        hit = next((a for n, a in WIND_DIR if d == n), None)
        if hit is None:
            hit = next((a for n, a in WIND_DIR if d.startswith(n)), None)
        sp = re.search(r"ความเร็ว\s*([\d.]+)", wind)
        wdir, wspd = hit, _num(sp.group(1)) if sp else None
    hm = lambda v: (re.search(r"\d{2}:\d{2}", v) or [""])[0] if v else ""
    return {"name": name.group(1) if name else "", "date": when.group(1) if when else "", "time": when.group(2) if when else "",
            "t": _num(val("อุณหภูมิ")), "rh": _num(val("ความชื้น")), "p": _num(val("ความกด")), "wind": wind, "wdir": wdir,
            "wspd": wspd, "vis": _num(val("ทัศนวิสัย")), "wx": val("ลักษณะอากาศ"), "rain": _num(val("ฝนสะสม")),
            "sunrise": hm(val("ขึ้น")), "sunset": hm(val("ตก"))}


def _region_th(en):
    """TMD's English region forecast (a small fixed vocabulary) -> a short Thai line."""
    s = en.lower()
    parts = []
    cover = ("เกือบทั่วไป" if "fairly widespread" in s else "ทั่วไป" if "widespread" in s else "กระจาย" if "scattered" in s
             else "บางแห่ง" if "isolated" in s else "")
    if "thundershower" in s:
        parts.append("ฝนฟ้าคะนอง" + cover)
    elif re.search(r"\brain\b", s) and "heavy rain" not in s:
        parts.append("มีฝน" + cover)
    if "very heavy rain" in s:
        parts.append("ฝนหนักมากบางแห่ง")
    elif "heavy rain" in s:
        parts.append("ฝนหนักบางแห่ง")
    if "gust" in s:
        parts.append("ลมกระโชก")
    if "hail" in s:
        parts.append("ลูกเห็บ")
    if "very hot" in s:
        parts.append("อากาศร้อนจัด")
    elif re.search(r"\bhot\b", s):
        parts.append("อากาศร้อน")
    if "very cold" in s:
        parts.append("อากาศหนาวจัด")
    elif re.search(r"\bcold\b", s):
        parts.append("อากาศหนาว")
    elif re.search(r"\bcool\b", s):
        parts.append("อากาศเย็น")
    if "fog" in s:
        parts.append("มีหมอก")
    if not parts:
        if "partly cloudy" in s:
            parts.append("มีเมฆบางส่วน")
        elif "cloudy" in s:
            parts.append("มีเมฆมาก")
        elif "clear" in s:
            parts.append("ท้องฟ้าโปร่ง")
    return " ".join(parts)


def _region(rid):
    body = REGION_XML.get(rid)
    if body is None:
        code, body = get(f"https://www.tmd.go.th/api/xml/region-daily-forecast?regionid={rid}")
    x = _cdata(_tag(body.decode("utf-8", "replace"), "item"))
    en = _clean(re.sub(r"^.*?วันพรุ่งนี้", "", x.split("คาดหมายอุณหภูมิ")[0], flags=re.S))

    def rng(word):
        m = re.search(rf"{word} temperature\s*(\d+)\s*[–-]?\s*(\d+)?", en, re.I)
        return (int(m.group(1)), int(m.group(2) or m.group(1))) if m else (None, None)
    return {"id": rid, "name": REGION_NAMES[rid], "th": _region_th(en), "tmin": rng("Minimum")[0], "tmax": rng("Maximum")[1]}


def _caps():
    """The CAP warnings still in force, with the provinces they cover."""
    code, body = get("https://www.tmd.go.th/api/xml/CAP", tries=2)
    links = re.findall(r"<item>[\s\S]*?<link>([^<]+)</link>[\s\S]*?</item>", body.decode("utf-8", "replace"))
    out = []
    for link in links[:8]:
        try:
            c, b = get(link.strip(), tries=2)
            cap = b.decode("utf-8", "replace")
            exp = dt.datetime.fromisoformat(_tag(cap, "expires"))
            if exp < now:
                continue
            hhmm = lambda v: (re.search(r"T(\d{2}:\d{2})", v) or [None, ""])[1]
            out.append({"event": EVENT_TH.get(_tag(cap, "event")) or _tag(cap, "headline") or _tag(cap, "event"),
                        "severity": _tag(cap, "severity"), "from": hhmm(_tag(cap, "effective")), "to": hhmm(_tag(cap, "expires")),
                        "areas": _tag(cap, "areaDesc").split()})
        except Exception as e:
            print("CAP", link, e)
    return out


def tmd_st():
    from concurrent.futures import ThreadPoolExecutor
    here = os.path.dirname(os.path.abspath(__file__))
    stations = json.load(open(os.path.join(here, "tmd_st_index.json"), encoding="utf-8"))
    regions = {}
    for rid in REGION_NAMES:
        try:
            regions[rid] = _region(rid)
        except Exception as e:
            print("region", rid, e)
    try:
        caps = _caps()
    except Exception as e:
        print("CAP list", e)
        caps = []

    def fetch(st):
        try:
            code, body = get(f"https://www.tmd.go.th/api/xml/weather-report?stationnumber={st['id']}", timeout=30, tries=2)
            return body if code == 200 else None
        except Exception:
            return None
    with ThreadPoolExecutor(6) as ex:
        bodies = list(ex.map(fetch, stations))
    ok = 0
    for st, body in zip(stations, bodies):
        if body:
            STATION_XML[st["id"]] = body
        rep = _station_report(body) if body else None
        if not rep:
            continue
        prov = st.get("prov", "")
        reg = regions.get(PROVINCE_REGION.get(prov))
        cap = [{k: c[k] for k in ("event", "severity", "from", "to")} for c in caps if prov in c["areas"]]
        put(f"tmd_st_{st['id']}.json", compact({
            "id": st["id"], "name": rep["name"] or st.get("name", ""), "prov": prov, "date": rep["date"], "time": rep["time"],
            "t": rep["t"], "rh": rep["rh"], "p": rep["p"], "wind": rep["wind"], "wdir": rep["wdir"], "wspd": rep["wspd"],
            "vis": rep["vis"], "wx": rep["wx"], "rain": rep["rain"], "sunrise": rep["sunrise"], "sunset": rep["sunset"],
            "region": reg, "cap": cap}) + "\n")
        ok += 1
    print(f"tmd station files: {ok} of {len(stations)}, regions {len(regions)}, CAP {len(caps)}")
    if not ok:
        raise RuntimeError("TMD: no station report")


TW = "http://api-v3.thaiwater.net/api/v1/thaiwater30/"


def water():
    """ThaiWater river stations (1.4 MB there): one line each, the board keeps the ones on its map.
    lat,lon,situation 1-5,% of the bank,m to the bank,level msl,the level before,time,name (the name last: may have commas)"""
    code, body = get(TW + "public/waterlevel_load", timeout=120)
    if code != 200:
        raise RuntimeError(f"ThaiWater stations http {code}")
    num = lambda v: "" if v in (None, "") else f"{float(v):.2f}".rstrip("0").rstrip(".")
    rows, newest = [], ""
    for x in json.loads(body)["waterlevel_data"]["data"]:
        s = x.get("station") or {}
        la, lo = s.get("tele_station_lat") or 0, s.get("tele_station_long") or 0
        if not la or not (LAT0 <= la <= LAT1 and LON0 <= lo <= LON1):
            continue
        name = ((s.get("tele_station_name") or {}).get("en") or s.get("tele_station_oldcode") or "Station").strip()
        t = x.get("waterlevel_datetime") or ""
        newest = max(newest, t)
        rows.append(",".join([f"{la:.5f}", f"{lo:.5f}", str(x.get("situation_level") or 0), num(x.get("storage_percent")),
                              num(x.get("diff_wl_bank")), num(x.get("waterlevel_msl")),
                              num(x.get("waterlevel_msl_previous")), t, name.replace("\n", " ")]))
    if len(rows) < 100:
        raise RuntimeError(f"ThaiWater stations: only {len(rows)}")
    put("water.csv", "\n".join([f"# {newest}"] + rows) + "\n")
    code, body = get(TW + "analyst/dam", timeout=120)  # the big dams (1 MB there), the same shape trimmed
    if code != 200:
        raise RuntimeError(f"ThaiWater dams http {code}")
    out = []
    for x in json.loads(body)["data"]["dam_daily"]:
        d = x.get("dam") or {}
        out.append({"dam_date": x.get("dam_date"), "dam_storage_percent": x.get("dam_storage_percent"),
                    "dam_inflow": x.get("dam_inflow"), "dam_released": x.get("dam_released"),
                    "dam": {"dam_name": {"en": (d.get("dam_name") or {}).get("en")}, "dam_lat": d.get("dam_lat"),
                            "dam_long": d.get("dam_long")}})
    put("dams.json", compact({"dam_daily": out}))


def heat_index_c(t, rh):
    """The heat index (US NWS: Rothfusz + its adjustments), the one TMD and the Thai Department of Disease Control
    warn by: 27-32 watch, 32-41 warning, 41-54 danger, 54+ extreme danger. In and out in C."""
    f = t * 9 / 5 + 32
    hi = 0.5 * (f + 61 + (f - 68) * 1.2 + rh * 0.094)
    if (hi + f) / 2 >= 80:
        hi = (-42.379 + 2.04901523 * f + 10.14333127 * rh - 0.22475541 * f * rh - 0.00683783 * f * f
              - 0.05481717 * rh * rh + 0.00122874 * f * f * rh + 0.00085282 * f * rh * rh - 0.00000199 * f * f * rh * rh)
        if rh < 13 and 80 <= f <= 112:
            hi -= (13 - rh) / 4 * math.sqrt((17 - abs(f - 95)) / 17)
        elif rh > 85 and 80 <= f <= 87:
            hi += (rh - 85) / 10 * (87 - f) / 5
    return (hi - 32) * 5 / 9


def heat():
    """Daily maximum heat index + air temperature, 3 days back + 7 ahead, on a 20x15 grid that matches the board's
    wide map (zoom 4, top-left 3024,1772 world px, a point every 16 px) - the Heat page, played day by day.
    heat.bin: "HT", 1, GW, GH, ND, today index, 0, first day as uint32 YYYYMMDD (little end),
    then ND*GW*GH bytes heat index, ND*GW*GH bytes air: byte = (C + 30) * 2 (255 = no data).
    The heat index from the hourly temperature + humidity, the day's highest (Asia/Bangkok days)."""
    import struct
    OX, OY, Z, GW, GH = 3024, 1772, 4, 20, 15
    N = 256 * (1 << Z)
    pts = []
    for j in range(GH):
        for i in range(GW):
            px, py = OX + (i + 0.5) * 16, OY + (j + 0.5) * 16
            lon = px / N * 360 - 180
            lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * py / N))))
            pts.append((lat, lon))
    hidx, air, days = [], [], None
    for k in range(0, len(pts), 100):
        ch = pts[k:k + 100]
        code, body = get("http://api.open-meteo.com/v1/forecast?latitude=" + ",".join(f"{a:.2f}" for a, b in ch) +
                         "&longitude=" + ",".join(f"{b:.2f}" for a, b in ch) +
                         "&daily=temperature_2m_max&hourly=temperature_2m,relative_humidity_2m&past_days=3&forecast_days=7"
                         "&timezone=Asia%2FBangkok", timeout=90)
        if code != 200:
            raise RuntimeError(f"Open-Meteo http {code}")
        d = json.loads(body)
        d = d if isinstance(d, list) else [d]
        days = d[0]["daily"]["time"]
        air += [x["daily"]["temperature_2m_max"] for x in d]
        for x in d:  # the day's highest heat index (24 hours a day from local midnight)
            ht, hr = x["hourly"]["temperature_2m"], x["hourly"]["relative_humidity_2m"]
            per = []
            for di in range(len(days)):
                v = [heat_index_c(ht[h], hr[h]) for h in range(di * 24, di * 24 + 24)
                     if h < len(ht) and ht[h] is not None and hr[h] is not None]
                per.append(max(v) if v else None)
            hidx.append(per)
    nd = len(days)
    today = days.index((now + dt.timedelta(hours=7)).strftime("%Y-%m-%d")) if (now + dt.timedelta(hours=7)).strftime("%Y-%m-%d") in days else 3
    enc = lambda t: 255 if t is None else max(0, min(254, round((t + 30) * 2)))
    out = bytearray(b"HT" + bytes([1, GW, GH, nd, today, 0]) + struct.pack("<I", int(days[0].replace("-", ""))))
    for grid in (hidx, air):
        for di in range(nd):
            out += bytes(enc(grid[p][di]) for p in range(GW * GH))
    put("heat.bin", bytes(out))


def main():
    os.makedirs(OUT, exist_ok=True)
    errors = {}
    for f in (water, quakes, fires, storms, tmd_regions, tmd_warn, tmd_st, tmd_rain, heat):
        t0 = time.time()
        try:
            f()
        except Exception as e:
            errors[f.__name__] = str(e)[:200]
        print(f"{f.__name__}: {time.time() - t0:.1f} s {errors.get(f.__name__, 'ok')}")
    # a source that failed this time: its last good file again, while under 6 hours old (a missing file sends the
    # boards to the source over HTTPS, which their small memory takes badly)
    at = {k: int(now.timestamp()) for k in report}
    try:
        code, body = get(LIVE + "meta.json", tries=1)
        prev = json.loads(body) if code == 200 else {}
    except Exception:
        prev = {}
    for name in prev.get("files", {}):
        old = prev.get("at", {}).get(name, prev.get("t", 0))
        if name in report or name in ("meta.json", "index.html") or now.timestamp() - old > 6 * 3600:
            continue
        try:
            code, body = get(LIVE + name, tries=2)
            if code == 200:
                put(name, body)
                at[name] = old
                print("kept", name, f"{(now.timestamp() - old) / 3600:.1f} h old")
        except Exception as e:
            print("keep", name, e)
    put("meta.json", compact({"t": int(now.timestamp()), "files": report, "at": at, "errors": errors}))
    put("index.html", "<!doctype html><meta charset=utf-8><title>cyd-weather-data</title>"
        "<p>Data files for the CYD Weather boards, gathered hourly. Sources: USGS, NASA FIRMS, GDACS, TMD. "
        "<a href=meta.json>meta.json</a>")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
