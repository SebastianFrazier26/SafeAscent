# Data licensing and attribution

> **Draft — not legal advice; pending review.** Updated 2026-12-23. Items marked **Unconfirmed** have not been verified.

**Correction or takedown:** rights holders, and people described in accident records, can write to **sebastianfrazier26@gmail.com** with the page, the content and the reason.

## What SafeAscent licenses

- **Code:** Apache-2.0 (see `LICENSE`). That license covers **code only**.
- **Data:** SafeAscent grants **no license** to any third-party data, text, map or database shown on the site, returned by its API or held in its database, and claims no ownership of it. Each source's own terms apply. Being able to view or export something from the site is not permission to republish it.
- **Scores:** risk scores are SafeAscent's own computed estimates, derived in part from third-party data. No open data license is granted for them; see the [Terms of Use](https://safeascent.us/terms).
- No accident, route or weather records are distributed with this repository.

## How data is served

- Route details and accident reports are shown per route. A route's JSON export includes that route's details and the full text of its listed accident reports.
- The API offers no bulk listing of accident reports or of the route catalog, and calls are rate-limited.

## Sources

### Mountain Project (route catalog)

- Operated by onX; see its [terms of use](https://www.onxmaps.com/tou). SafeAscent claims no license or right to Mountain Project data.
- **Project rule (owner decision 2026-09-28):** route facts (name, grade, location, type), rock routes, and tick aggregates (ascent counts by season and month) may be displayed. No public datasets or bulk downloads.
- No Mountain Project prose (descriptions, comments, beta) is displayed or committed.
- Mountain Project data does not appear in fixtures, tests, docs, screenshots or commits.
- Candidate route names, grades, types and area names may be sent to a third-party AI service to match accident reports to routes.

### American Alpine Club, *Accidents in North American Climbing*

- © American Alpine Club and, where applicable, report authors. See the AAC [terms of use](https://americanalpineclub.org/terms-of-use/).
- SafeAscent uses facts from reports for analysis and shows report text as received, per route.
- **Attribution:** American Alpine Club, *Accidents in North American Climbing*.

### Avalanche records (Colorado Avalanche Information Center, Avalanche.org)

- Rights belong to the publishing organizations. See CAIC's [terms](https://avalanche.state.co.us/terms-use) and [Avalanche.org](https://avalanche.org/).
- **Attribution:** Colorado Avalanche Information Center, *US Avalanche Accident Reports*; Avalanche.org; the reporting avalanche center.

### U.S. National Park Service

- NPS-created material is [generally public domain](https://www.nps.gov/aboutus/disclaimer.htm). Some material on NPS sites belongs to others. NPS marks are not used.
- **Attribution:** National Park Service.

### Open-Meteo and Copernicus (weather)

- API data is offered under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) ([license page](https://open-meteo.com/en/licence), [terms](https://open-meteo.com/en/terms), read 2026-12-21).
- **Credit,** next to displayed data: [Weather data by Open-Meteo.com](https://open-meteo.com/).
- **Changes:** SafeAscent aggregates and summarizes the data and applies its own rules to it.
- **Copernicus Climate Change Service (C3S):** Contains modified Copernicus Climate Change Service information 2026. Neither the European Commission nor ECMWF is responsible for any use made of it.

### Mapbox and OpenStreetMap (map)

- Map display is under Mapbox's [terms](https://www.mapbox.com/legal/tos). The map carries the Mapbox logo and [linked attribution](https://docs.mapbox.com/help/dive-deeper/attribution/): © Mapbox, © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, Improve this map.

### USGS

- GNIS summit names and coordinates, and 3DEP elevation: USGS-produced data is [in the U.S. public domain](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits). **Credit:** U.S. Geological Survey.

### Open-Elevation

- Elevation lookups use [Open-Elevation](https://open-elevation.com/).

### Geocoding

- Accident coordinates come from source records, from the linked route or area, from USGS GNIS place names, and from geocoding with the Google Maps Geocoding API. Google-geocoded points are being replaced with other sources (GNIS, Mountain Project route and area locations, OpenStreetMap via Nominatim) where one exists; Google remains the fallback where none does.
- Points taken from OpenStreetMap: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, available under the Open Database License (ODbL).

### OpenBeta (not currently used)

- Climb and area data is [CC0 1.0](https://github.com/OpenBeta/climbing-data) (verified 2026-09-28); photos are excluded. Mountain Project is the current route source (owner decision 2026-10-12).

## User-submitted incident facts (future)

Facts submitted by users about incidents are planned to be released under CC0. The feature does not exist yet.

## No scrapers

No scraper code is committed to any GitHub repository. Open-API clients (OpenBeta GraphQL, Open-Meteo, NOAA, USGS, Macrostrat, NWS, AirNow, SNOTEL) are fine. CI's `guards` job (`scripts/check_no_scrapers.py`) enforces this.
