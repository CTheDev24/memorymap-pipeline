from __future__ import annotations

import logging
import traceback
from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Mapping

import numpy as np
import shapely.geometry as geom
import shapely.ops as ops

from .geometry import repair_polygon
from .mesh import route_mesh_from_polygon
from .projection import apply_transform, project_lonlat_array


@dataclass(frozen=True)
class RoadTerrainCorridor:
    centerline: geom.LineString
    region: geom.base.BaseGeometry
    width_mm: float
    classification: str


@dataclass(frozen=True)
class RoadStyle:
    """Resolved, profile-specific defaults for printable road geometry."""

    road_types: tuple[str, ...]
    road_widths_mm: Mapping[str, float]
    visible_height_mm: float
    terrain_smoothing_types: tuple[str, ...]


URBAN_ROAD_TYPES = (
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
    "residential",
    "living_street",
    "unclassified",
    "service",
    "cycleway",
)
URBAN_ROAD_WIDTHS_MM = MappingProxyType(
    {
        "motorway": 2.4,
        "motorway_link": 2.0,
        "trunk": 2.0,
        "trunk_link": 1.8,
        "primary": 2.0,
        "primary_link": 1.8,
        "secondary": 1.6,
        "secondary_link": 1.4,
        "tertiary": 1.4,
        "tertiary_link": 1.2,
        "residential": 1.1,
        "living_street": 1.0,
        "unclassified": 1.0,
        "service": 0.8,
        "pedestrian": 1.0,
        "cycleway": 0.7,
        "footway": 0.6,
        "path": 0.5,
        "track": 0.7,
    }
)
URBAN_ROAD_HEIGHT_MM = 0.8
URBAN_ROAD_TERRAIN_SMOOTHING_TYPES = (
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
)

LANDSCAPE_ROAD_TYPES = (
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
)
LANDSCAPE_ROAD_WIDTHS_MM = MappingProxyType(
    {
        "motorway": 1.4,
        "motorway_link": 1.1,
        "trunk": 1.2,
        "trunk_link": 1.0,
        "primary": 1.0,
        "primary_link": 0.8,
    }
)
LANDSCAPE_ROAD_HEIGHT_MM = 0.4
LANDSCAPE_ROAD_TERRAIN_SMOOTHING_TYPES = LANDSCAPE_ROAD_TYPES

_ROAD_STYLES = MappingProxyType(
    {
        "urban": RoadStyle(
            URBAN_ROAD_TYPES,
            URBAN_ROAD_WIDTHS_MM,
            URBAN_ROAD_HEIGHT_MM,
            URBAN_ROAD_TERRAIN_SMOOTHING_TYPES,
        ),
        "landscape": RoadStyle(
            LANDSCAPE_ROAD_TYPES,
            LANDSCAPE_ROAD_WIDTHS_MM,
            LANDSCAPE_ROAD_HEIGHT_MM,
            LANDSCAPE_ROAD_TERRAIN_SMOOTHING_TYPES,
        ),
    }
)


def resolve_road_style(style_profile: str) -> RoadStyle:
    """Return immutable road defaults for an Urban or Landscape profile."""
    try:
        return _ROAD_STYLES[style_profile]
    except KeyError as exc:
        raise ValueError(f"Unsupported style profile: {style_profile}") from exc


def _normalize_highway_value(highway):
    if isinstance(highway, (list, tuple)):
        return highway[0]
    return highway


def _normalized_tag_values(value: object) -> set[str]:
    if isinstance(value, (list, tuple, set)):
        return {str(item).strip().lower() for item in value if str(item).strip()}
    if value is None:
        return set()
    normalized = str(value).strip().lower()
    return {normalized} if normalized else set()


OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

OVERPASS_TIMEOUT = 60

_ROAD_EXTRUSION_MAX_SPLIT_DEPTH = 8
_ROAD_EXTRUSION_MIN_AREA_MM2 = 0.01
_ROAD_EXTRUSION_SIMPLIFY_MM = 0.002


def _polygon_parts(shape) -> list[geom.Polygon]:
    if isinstance(shape, geom.Polygon):
        return [] if shape.is_empty else [shape]
    if isinstance(shape, geom.MultiPolygon):
        return [part for part in shape.geoms if not part.is_empty]
    if hasattr(shape, "geoms"):
        return [part for child in shape.geoms for part in _polygon_parts(child)]
    return []


