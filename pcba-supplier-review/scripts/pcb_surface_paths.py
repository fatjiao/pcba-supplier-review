"""Construct reviewable PCB surface paths without replacing clearance or creepage rules."""

import heapq
import math

import shapely
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points
from shapely.prepared import prep


MAX_VISIBILITY_VERTICES = 96
MAX_WALL_PORTALS = 8


def path_vertices(surface, segment, search_mm):
    """Select a bounded subset of nearby ring vertices. Fewer vertices can miss a path."""
    candidates = set()
    xmin, ymin, xmax, ymax = segment.bounds
    for polygon in shapely.get_parts(surface):
        if polygon.geom_type != "Polygon":
            continue
        for ring in (polygon.exterior, *polygon.interiors):
            candidates.update((x, y) for x, y in ring.coords
                              if xmin - search_mm <= x <= xmax + search_mm
                              and ymin - search_mm <= y <= ymax + search_mm)
    return heapq.nsmallest(MAX_VISIBILITY_VERTICES, candidates,
                           key=lambda xy: (segment.distance(Point(xy)), xy))


def visible_surface_path(surface, start, end, search_mm):
    """Find a path among selected vertices whose segments all lie on the nominal surface."""
    start_xy, end_xy = tuple(start.coords[0]), tuple(end.coords[0])
    coverage = prep(surface)
    if not coverage.covers(start) or not coverage.covers(end):
        return None
    if start_xy == end_xy:
        return {"length_mm": 0.0, "xy_path_mm": [start_xy]}
    segment = LineString([start_xy, end_xy])
    if coverage.covers(segment):
        return {"length_mm": segment.length, "xy_path_mm": [start_xy, end_xy]}
    vertices = path_vertices(surface, segment, search_mm)
    points = [start_xy, end_xy, *(xy for xy in vertices if xy not in (start_xy, end_xy))]
    shortest = [math.inf] * len(points)
    previous = [None] * len(points)
    shortest[0] = 0.0
    pending = [(0.0, 0)]
    while pending:
        length, index = heapq.heappop(pending)
        if length != shortest[index]:
            continue
        if index == 1:
            path = [points[index]]
            while previous[index] is not None:
                index = previous[index]
                path.append(points[index])
            return {"length_mm": length, "xy_path_mm": path[::-1]}
        for other, xy in enumerate(points):
            new_length = length + math.dist(points[index], xy)
            if new_length < shortest[other] and coverage.covers(LineString([points[index], xy])):
                shortest[other] = new_length
                previous[other] = index
                heapq.heappush(pending, (new_length, other))
    return None


def same_face_path(surface, first, second, planar, search_mm):
    """Construct an independent upper witness from the limiting planar copper objects."""
    if planar is None:
        return {"status": "no_selected_copper"}
    a, b = (next(row for row in rows if (row.stream, row.index) == (anchor["stream"], anchor["index"]))
            for rows, anchor in ((first, planar["a"]), (second, planar["b"])))
    start_copper = a.polygon.intersection(surface)
    end_copper = b.polygon.intersection(surface)
    if start_copper.is_empty or end_copper.is_empty:
        return {"status": "no_witness_within_search"}
    start, end = nearest_points(start_copper, end_copper)
    route = visible_surface_path(surface, start, end, search_mm)
    if route is None:
        return {"status": "no_witness_within_search"}
    return {"status": "candidate", "method": "bounded_visibility_graph",
            "a": a.anchor(start), "b": b.anchor(end),
            "upper_bound_mm": route["length_mm"], "xy_path_mm": route["xy_path_mm"]}


def wall_portal_candidates(config, surface, outline_boundaries, openings, copper, tolerance):
    """Validate supplied insulating wall portals against the CAD boundary and evidence."""
    if not isinstance(config, dict):
        raise ValueError("path_witnesses.cross_face must be an object")
    thickness = config.get("wall_thickness_upper_mm")
    if type(thickness) not in (float, int) or not math.isfinite(thickness) or thickness <= 0:
        raise ValueError("wall_thickness_upper_mm must be a positive finite manufacturing upper bound")
    thickness_evidence = config.get("thickness_evidence")
    if not isinstance(thickness_evidence, str) or not thickness_evidence.strip():
        raise ValueError("A cross-face wall thickness requires manufacturing or measured evidence")
    portals = config.get("portals")
    if not isinstance(portals, list) or not 0 < len(portals) <= MAX_WALL_PORTALS:
        raise ValueError(f"Supply 1 to {MAX_WALL_PORTALS} confirmed cross-face portals per scope")
    boundaries = {"board_edge": outline_boundaries,
                  **{opening.id: opening.polygon.boundary for opening in openings}}
    validated = []
    for portal in portals:
        if not isinstance(portal, dict):
            raise ValueError("Each cross-face portal must be an object")
        boundary_id = portal.get("boundary_id")
        point = portal.get("xy_mm")
        evidence = portal.get("evidence")
        if (not isinstance(boundary_id, str) or boundary_id not in boundaries
                or portal.get("insulating_wall") is not True
                or not isinstance(evidence, str) or not evidence.strip()
                or not isinstance(point, list) or len(point) != 2
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in point)):
            raise ValueError("Each portal needs a modeled boundary_id, XY and confirmed insulating wall evidence")
        actual_boundary = boundaries[boundary_id].intersection(surface.boundary)
        requested = Point(point)
        if actual_boundary.is_empty or requested.distance(actual_boundary) > tolerance:
            raise ValueError(f"Cross-face portal is not on the exposed surface boundary {boundary_id}")
        _, snapped = nearest_points(requested, actual_boundary)
        if any(row.polygon.covers(snapped) for row in copper):
            raise ValueError(f"Cross-face portal on {boundary_id} touches modeled outer copper")
        validated.append({"boundary_id": boundary_id, "evidence": evidence,
                          "requested_xy_mm": point, "portal_xy_mm": list(snapped.coords[0])})
    return {"wall_thickness_upper_mm": float(thickness), "thickness_evidence": thickness_evidence,
            "portals": validated}


def copper_to_portal(surface, rows, portal, search_mm):
    """Use an endpoint on the nominal surface. A bounded search can yield no witness."""
    candidates = heapq.nsmallest(4, rows, key=lambda row: row.polygon.distance(portal))
    best = None
    for row in candidates:
        copper_on_surface = row.polygon.intersection(surface)
        if copper_on_surface.is_empty:
            continue
        start, _ = nearest_points(copper_on_surface, portal)
        route = visible_surface_path(surface, start, portal, search_mm)
        if route is not None and (best is None or route["length_mm"] < best["length_mm"]):
            best = {"anchor": row.anchor(start), **route}
    return best


def cross_face_paths(surface, first, second, config, search_mm):
    """Witnesses via selected walls on the nominal board; these never establish a global minimum."""
    results = []
    for portal in config["portals"]:
        point = Point(portal["portal_xy_mm"])
        first_side = copper_to_portal(surface, first, point, search_mm)
        second_side = copper_to_portal(surface, second, point, search_mm)
        if first_side is None or second_side is None:
            results.append({**portal, "status": "no_witness_within_search"})
            continue
        bound = first_side["length_mm"] + config["wall_thickness_upper_mm"] + second_side["length_mm"]
        results.append({**portal, "status": "candidate", "method": "two_faces_and_confirmed_wall",
                        "upper_bound_mm": bound, "a": first_side, "b": second_side})
    return {"wall_thickness_upper_mm": config["wall_thickness_upper_mm"],
            "thickness_evidence": config["thickness_evidence"], "portals": results}
