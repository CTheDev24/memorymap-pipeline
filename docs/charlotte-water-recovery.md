# Charlotte water-query recovery preview

The reported Charlotte failure came from an Overpass server returning an HTML database error page with HTTP 200. The water query failed before City Relief could verify its building barriers.

This preview keeps the released v2.2.0 application and geometry settings, with a focused change to water acquisition:

- Try each Overpass server once, with a bounded 60-second water-query timeout.
- Update the shared server lists to the current Private.coffee service and explicit FOSSGIS backends, removing the retired French service and old Kumi hostname. This changes provider addresses only, with no road or building processing changes. References: [OSM public instances](https://wiki.openstreetmap.org/wiki/Overpass_API), [French service retirement](https://wiki.openstreetmap.org/wiki/Servers/overpass.openstreetmap.fr).
- Use correctly normalized OSMnx server URLs and restore shared settings afterward.
- Reject HTML error pages, malformed JSON and responses marked incomplete before they enter the native cache or geometry parser.
- Preserve OSMnx's existing query geometry, geographic extent, feature processing and valid cached responses.
- Keep the complete water query for strict building-barrier validation. An unsuccessful query still prevents generation; it cannot become an empty or coastline-only barrier mask.
- Report a concise retry message if every server fails.

The original v2.2.0 executable remains the stable release. This is a separate preview for owner testing and review, with no Bridge V1 code and no changes to route coordinates, colors, buildings or mesh processing.

Validation includes the exact HTTP 200 HTML failure, incomplete responses, HTTP 429/504 recovery, real OSMnx geometry parsing and cache reuse, scoped legacy/current settings, unchanged point/bbox arguments, and existing strict water/coastline regressions.

The 588-test regression suite passed, followed by 53 acquisition/cache checks after updating the provider list and timeout. A bounded live Uptown Charlotte query (west/south/east/north: -80.85, 35.21, -80.82, 35.24) returned 102 water features: 79 lines and 23 polygons, in 55.1 seconds via overpass-api.de. This is a live source-access check, not validation of the user's full marathon GPX or a physical print.