def _bisect_polygon(polygon: geom.Polygon) -> list[geom.Polygon]:
    """Split a complex polygon without changing its printable footprint."""
    min_x, min_y, max_x, max_y = polygon.bounds
    width = max_x - min_x
    height = max_y - min_y
    padding = max(width, height, 1.0) + 1.0
    if width >= height:
        midpoint = (min_x + max_x) / 2.0
        cutter = geom.LineString([(midpoint, min_y - padding), (midpoint, max_y + padding)])
    else:
        midpoint = (min_y + max_y) / 2.0
        cutter = geom.LineString([(min_x - padding, midpoint), (max_x + padding, midpoint)])

    try:
        pieces = _polygon_parts(ops.split(polygon, cutter))
    except Exception:
        return []
    return [piece for piece in pieces if piece.area > 0]


def _extrude_road_polygon(
    polygon: geom.Polygon,
    *,
    height_mm: float,
    z_offset: float,
    split_depth: int = 0,
    processing_stats: dict | None = None,
    exact_recovery: bool = False,
) -> list[object]:
    """Extrude a road polygon, subdividing only when triangulation is invalid.

    Dense urban road buffers often union into one polygon with thousands of
    vertices and holes.  A triangulation failure in that single polygon used to
    discard the entire connected street network.  Spatial bisection keeps the
    same footprint while giving the triangulator smaller, independently
    watertight solids that slicers can combine as one road object.
    """
    try:
        mesh = route_mesh_from_polygon(polygon, height_mm=height_mm, z_offset=z_offset)
        if exact_recovery and abs(mesh.volume - polygon.area * height_mm) > max(1e-10, polygon.area * height_mm * 1e-9):
            raise ValueError("Road extrusion changed footprint volume")
        return [mesh]
    except Exception as exc:
        try:
            # Normal extrusion welds nearby vertices. Exact thin Boolean
            # fragments need shared indices without coordinate welding.
            mesh = _extrude_indexed_road_polygon(polygon, height_mm, z_offset)
            if processing_stats is not None:
                processing_stats["indexed_recovery_count"] = processing_stats.get("indexed_recovery_count", 0) + 1
            return [mesh]
        except Exception:
            pass
        simplified = polygon if exact_recovery else polygon.simplify(
            _ROAD_EXTRUSION_SIMPLIFY_MM, preserve_topology=True,
        )
        if not exact_recovery and (
            not simplified.is_empty
            and isinstance(simplified, geom.Polygon)
            and len(simplified.exterior.coords) < len(polygon.exterior.coords)
        ):
            try:
                return [
                    route_mesh_from_polygon(
                        simplified,
                        height_mm=height_mm,
                        z_offset=z_offset,
                    )
                ]
            except Exception:
                pass
        if (
            split_depth >= _ROAD_EXTRUSION_MAX_SPLIT_DEPTH
            or polygon.area < 2.0 * _ROAD_EXTRUSION_MIN_AREA_MM2
        ):
            _record_road_mesh_failure(processing_stats, polygon, split_depth, str(exc))
            logging.warning(
                "Skipping invalid road polygon after %d subdivision levels: %s",
                split_depth,
                exc,
            )
            return []

        pieces = _bisect_polygon(polygon)
        if len(pieces) < 2:
            _record_road_mesh_failure(processing_stats, polygon, split_depth, str(exc))
            logging.warning(
                "Skipping invalid road polygon that could not be subdivided: %s",
                exc,
            )
            return []

        meshes = []
        for piece in pieces:
            meshes.extend(
                _extrude_road_polygon(
                    piece,
                    height_mm=height_mm,
                    z_offset=z_offset,
                    split_depth=split_depth + 1,
                    processing_stats=processing_stats,
                    exact_recovery=exact_recovery,
                )
            )
        return meshes


