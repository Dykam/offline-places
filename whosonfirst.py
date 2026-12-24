#!/usr/bin/env python3
"""Fetches the places of Who's On First and writes them as build.py reads them.

    pip install -r requirements.txt
    whosonfirst.py <folder> [country code ...]

Reads each country's archive from github.com/whosonfirst-data as it downloads, some tens of GB in all, and keeps none.
Writes division/<code>.parquet and division_area/<code>.parquet in the shape of Overture's divisions theme. A country
already written is skipped, so a run that broke off can be started again.

A border is left out when Who's On First gives no licence for its source, or one that restricts use, forbids commercial
use or changes, or asks for the same licence. A region left out this way gets the borders of its counties. CREDITS.md in the folder lists the sources of the others.
"""
import glob
import json
import os
import re
import sys
import tarfile
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from multiprocessing import Pool

import pyarrow as pa
import pyarrow.parquet as pq
import shapely

SOURCE = "https://codeload.github.com/whosonfirst-data/whosonfirst-data-admin-{}/tar.gz/refs/heads/master"
CODES = (
    "ad ae af ag ai al am ao aq ar as at au aw ax az ba bb bd be bf bg bh bi bj bl bm bn bo bq br bs bt bv bw by bz ca cc cd cf cg "
    "ch ci ck cl cm cn co cr cu cv cw cx cy cz de dj dk dm do dz ec ee eg eh er es et fi fj fk fm fo fr ga gb gd ge gf gg gh gi gl "
    "gm gn gp gq gr gs gt gu gw gy hk hm hn hr ht hu id ie il im in io iq ir is it je jm jo jp ke kg kh ki km kn kp kr kw ky kz la "
    "lb lc li lk lr ls lt lu lv ly ma mc md me mf mg mh mk ml mm mn mo mp mq mr ms mt mu mv mw mx my mz na nc ne nf ng ni nl no np "
    "nr nu nz om pa pe pf pg ph pk pl pm pn pr ps pt pw py qa re ro rs ru rw sa sb sc sd se sg sh si sj sk sl sm sn so sr ss st sv "
    "sx sy sz tc td tf tg th tj tk tl tm tn to tr tt tv tw tz ua ug um us uy uz va vc ve vg vi vn vu wf ws xk ye yt za zm zw").split()

SOURCES = "https://codeload.github.com/whosonfirst/whosonfirst-sources/tar.gz/refs/heads/main"
UNFIT = re.compile(r"restricted|non-?commercial|\bNC\b|\bND\b|\bSA\b|ODbL|^N/A$", re.I)

SUBTYPES = {
    "country": "country", "dependency": "dependency", "macroregion": "macroregion", "region": "region", "county": "county",
    "localadmin": "localadmin", "locality": "locality", "borough": "macrohood", "macrohood": "macrohood",
    "neighbourhood": "neighborhood", "microhood": "microhood"}
LARGE_REGIONS = ("be", "es", "fr", "gb", "it")
"""Countries whose first division, a French region or Scotland, is a macroregion there, and a province or department a region."""
ABOVE = ("country", "dependency", "macroregion", "region", "county", "localadmin", "locality", "borough", "macrohood", "neighbourhood")

DIVISIONS = pa.schema([
    ("id", pa.string()), ("subtype", pa.string()), ("class", pa.string()), ("country", pa.string()),
    ("names", pa.struct([("primary", pa.string()), ("common", pa.map_(pa.string(), pa.string()))])), ("population", pa.int64()),
    ("bbox", pa.struct([(k, pa.float64()) for k in ("xmin", "xmax", "ymin", "ymax")])),
    ("source", pa.string()), ("hierarchies", pa.list_(pa.list_(pa.struct([("division_id", pa.string())]))))])
AREAS = pa.schema([
    ("division_id", pa.string()), ("class", pa.string()), ("source", pa.string()), ("geometry", pa.binary()),
    ("bbox", pa.struct([(k, pa.float64()) for k in ("xmin", "xmax", "ymin", "ymax")]))])


def id_of(number):
    """A Who's On First ID in the 16 bytes of the format, the first eight zero."""
    return str(uuid.UUID(int=number))


def sources():
    """(name, licence, its address) per source that may be used, by the names the places give it."""
    found = {}
    with urllib.request.urlopen(SOURCES, timeout=120) as stream, tarfile.open(fileobj=stream, mode="r|gz") as archive:
        for member in archive:
            if re.fullmatch(r"[^/]+/sources/[^/]+\.json", member.name):
                s = json.load(archive.extractfile(member))
                licence = " ".join((s.get("license_type") or "").split())
                if licence and not UNFIT.search(licence):
                    for key in (s.get("name"), s.get("prefix")):
                        if key:
                            found[key] = (s.get("fullname") or s["name"], licence, (s.get("license") or "").strip())
    return found


def is_current(p):
    return p.get("mz:is_current") != 0 and not p.get("wof:superseded_by") and p.get("edtf:deprecated") in (None, "", "uuuu") \
        and p.get("edtf:cessation") in (None, "", "uuuu", "..", "open")


