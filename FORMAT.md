# Format

`places.bin.gz` is one gzip stream. Unpacked, everything is little-endian unless it says otherwise, and nothing is aligned or padded.

## Header

| Field | Type |
|---|---|
| `OPLACES1` | 8 bytes |
| Source, `overture` or `whosonfirst` | Text |
| Release | Text |
| Number of entries | int32 |
| Number of shapes | int32 |

A *text* is its length in bytes (uint8) and then UTF-8. The entries follow, then the shapes, then the file ends.

## Entry

A country, region, city or part of town. Entries are numbered from 0 in the order they stand.

| Field | Type |
|---|---|
| ID | 16 bytes, big-endian |
| Level: 0 country, 1 region, 2 city, town or village, 3 part of town | uint8 |
| Latitude, in millionths of a degree | int32 |
| Longitude, in millionths of a degree | int32 |
| The entry of its country; -1 for a country, or when not known | int32 |
| How far a city spreads from its point, estimated from its population, in units of 10 m; 0 for other levels | uint16 |
| Country code, ISO 3166-1 alpha-2, or two spaces | 2 bytes |
| Name, in English where there is one, at most 250 bytes | Text |

The ID is the source's. Overture's are UUIDs. Those of Who's On First are numbers, in the last 8 bytes with the first 8 zero.

## Shape

One polygon of an entry's border. An entry has none, one or many. Shapes are sorted by entry.

| Field | Type |
|---|---|
| Entry | int32 |
| Flags | uint8 |
| Area in km² of the border this polygon is part of | float32 |
| West, south, east, north | 4 × int32 |
| Size in bytes of the rest | int32 |
| Rings | See below |

Coordinates are in 20,000ths of a degree, some 5 m.

**Flags:** 1, the border includes the territorial sea of a country or region. 2, the border is of a municipality or region of the same name, standing in for a city whose own border is not known.

**Rings** are zigzag varints (7 bits a byte, lowest first, the high bit set on all but the last byte; `n` is stored as `n << 1 ^ n >> 31`): the number of rings, then per ring the number of points and each point's longitude and latitude as the step from the point before, the first point of a ring as the step from 0, 0. The first ring is the outside, the others are holes. The last point is not a repeat of the first.

## Looking up a point

1. Collect the entries with a shape that holds the point. Test the bounding box first, then count crossings over all rings of the shape: an odd number is inside. A grid of the bounding boxes, a quarter of a degree wide, keeps the number of tests small.
2. **Country:** the smallest one, those without flag 1 before those with it.
3. **City:** the smallest one in that country without flag 2. Otherwise the nearest city by its point, less how far it spreads, if it is near enough; how near is up to the reader. Otherwise the smallest one with flag 2.
4. **Region:** the smallest one that holds the city's point, so that a city lies in one region.
5. **Part of town:** the largest one that is smaller than the city and whose own point lies in that city.

Towns, villages and hamlets without a border are left out where they lie inside another town's border.