def _extrude_indexed_road_polygon(polygon, height_mm, z_offset):
    """Recover failed road extrusion without welding or changing its footprint."""
    from trimesh import Trimesh
    from trimesh.creation import triangulate_polygon
    from trimesh.geometry import faces_to_edges
    from trimesh.grouping import group_rows

    if not polygon.is_valid or height_mm <= 0:
        raise ValueError("Indexed road recovery requires a valid polygon and positive height")
    vertices, caps = triangulate_polygon(polygon)
    first = vertices[caps[:, 1]] - vertices[caps[:, 0]]
    second = vertices[caps[:, 2]] - vertices[caps[:, 0]]
    cross = first[:, 0] * second[:, 1] - first[:, 1] * second[:, 0]
    tolerance = max(1e-12, polygon.area * 1e-10)
    if abs(np.abs(cross).sum() * 0.5 - polygon.area) > tolerance:
        raise ValueError("Indexed road cap triangulation overlaps or loses footprint area")
    caps = caps[cross != 0].copy()
    caps[cross[cross != 0] < 0] = caps[cross[cross != 0] < 0, ::-1]
    if not len(caps):
        raise ValueError("Indexed road recovery produced no cap faces")
    # Validate actual cap coverage, including holes and concavities. Matching
    # area or volume alone does not establish footprint equality.
    projected = ops.unary_union([geom.Polygon(vertices[face]) for face in caps])
    if projected.symmetric_difference(polygon).area > tolerance:
        raise ValueError("Indexed road recovery changed the projected footprint")
    edges = faces_to_edges(caps)
    boundary = edges[group_rows(np.sort(edges, axis=1), require_count=1)]
    count = len(vertices)
    lower = np.column_stack((vertices, np.full(count, z_offset)))
    upper = np.column_stack((vertices, np.full(count, z_offset + height_mm)))
    start, end = boundary.T
    walls = np.vstack((np.column_stack((start, end, end + count)),
                       np.column_stack((start, end + count, start + count))))
    mesh = Trimesh(vertices=np.vstack((lower, upper)),
                   faces=np.vstack((caps[:, ::-1], caps + count, walls)), process=False)
    mesh.remove_unreferenced_vertices()
    if (not mesh.is_watertight or not mesh.is_winding_consistent
        or not np.isfinite(mesh.vertices).all() or mesh.volume <= 0):
        raise ValueError("Indexed road recovery failed mesh validation")
    return mesh


def _record_road_mesh_failure(stats, polygon, depth, reason):
    if stats is None:
        return
    stats["failed_polygon_count"] = stats.get("failed_polygon_count", 0) + 1
    stats["failed_area_mm2"] = stats.get("failed_area_mm2", 0.0) + polygon.area
    failures = stats.setdefault("failed_polygons", [])
    if len(failures) < 128:
        failures.append({"area_mm2": polygon.area, "bounds_mm": list(polygon.bounds),
                         "split_depth": depth, "reason": reason,
                         "geometry": geom.mapping(polygon)})


def _extrude_road_regions(regions, *, hierarchical, embed_depth_mm, z_offset, processing_stats=None):
    if processing_stats is not None:
        processing_stats["recovery_algorithm"] = "indexed-road-v1"
        processing_stats["exact_recovery"] = bool(hierarchical)
    meshes = []
    for region, visible_height in regions:
        # Mixed intersections retain polygons alongside zero-area contacts.
        for polygon in _polygon_parts(region):
            if not hierarchical or polygon.area > 1e-8:
                meshes.extend(
                    _extrude_road_polygon(
                        polygon, height_mm=visible_height + embed_depth_mm, z_offset=z_offset,
                        processing_stats=processing_stats,
                        exact_recovery=hierarchical,
                    )
                )
    return meshes


