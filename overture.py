#!/usr/bin/env python3
"""Fetches the divisions of an Overture Maps release, some 5 GB, for build.py.

    overture.py <folder> [release]

Takes the newest release when none is named, and prints which it took.
"""
import os
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BUCKET = "https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/"
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def listing(**query):
    with urllib.request.urlopen(BUCKET + "?" + urllib.parse.urlencode({"list-type": 2, **query}), timeout=60) as reply:
        found = ET.parse(reply).getroot()
    if found.findtext(NS + "IsTruncated") == "true":
        sys.exit("The list of files is longer than expected.")
    return found


def newest():
    prefixes = [e.text for e in listing(prefix="release/", delimiter="/").iter(NS + "Prefix")]
    return max(p.split("/")[1] for p in prefixes if p.count("/") == 2)


def main(folder, release=None):
    release = release or newest()
    for kind in ("division", "division_area"):
        os.makedirs(os.path.join(folder, kind), exist_ok=True)
        files = [(e.findtext(NS + "Key"), int(e.findtext(NS + "Size")))
                 for e in listing(prefix=f"release/{release}/theme=divisions/type={kind}/").iter(NS + "Contents")]
        if not files:
            sys.exit(f"Release {release} has no {kind}.")
        for key, size in files:
            target = os.path.join(folder, kind, os.path.basename(key))
            if os.path.exists(target) and os.path.getsize(target) == size:
                continue
            urllib.request.urlretrieve(BUCKET + urllib.parse.quote(key), target + ".part")
            os.replace(target + ".part", target)
    with open(os.path.join(folder, "CREDITS.md"), "w") as out:
        out.write(CREDITS.format(release=release))
    print(release)


CREDITS = """# Credits

© OpenStreetMap contributors, Overture Maps Foundation.

Made from the divisions theme of Overture Maps, release {release}. The borders were simplified.
places.bin.gz is a database derived from OpenStreetMap and is available under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/).

| Source | Licence |
|---|---|
| [OpenStreetMap](https://www.openstreetmap.org/copyright) | ODbL 1.0 |
| Esri Community Maps contributors | CC BY 4.0 |
| [geoBoundaries](https://www.geoboundaries.org/) | CC BY 4.0 |
| [Land Information New Zealand](https://www.linz.govt.nz/) | CC BY 4.0 |
| Dados Abertos | CC0 1.0 |
| Overture Maps, variant names | ODbL 1.0 |

[Overture's attribution page](https://docs.overturemaps.org/attribution/)
"""

if __name__ == "__main__":
    main(*sys.argv[1:3])
