#!/usr/bin/env python3
"""Builds places.bin.gz from borders and points of places.

    pip install -r requirements.txt
    build.py <folder with division/*.parquet and division_area/*.parquet> <places.bin.gz> <overture | whosonfirst> <release>

overture.py and whosonfirst.py make the folder. FORMAT.md describes the result.
"""
import glob
import gzip
import math
import os
import re
import struct
import sys
import unicodedata
import uuid
from multiprocessing import Pool

import duckdb
import numpy as np
import pyarrow.parquet as pq
import shapely

COUNTRY, REGION, CITY, PART = range(4)
WATERS, COARSE = 1, 2
"""Shape flags: a country's or region's territorial sea; a municipality standing in for a city's own border."""

DEGREES = 2e4
"""Shapes are kept to about five metres."""
TOLERANCE = {COUNTRY: 0.001, REGION: 0.001, CITY: 0.0005, PART: 0.0003}
PEOPLE_PER_KM2 = 5000
CITY_EDGE_KM, EDGE_KM = 12, 3
COARSE_POPULATION = 100_000
"""How many people a city has before a whole region of its name counts as its border."""

FEWEST_CITIES, FEWEST_COUNTRIES = 100_000, 200

ADMIN_WORDS = re.compile(
    r"\b(kommune|kommun|municipality|municipal|municipio|concelho|gemeente|gemeinde|stadt|city of|city|"
    r"metropolitan|greater|δημος|obcina|opstina|grad|urban|district of)\b")


def plain(name):
    """A name to compare by: without accents, case and the words for a municipality."""
    if not name:
        return None
    folded = "".join(c for c in unicodedata.normalize("NFD", name.lower()) if not unicodedata.combining(c))
    words = ADMIN_WORDS.sub(" ", folded)
    return " ".join(words.split()) or folded


def same_name(a, b):
    """Whether two sets of names share one, a Scandinavian genitive (Stockholms kommun) counted as its word."""
    a, b = ({plain(n) for n in names} - {None} for names in (a, b))
    return any(x == y or x + "s" == y for x in a for y in b)


def edge_km(people, kind):
    return min(CITY_EDGE_KM if kind == "city" else EDGE_KM, math.sqrt((people or 0) / (math.pi * PEOPLE_PER_KM2)))


def varints(values):
    """Zigzag varints of an integer array."""
    z = ((values << 1) ^ (values >> 63)).astype(np.uint64)
    out = np.zeros((len(z), 5), np.uint8)
    length = np.ones(len(z), np.int64)
    for i in range(5):
        out[:, i] = (z & 0x7F).astype(np.uint8)
        z = z >> np.uint64(7)
        more = z > 0
        out[more, i] |= 0x80
        length += more if i < 4 else 0
    return out[np.arange(5) < length[:, None]].tobytes()


def encode(polygon):
    """(bounding box, rings) of a polygon at the format's precision; None when nothing is left of it."""
    rings = []
    for ring in [polygon.exterior, *polygon.interiors]:
        p = np.rint(shapely.get_coordinates(ring) * DEGREES).astype(np.int64)
        p = p[np.concatenate(([True], np.any(p[1:] != p[:-1], axis=1)))]
        if len(p) >= 4:
            rings.append(p[:-1])
        elif not rings:
            return None
    body = [varints(np.array([len(rings)]))]
    for p in rings:
        body.append(varints(np.array([len(p)])))
        body.append(varints(np.diff(p, axis=0, prepend=0).ravel()))
    west, south = rings[0].min(axis=0)
    east, north = rings[0].max(axis=0)
    return (int(west), int(south), int(east), int(north)), b"".join(body)


wanted = {}
"""Per division, the (level, flags) its area is wanted as."""


def begin(w):
    wanted.update(w)