def download_and_build_roads(
    bbox: tuple[float, float, float, float] | None,
    center_lat: float,
    center_lon: float,
    transform: dict,
    road_types: Iterable[str],
    road_widths: dict,
    road_height_mm: float,
    network_type: str = "all",
    map_width_mm: float = 190.0,
    map_height_mm: float = 190.0,
    margin_mm: float = 8.0,
    debug: bool = False,
    z_offset: float = 0.0,
    embed_depth_mm: float = 0.0,
    radius_m: float | None = None,
    roads_file: str | None = None,
    terrain_smoothing_types: Iterable[str] = (),
    excluded_service_types: Iterable[str] = (),
    excluded_access: Iterable[str] = (),
    priority_region: geom.base.BaseGeometry | None = None,
    barrier_types: Iterable[str] = (),
    barrier_polygons: list | None = None,
    road_heights_mm: dict | None = None,
    grouping_barrier_widths_mm: dict | None = None,
    local_road_region: geom.base.BaseGeometry | None = None,
    major_road_types: Iterable[str] = (),
    acquisition_stats: dict | None = None,
    processing_stats: dict | None = None,
    class_meshes_out: dict | None = None,
    adaptive_streets: bool = False,
    street_spacing_mm: float = .7,
    source_cache=None,
) -> tuple[geom.base.BaseGeometry | None, object | None]:
    """Download OSM drivable roads within bbox (lat_min, lat_max, lon_min, lon_max), buffer them
    using widths from road_widths (mm). ``road_height_mm`` is the visible height above
    the base; ``embed_depth_mm`` extends the mesh downward for a reliable overlap.

    Returns (buffered_polygons (shapely), mesh_or_none).
    """
    if acquisition_stats is not None:
        acquisition_stats.update(state="failed", source_count=0)
    raised_polys = []
    # If a local roads file is provided, use geopandas to load it instead of OSMnx
    LineString = geom.LineString
    source_key = None
    cached_source = None
    if source_cache is not None:
        from .generation_cache import fingerprint, source_identity

        source_key = fingerprint((bbox, center_lat, center_lon, radius_m, network_type,
                                  source_identity(roads_file)))
        cached_source = source_cache.restore("road_source", source_key, copy=False)
    if cached_source is None:
        if roads_file is not None:
            try:
                import geopandas as gpd
                from shapely.geometry import LineString

                edges = gpd.read_file(roads_file)
                # Expect the GeoDataFrame to contain LineString geometries
            except Exception as exc:
                if acquisition_stats is not None:
                    acquisition_stats["error"] = str(exc)
                logging.warning("Failed to read local roads file %s: %s", roads_file, exc)
                return None, None
        else:
            try:
                import osmnx as ox
                from shapely.geometry import LineString
            except Exception as exc:  # pragma: no cover - optional dependency
                if acquisition_stats is not None:
                    acquisition_stats["error"] = str(exc)
                logging.warning("OSMnx not available or failed to import: %s", exc)
                return None, None

            edges = None
            # OSMnx 2 uses a base URL and appends /interpreter itself. Assigning
            # the removed overpass_endpoint setting silently leaves the default
            # server in use, so every apparent fallback retries the same server.
            modern_osmnx = hasattr(ox.settings, "overpass_url")
            endpoint_setting = "overpass_url" if modern_osmnx else "overpass_endpoint"
            original_endpoint = getattr(ox.settings, endpoint_setting)
            try:
                for endpoint in OVERPASS_ENDPOINTS:
                    try:
                        setattr(ox.settings, endpoint_setting,
                                endpoint.removesuffix("/interpreter") if modern_osmnx else endpoint)
                        if radius_m is not None:
                            G = ox.graph_from_point(
                                (center_lat, center_lon), dist=radius_m, network_type=network_type
                            )
                        else:
                            lat_min, lat_max, lon_min, lon_max = bbox
                            if modern_osmnx:
                                G = ox.graph_from_bbox(
                                    (lon_min, lat_min, lon_max, lat_max), network_type=network_type
                                )
                            else:
                                G = ox.graph_from_bbox(
                                    north=lat_max, south=lat_min, east=lon_max, west=lon_min,
                                    network_type=network_type,
                                )
                        edges = ox.graph_to_gdfs(G, nodes=False, edges=True, fill_edge_geometry=True)
                        break
                    except Exception as exc:
                        if acquisition_stats is not None:
                            acquisition_stats.setdefault("attempts", []).append(
                                {"endpoint": endpoint, "error": str(exc)}
                            )
                            acquisition_stats["error"] = str(exc)
                            acquisition_stats["traceback"] = traceback.format_exc()
                        logging.warning("Failed to download OSM data via %s: %s", endpoint, exc)
                        edges = None
            finally:
                setattr(ox.settings, endpoint_setting, original_endpoint)

            if edges is None:
                return None, None

    else:
        edges, saved_stats = cached_source
        if acquisition_stats is not None:
            acquisition_stats.update(saved_stats)

    if acquisition_stats is not None:
        acquisition_stats.pop("error", None)
        acquisition_stats.pop("traceback", None)
        acquisition_stats.update(
            state="complete" if len(edges) else "empty", source_count=len(edges)
        )
    if source_cache is not None and cached_source is None:
        source_cache.store("road_source", source_key,
                           (edges, dict(acquisition_stats or {})), copy=False)
    road_types = set(road_types)
    barrier_types = set(barrier_types)
    buffered_polys = []
    smoothing_polys = []
    smoothing_corridors = []
    smoothing_corridor_keys = set()
    smoothing_types = set(terrain_smoothing_types)
    blocked_service_types = {str(value).strip().lower() for value in excluded_service_types}
    blocked_access = {str(value).strip().lower() for value in excluded_access}

    # Create clipping boundary to keep roads within map bounds
    clip_box = geom.box(margin_mm, margin_mm, map_width_mm - margin_mm, map_height_mm - margin_mm)
    def projected_records():
        for _, row in edges.iterrows():
            hw = row.get("highway")
            if hw is None:
                continue
            hw_norm = _normalize_highway_value(hw)
            if hw_norm not in road_types | barrier_types:
                continue
            if (
                hw_norm == "service"
                and _normalized_tag_values(row.get("service")) & blocked_service_types
            ):
                continue
            if _normalized_tag_values(row.get("access")) & blocked_access:
                continue

            geom_obj = row.get("geometry")
            if geom_obj is None:
                continue

            # extract lat/lon arrays (shapely gives coords as (lon, lat))
            coords = np.array(geom_obj.coords)
            if coords.shape[0] < 2:
                continue
            lons = coords[:, 0]
            lats = coords[:, 1]

            projected = project_lonlat_array(lats, lons, center_lat=center_lat, center_lon=center_lon)
            frame = transform.get("map_frame")
            transformed = (
                frame.transform_projected(projected)
                if frame is not None
                else apply_transform(projected, transform)
            )

            # build shapely LineString in mm coordinates
            line = LineString([(float(x), float(y)) for x, y in transformed])
            name_values = _normalized_tag_values(row.get("name")) - {"nan", "none"}
            yield line, hw_norm, ";".join(sorted(name_values))

    prepared = list(projected_records()) if adaptive_streets else projected_records()

    selected = None
    if adaptive_streets:
        from .map_styles import ROAD_CLASSES
        from .street_selection import select_streets

        widths = {cls: max(float(road_widths.get(kind, .4)) for kind in kinds)
                  for cls, kinds in ROAD_CLASSES.items()}
        visible = []
        for i, (line, highway, name) in enumerate(prepared):
            if highway in road_types:
                clipped_line = line.intersection(clip_box)
                if not clipped_line.is_empty and clipped_line.length > 0:
                    visible.append((i, (clipped_line, highway, name)))
        keep, selection_stats = select_streets(
            [entry for _, entry in visible], priority_region, widths, street_spacing_mm,
        )
        selected = {visible[i][0] for i in keep}
        if processing_stats is not None:
            processing_stats["selection"] = selection_stats
    class_polygons = {}
    for index, (line, hw_norm, _name) in enumerate(prepared):

        if grouping_barrier_widths_mm is not None and barrier_polygons is not None:
            boundary = line.buffer(
                float(grouping_barrier_widths_mm.get(hw_norm, 0.1)) / 2, cap_style=2, join_style=1
            ).intersection(clip_box)
            if not boundary.is_empty:
                barrier_polygons.append(boundary)
        width_mm = float(road_widths.get(hw_norm, 1.0))
        poly = line.buffer(width_mm / 2.0, resolution=16, cap_style=2, join_style=1)
        if not poly.is_empty:
            # Clip road to map boundaries
            try:
                clipped = poly.intersection(clip_box)
                if not clipped.is_empty:
                    if grouping_barrier_widths_mm is None and barrier_polygons is not None:
                        barrier_polygons.append(clipped)
                    if hw_norm not in road_types:
                        continue
                    if selected is not None and index not in selected:
                        continue
                    if local_road_region is not None and hw_norm not in major_road_types:
                        clipped = clipped.intersection(local_road_region)
                        if clipped.is_empty:
                            continue
                    buffered_polys.append(clipped)
                    if class_meshes_out is not None:
                        from .map_styles import road_class

                        class_polygons.setdefault(road_class(hw_norm), []).append(clipped)
                    if (
                        road_heights_mm
                        and road_heights_mm.get(hw_norm, road_height_mm) >= road_height_mm
                    ):
                        raised_polys.append(clipped)
                    if hw_norm in smoothing_types:
                        smoothing_polys.append(clipped)
                        key = (hw_norm, line.normalize().wkb)
                        if key not in smoothing_corridor_keys:
                            smoothing_corridor_keys.add(key)
                            smoothing_corridors.append(
                                RoadTerrainCorridor(line, clipped, width_mm, hw_norm)
                            )
            except Exception:
                if class_meshes_out is not None or adaptive_streets:
                    raise ValueError("Road clipping or class partition preparation failed")
                # If clipping fails, keep unclipped
                if barrier_polygons is not None and hw_norm in barrier_types:
                    raise ValueError("Road barrier clipping failed")
                if hw_norm not in road_types:
                    continue
                buffered_polys.append(poly)
                if hw_norm in smoothing_types:
                    smoothing_polys.append(poly)
                    key = (hw_norm, line.normalize().wkb)
                    if key not in smoothing_corridor_keys:
                        smoothing_corridor_keys.add(key)
                        smoothing_corridors.append(
                            RoadTerrainCorridor(line, poly, width_mm, hw_norm)
                        )

    if not buffered_polys:
        return None, None

    if class_meshes_out is not None:
        from trimesh.util import concatenate

        from .street_selection import partition_classes

        regions = partition_classes(class_polygons, clip_box, priority_region)
        class_stats = {}
        if not regions:
            if processing_stats is not None:
                processing_stats.update(algorithm="road-classes-v1", classes={}, failed_polygon_count=0)
            return None, None
        for cls, region in regions.items():
            stats = {}
            meshes = _extrude_road_regions(
                [(region, road_height_mm)], hierarchical=True,
                embed_depth_mm=embed_depth_mm, z_offset=z_offset, processing_stats=stats,
            )
            if not meshes or stats.get("failed_polygon_count", 0):
                raise ValueError(f"Road class meshing failed: {cls}")
            mesh = concatenate(meshes)
            class_meshes_out[cls] = mesh
            class_stats[cls] = {**stats, "area_mm2": region.area, "height_mm": road_height_mm}
        if processing_stats is not None:
            processing_stats.update(algorithm="road-classes-v1", classes=class_stats,
                                    failed_polygon_count=0)
        return ops.unary_union(list(regions.values())), concatenate(list(class_meshes_out.values()))

    unioned = ops.unary_union(buffered_polys)
    # A geometric union may legally retain polygons which touch at only a point.
    # Slicers weld those coincident vertices and create edges shared by three or
    # more faces. A 0.01 mm morphological close is far below nozzle resolution,
    # but turns those contacts into a printable manifold region.
    topology_weld_mm = 0.01
    unioned = unioned.buffer(topology_weld_mm).buffer(-topology_weld_mm)
    unioned = unioned.intersection(clip_box)
    if priority_region is not None and not priority_region.is_empty:
        # Keep road material completely outside the highlighted route corridor. A
        # tiny clearance avoids coplanar preview fragments along the shared boundary.
        unioned = unioned.difference(priority_region.buffer(0.03)).buffer(0)
    if not unioned.is_valid:
        unioned, ok, explanation = repair_polygon(unioned)

    # Disjoint planar partitions preserve local/major road hierarchy without
    # coincident volumes at intersections.
    regions = [(unioned, road_height_mm)]
    if road_heights_mm:
        major = ops.unary_union(raised_polys).intersection(unioned)
        local = unioned.difference(major)
        regions = [(major, road_height_mm), (local, min(road_heights_mm.values()))]
    meshes = []
    try:
        meshes = _extrude_road_regions(
            regions, hierarchical=bool(road_heights_mm),
            embed_depth_mm=embed_depth_mm, z_offset=z_offset, processing_stats=processing_stats,
        )
    except Exception as exc:  # pragma: no cover - mesh library issues
        if processing_stats is not None:
            processing_stats["processing_error"] = str(exc)
        logging.warning("Failed creating road meshes: %s", exc)

    # try to combine meshes if available
    final_mesh = None
    if meshes:
        try:
            from trimesh.util import concatenate

            final_mesh = concatenate(meshes)
        except Exception:
            if processing_stats is not None:
                processing_stats["processing_error"] = "Road mesh concatenation failed"
            final_mesh = meshes[0]
        if smoothing_polys:
            final_mesh.metadata["terrain_smoothing_region"] = ops.unary_union(
                smoothing_polys
            ).intersection(clip_box)
            final_mesh.metadata["terrain_profile_corridors"] = tuple(smoothing_corridors)

    if debug:
        try:
            import matplotlib.pyplot as plt

            fig, ax = plt.subplots(figsize=(6, 8))
            # show roads centerlines and buffered polygons
            for poly in buffered_polys:
                if poly.is_empty:
                    continue
                x, y = poly.exterior.xy
                ax.fill(x, y, alpha=0.6, fc="black", ec="none")
            ax.set_aspect("equal", adjustable="box")
            fig.savefig("roads_buffered_debug.png", dpi=150)
            plt.close(fig)
        except Exception:
            pass

    return unioned, final_mesh