def read(stream, code, fit):
    """The divisions and areas of one country's archive."""
    divisions, areas = [], []
    unfit = set()  # regions whose own border may not be used
    lower = {}     # region made a county -> the macroregion above it
    archive = tarfile.open(fileobj=stream, mode="r|gz")
    for member in archive:
        archive.members = []  # it would keep every file's header otherwise
        name = member.name.rsplit("/", 1)[-1]
        if not name.endswith(".geojson") or "-alt-" in name:
            continue
        feature = json.load(archive.extractfile(member))
        p = feature["properties"]
        subtype = SUBTYPES.get(p.get("wof:placetype"))
        if not subtype or not is_current(p):
            continue
        people = next((int(v) for k in ("wof:population", "gn:population", "qs:pop") if isinstance(v := p.get(k), (int, float)) and v > 0), None)
        bordered = feature["geometry"]["type"] in ("Polygon", "MultiPolygon") and p.get("src:geom") in fit
        # Millions of the points are farms and hamlets, which nothing sets apart but that nobody counted their people.
        size = None if subtype != "locality" else "city" if (people or 0) >= 100_000 else "town" if (people or 0) >= 10_000 else "village" if people or bordered else "hamlet"
        lon, lat = p.get("lbl:longitude") or p.get("geom:longitude"), p.get("lbl:latitude") or p.get("geom:latitude")
        if lon is None or lat is None or not p.get("wof:name"):
            continue
        # A dependency is in the archive of the country it belongs to, its places in one of their own.
        country = (p.get("statoids:iso_a2") or p.get("iso:country") or code if subtype == "dependency" else code).upper()
        id = id_of(p["wof:id"])
        source = p.get("src:geom") or ""
        line = (p.get("wof:hierarchy") or [{}])[0]
        if code in LARGE_REGIONS and subtype == "macroregion":
            subtype = "region"
        elif code in LARGE_REGIONS and subtype == "region" and int(line.get("macroregion_id") or -1) > 0:
            subtype = "county"
            lower[id] = id_of(int(line["macroregion_id"]))
        numbers = [int(line.get(k + "_id") or -1) for k in ABOVE]  # some are written as text
        above = [{"division_id": id_of(n)} for n in numbers if n > 0 and n != p["wof:id"]]
        english = (p.get("name:eng_x_preferred") or [None])[0]
        if english and english[0].islower() and not p["wof:name"][0].islower():
            english = None  # a word translated rather than a name, as "hammer" for Hammersborg
        divisions.append({
            "id": id, "subtype": subtype, "class": size, "country": country,
            "names": {"primary": p["wof:name"], "common": [("en", english)] if english else []}, "population": people, "source": source,
            "bbox": {"xmin": lon, "xmax": lon, "ymin": lat, "ymax": lat}, "hierarchies": [above]})
        if bordered:
            g = shapely.make_valid(shapely.from_geojson(json.dumps(feature["geometry"])))
            west, south, east, north = g.bounds
            areas.append({"division_id": id, "class": "land", "source": source, "geometry": shapely.to_wkb(g),
                          "bbox": {"xmin": west, "xmax": east, "ymin": south, "ymax": north}})
        elif subtype == "region" and feature["geometry"]["type"] in ("Polygon", "MultiPolygon"):
            unfit.add(id)
    regions = {d["id"] for d in divisions if d["subtype"] == "region"}
    for d in divisions:
        if d["id"] in lower and lower[d["id"]] not in regions:
            d["subtype"] = "region"  # Brussels, whose macroregion is not there
    shapes = {a["division_id"]: a for a in areas}
    for region in sorted(unfit):
        inside = [shapes[d["id"]] for d in divisions if d["subtype"] == "county" and d["id"] in shapes
                  and any(up["division_id"] == region for up in d["hierarchies"][0])]
        if inside:
            g = shapely.union_all([shapely.from_wkb(a["geometry"]) for a in inside])
            west, south, east, north = g.bounds
            areas.append({"division_id": region, "class": "land", "source": inside[0]["source"], "geometry": shapely.to_wkb(g),
                          "bbox": {"xmin": west, "xmax": east, "ymin": south, "ymax": north}})
    return divisions, areas


def fetch(task):
    folder, code, fit = task
    targets = [os.path.join(folder, t, code + ".parquet") for t in ("division", "division_area")]
    if all(map(os.path.exists, targets)):
        return code, None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(SOURCE.format(code), timeout=120) as stream:
                found = read(stream, code, fit)
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return code, "not there"
            problem = e
        except (OSError, EOFError, tarfile.TarError) as e:
            problem = e
        time.sleep(10 * 2 ** attempt)
    else:
        return code, f"failed: {problem}"
    for target, rows, schema in zip(targets, found, (DIVISIONS, AREAS)):
        pq.write_table(pa.Table.from_pylist(rows, schema), target + ".part", row_group_size=5000)
        os.replace(target + ".part", target)
    return code, f"{len(found[0])} places, {len(found[1])} with borders"


def main(folder, *codes):
    for t in ("division", "division_area"):
        os.makedirs(os.path.join(folder, t), exist_ok=True)
    failed = False
    fit = sources()
    with Pool(4) as pool:
        for code, said in pool.imap_unordered(fetch, [(folder, c, set(fit)) for c in codes or CODES]):
            print(code, said or "already there", flush=True)
            failed |= bool(said and said.startswith("failed"))
    if failed:
        sys.exit(1)
    used = Counter()
    for path in glob.glob(os.path.join(folder, "division_area", "*.parquet")):
        used.update(pq.read_table(path, columns=["source"])["source"].to_pylist())
    with open(os.path.join(folder, "CREDITS.md"), "w") as out:
        out.write("# Credits\n\nData from Who's On First. [License](https://whosonfirst.org/docs/licenses/).\n\n"
                  "Points, names and numbers of people come from Who's On First, which has many of them from GeoNames (CC BY) "
                  "and Quattroshapes (CC BY). The borders come from the sources below. They were simplified.\n\n"
                  "| Source | Licence | Borders |\n|---|---|---|\n")
        rows = Counter()
        for key, count in used.items():
            rows[fit[key]] += count
        for (name, licence, link), count in rows.most_common():
            licence = f"[{licence}]({link})" if link.startswith("http") else licence
            out.write(f"| {name} | {licence} | {count} |\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