def shapes_of(task):
    """[(division, flags, area in km², point, [(box, rings)])] of one row group's wanted areas."""
    path, group = task
    t = pq.ParquetFile(path).read_row_group(group, columns=["division_id", "class", "geometry"])
    out = []
    for division, kind, wkb in zip(t["division_id"].to_pylist(), t["class"].to_pylist(), t["geometry"]):
        uses = [u for u in wanted.get(division, ()) if kind == "land" or u[0] in (COUNTRY, REGION)]
        if not uses:
            continue
        g = shapely.from_wkb(wkb.as_py())
        at = shapely.point_on_surface(g)
        km2 = shapely.area(g) * 111.2 ** 2 * math.cos(math.radians(at.y))
        for level, flags in uses:
            simple = shapely.simplify(g, TOLERANCE[level] * (2 if flags & COARSE else 1), preserve_topology=True)
            parts = [e for p in shapely.get_parts(simple) if p.geom_type == "Polygon" and not p.is_empty and (e := encode(p))]
            if parts:
                out.append((division, level, flags | (WATERS if kind != "land" else 0), km2, (at.x, at.y), parts))
    return out


def covered(task):
    """Which of the wanted points (id, lon, lat) lie inside a town's or village's own border, of one row group."""
    path, group = task
    t = pq.ParquetFile(path).read_row_group(group, columns=["division_id", "class", "geometry", "bbox"])
    ids, tree = wanted["ids"], wanted["tree"]
    keep = [i for i, (d, c) in enumerate(zip(t["division_id"].to_pylist(), t["class"].to_pylist())) if c == "land" and d in wanted["borders"]]
    if not keep:
        return []
    shapes = shapely.from_wkb(t["geometry"].combine_chunks().take(keep).to_numpy(zero_copy_only=False))
    shapely.prepare(shapes)
    return [ids[p] for p in set(tree.query(shapes, predicate="contains")[1].tolist())]


