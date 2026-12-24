# Offline places

Files for finding the country, region, city and part of town of a point without a network. Each release holds one `places.bin.gz` with simplified borders and points of the whole world.

| Release | Made from | Size | Licence |
|---|---|---|---|
| `overture-<release>` | [Overture Maps divisions](https://docs.overturemaps.org/guides/divisions/), mostly OpenStreetMap | About 200 MB | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) |
| `whosonfirst-<date>` | [Who's On First](https://whosonfirst.org/) | About 100 MB | Open licences that ask for credit at most, per source |

Every release has a `CREDITS.md` with the sources and their licences. Whoever uses or passes on a file has to give those credits.

- [FORMAT.md](FORMAT.md) describes the file and how to look up a point.
- To make a new release, run the *Build* workflow and choose the source.
- To build a file yourself:

  ```
  pip install -r requirements.txt
  python overture.py source              # or: python whosonfirst.py source
  python build.py source places.bin.gz overture <release>
  ```

  This takes some 10 GB of disk and 14 GB of memory.