def main(folder, target, source, release):
    db = duckdb.connect()
    divisions, areas = (os.path.join(folder, t, "*.parquet") for t in ("division", "division_area"))
    db.execute(
        "CREATE TABLE d AS SELECT id, subtype, class, country, names.primary AS name, names.common['en'] AS english, population, "
        "(bbox.xmin + bbox.xmax) / 2 AS lon, (bbox.ymin + bbox.ymax) / 2 AS lat, "
        "list_transform(hierarchies[1], lambda h: h.division_id) AS above FROM read_parquet(?) "
        "WHERE subtype IN ('country', 'dependency', 'region', 'county', 'localadmin', 'macrohood', 'neighborhood', 'microhood') "
        "OR (subtype = 'locality' AND (class IS NULL OR class <> 'hamlet'))", [divisions])
    db.execute("CREATE TABLE a AS SELECT DISTINCT division_id AS id FROM read_parquet(?) WHERE class = 'land'", [areas])
    rows = {r[0]: r[1:] for r in db.execute("SELECT d.*, a.id IS NOT NULL FROM d LEFT JOIN a USING (id)").fetchall()}
    # Of a row: subtype, class, country, name, english, population, lon, lat, above, whether it has an area.
    print(len(rows), "divisions")

    level = {}   # of an entry of the result
    border = {}  # area's division -> (entry, level, flags)
    bare = []    # cities, towns and villages without an own border
    for id, r in rows.items():
        subtype, kind, own = r[0], r[1], r[9]
        if subtype in ("country", "dependency"):
            level[id] = COUNTRY
        elif subtype == "region":
            level[id] = REGION
        elif subtype == "locality" and kind:
            level[id] = CITY
            if not own:
                bare.append(id)
        elif own and subtype in ("locality", "macrohood", "neighborhood", "microhood"):
            level[id] = PART
        if own and id in level:
            border[id] = (id, level[id], 0)

    discs = []  # cities a village can be a part of: (id, lon, lat, km)
    also = {}   # area's division -> city, for an area that is a region's own too
    for id in sorted(bare, key=lambda i: (rows[i][1] != "city", -(rows[i][5] or 0))):
        r = rows[id]
        if r[1] == "city":
            discs.append((id, r[6], r[7], edge_km(r[5], "city")))
        for up in reversed(r[8] or []):
            a = rows.get(up)
            if not a or not a[9] or a[0] not in ("localadmin", "county", "region"):
                continue
            if a[0] == "region" and (r[1] != "city" or (r[5] or 0) < COARSE_POPULATION):
                continue
            if same_name((r[3], r[4]), (a[3], a[4])):
                if up not in also:
                    also[up] = id
                break

    # A village inside a city that has no border of its own is a part of it, as Lisbon's parishes are.
    near = shapely.STRtree([shapely.Point(d[1], d[2]).buffer(max(d[3], 0.1) / 111) for d in discs])
    small = [i for i, l in level.items() if l == CITY and rows[i][1] in ("village", "town")]
    inside = near.query(shapely.points([rows[i][6] for i in small], [rows[i][7] for i in small]), predicate="within")
    parts = {small[a] for a, b in zip(*inside) if rows[small[a]][2] == rows[discs[b][0]][2]
             and math.hypot((rows[small[a]][6] - discs[b][1]) * math.cos(math.radians(discs[b][2])), rows[small[a]][7] - discs[b][2]) * 111 < discs[b][3]}
    for id in parts:
        if rows[id][9]:
            level[id], border[id] = PART, (id, PART, 0)
        else:
            del level[id]
            also = {a: c for a, c in also.items() if c != id} if id in also.values() else also
    print(len(parts), "villages inside a city without a border")

    # A place inside another's own border is never the nearest that counts.
    tasks = [(p, g) for p in glob.glob(areas) for g in range(pq.ParquetFile(p).metadata.num_row_groups)]
    held = set(also.values())
    ids = [i for i in bare if i in level and i not in held and rows[i][1] != "city"]
    points = {"ids": ids, "tree": shapely.STRtree(shapely.points([rows[i][6] for i in ids], [rows[i][7] for i in ids])),
              "borders": {d for d, (_, l, _) in border.items() if l == CITY}}
    with Pool(initializer=begin, initargs=(points,)) as pool:
        for found in pool.imap_unordered(covered, tasks, chunksize=2):
            for id in found:
                level.pop(id, None)

    want = {d: [(l, f)] for d, (_, l, f) in border.items()}
    for d in also:
        want.setdefault(d, []).append((CITY, COARSE))
    index = {}
    entries = []
    for id, l in level.items():
        index[id] = len(entries)
        entries.append(id)
    shapes = []
    with Pool(initializer=begin, initargs=(want,)) as pool:
        for found in pool.imap_unordered(shapes_of, tasks, chunksize=2):
            shapes += [(index[also[d] if flags & COARSE else d], flags, km2, at, box, body) for d, _, flags, km2, at, parts in found for box, body in parts]
    shapes.sort(key=lambda s: (s[0], s[1], s[4]))
    print(len(entries), "entries,", len(shapes), "shapes")

    codes = {rows[i][2]: index[i] for i in sorted(entries, key=lambda i: rows[i][0] == "country") if level[i] == COUNTRY}
    inner = {}
    for s in shapes:
        inner.setdefault(s[0], s[3])
    cities, countries = (sum(l == wanted_level for l in level.values()) for wanted_level in (CITY, COUNTRY))
    if cities < FEWEST_CITIES or countries < FEWEST_COUNTRIES:
        sys.exit(f"Only {cities} cities and {countries} countries: the source is not whole.")
    # Without a time or a name in it, so that the same data gives the same file.
    with open(target + ".part", "wb") as file, gzip.GzipFile("", "wb", 6, file, 0) as out:
        out.write(b"OPLACES1" + b"".join(bytes([len(t)]) + t for t in (source.encode(), release.encode())))
        out.write(struct.pack("<ii", len(entries), len(shapes)))
        for id in entries:
            r, l = rows[id], level[id]
            name = (r[4] or r[3] or "").encode()[:250].decode(errors="ignore").encode()
            lon, lat = inner[index[id]] if l == PART and index[id] in inner else (r[6], r[7])
            above = codes.get(r[2], -1) if l != COUNTRY else -1
            edge = edge_km(r[5], r[1]) if l == CITY else 0
            out.write(uuid.UUID(id).bytes + struct.pack("<BiiiH2s", l, round(lat * 1e6), round(lon * 1e6), above, round(edge * 100), (r[2] or "  ").encode()[:2]))
            out.write(bytes([len(name)]) + name)
        for entry, flags, km2, _, box, body in shapes:
            out.write(struct.pack("<iBfiiiii", entry, flags, km2, *box, len(body)) + body)
    os.replace(target + ".part", target)
    print(os.path.getsize(target) // 10**6, "MB")


if __name__ == "__main__":
    main(*sys.argv[1:5])
