"""Find paths on the nominal polygonal PCB surface."""

import heapq
import math

import numpy as np
import shapely
from shapely.geometry import GeometryCollection, LineString, Point
from shapely.ops import nearest_points
from shapely.prepared import prep


MAX_VISIBILITY_VERTICES = 96
MAX_EXACT_VISIBILITY_VERTICES = 2000
MAX_WALL_PORTALS = 8
PATH_EPS_MM = 1e-9
WALL_SAMPLE_STEP_MM = 0.25
WALL_REFINEMENT_MM = 1e-6


def polygon_vertices(surface):
    """A bend in a shortest path needs a reflex vertex of the free surface.

    Include every vertex on multi-part surfaces so a route can also pass through
    a point contact between parts. GEOS validates each connecting segment.
    """
    polygons = [part for part in shapely.get_parts(surface) if part.geom_type == "Polygon"]
    vertices = set()
    for polygon in polygons:
        for hole, ring in enumerate((polygon.exterior, *polygon.interiors)):
            xy = list(ring.coords)[:-1]
            if len(polygons) > 1:
                vertices.update(xy)
                continue
            free_side = 1 if ring.is_ccw != bool(hole) else -1
            for index, (x, y) in enumerate(xy):
                ax, ay = xy[index - 1]
                bx, by = xy[(index + 1) % len(xy)]
                turn = (x - ax) * (by - y) - (y - ay) * (bx - x)
                if free_side * turn < 0:
                    vertices.add((x, y))
    return sorted(vertices)


def path_vertices(surface, segment, search_mm, *, vertices=None):
    """Select a small initial graph for obtaining a feasible upper bound."""
    xmin, ymin, xmax, ymax = segment.bounds
    nearby = [xy for xy in (polygon_vertices(surface) if vertices is None else vertices)
              if xmin - search_mm <= xy[0] <= xmax + search_mm
              and ymin - search_mm <= xy[1] <= ymax + search_mm]
    if len(nearby) <= MAX_VISIBILITY_VERTICES:
        return nearby
    distances = shapely.distance(segment, shapely.points(nearby))
    return [nearby[index] for index in np.argsort(distances, kind="stable")[:MAX_VISIBILITY_VERTICES]]


def path_result(length, xy_path, *, exact, lower, method):
    result = {"status": "candidate", "length_mm": length, "xy_path_mm": xy_path,
              "is_exact_on_modeled_polygon": exact, "lower_bound_mm": lower,
              "upper_bound_mm": length, "method": method}
    if exact:
        result["exact_shortest_mm"] = length
    return result


def shortest_graph_path(surface, points, upper, rounded_portal=None, *, vertex_index=None, cache=None):
    """Run Dijkstra over all visible edges among the supplied coordinates."""
    coordinates = np.asarray(points)
    remaining = np.linalg.norm(coordinates - coordinates[1], axis=1)
    shortest = np.full(len(points), np.inf)
    previous = [None] * len(points)
    shortest[0] = 0.0
    pending = [(0.0, 0)]
    vertex_ids = None if vertex_index is None else np.array([-1, -1, *(vertex_index[xy] for xy in points[2:])])
    while pending:
        length, index = heapq.heappop(pending)
        if length != shortest[index]:
            continue
        if index == 1:
            path = [points[index]]
            while previous[index] is not None:
                index = previous[index]
                path.append(points[index])
            return float(length), path[::-1]
        next_lengths = length + np.linalg.norm(coordinates - coordinates[index], axis=1)
        possible = np.flatnonzero((next_lengths < shortest) & (next_lengths + remaining <= upper))
        if not len(possible):
            continue
        visible = np.full(len(possible), -1, dtype=np.int8)
        if cache is not None and index >= 2:
            fixed = possible >= 2
            visible[fixed] = cache[vertex_ids[index], vertex_ids[possible[fixed]]]
        unknown = visible < 0
        targets = possible[unknown]
        if len(targets):
            lines = shapely.linestrings(np.stack((np.broadcast_to(coordinates[index], (len(targets), 2)),
                                                  coordinates[targets]), axis=1))
            covered = shapely.covers(surface, lines)
            if rounded_portal is not None and targets[0] == 1 and not covered[0]:
                covered[0] = portal_roundoff_only(surface, lines[0], rounded_portal)
            visible[unknown] = covered
            if cache is not None and index >= 2:
                fixed = targets >= 2
                source, destinations = vertex_ids[index], vertex_ids[targets[fixed]]
                cache[source, destinations] = cache[destinations, source] = covered[fixed]
        for other in possible[visible == 1]:
            shortest[other] = next_lengths[other]
            previous[other] = index
            heapq.heappush(pending, (next_lengths[other], other))
    return None


def portal_roundoff_only(surface, line, portal):
    """An interpolated coordinate on a sloped wall can round off its boundary."""
    outside = line.difference(surface)
    return outside.is_empty or portal.buffer(PATH_EPS_MM).covers(outside)


class SurfaceVisibility:
    def __init__(self, surface):
        self.surface = surface
        self.coverage = prep(surface)
        self.vertices = None
        self.vertex_index = None
        self.edge_cache = None

    def path(self, start, end, search_mm, *, rounded_portal=False):
        surface = self.surface
        if not self.coverage.covers(start):
            return {"status": "endpoint_off_surface"}
        end_covered = self.coverage.covers(end)
        if not end_covered and (not rounded_portal or end.distance(surface) > PATH_EPS_MM):
            return {"status": "endpoint_off_surface"}
        start_xy, end_xy = tuple(start.coords[0]), tuple(end.coords[0])
        if start_xy == end_xy:
            return path_result(0.0, [start_xy], exact=True, lower=0.0, method="straight_segment")
        segment = LineString([start_xy, end_xy])
        direct = segment.length
        if self.coverage.covers(segment):
            return path_result(direct, [start_xy, end_xy], exact=True, lower=direct, method="straight_segment")
        if rounded_portal and portal_roundoff_only(surface, segment, end):
            return path_result(direct, [start_xy, end_xy], exact=False, lower=direct,
                               method="straight_segment_with_portal_roundoff")

        if self.vertices is None:
            self.vertices = polygon_vertices(surface)
            if len(self.vertices) <= MAX_EXACT_VISIBILITY_VERTICES:
                self.vertex_index = {xy: index for index, xy in enumerate(self.vertices)}
                self.edge_cache = np.full((len(self.vertices), len(self.vertices)), -1, dtype=np.int8)
        vertices = [xy for xy in self.vertices if xy not in (start_xy, end_xy)]
        portal = end if rounded_portal else None

        def solve(candidates, upper=math.inf):
            return shortest_graph_path(surface, [start_xy, end_xy, *candidates], upper, portal,
                                       vertex_index=self.vertex_index, cache=self.edge_cache)

        seed_vertices = path_vertices(surface, segment, search_mm, vertices=vertices)
        if len(seed_vertices) == len(vertices) and len(vertices) <= MAX_EXACT_VISIBILITY_VERTICES:
            exact_route = solve(vertices)
            return self.graph_result(exact_route, direct, portal)
        witness = solve(seed_vertices)
        travel_lower = {xy: math.dist(start_xy, xy) + math.dist(xy, end_xy) for xy in vertices}
        if witness is None and len(vertices) > MAX_EXACT_VISIBILITY_VERTICES:
            witness = solve(heapq.nsmallest(MAX_EXACT_VISIBILITY_VERTICES, vertices, key=travel_lower.get))
        upper = witness[0] + PATH_EPS_MM if witness is not None else math.inf
        complete = [xy for xy in vertices if travel_lower[xy] <= upper]
        if len(complete) > MAX_EXACT_VISIBILITY_VERTICES:
            if witness is None:
                return {"status": "search_limit", "is_exact_on_modeled_polygon": False,
                        "lower_bound_mm": direct}
            return path_result(*witness, exact=False, lower=direct, method="bounded_visibility_graph")

        # Any route no longer than the witness stays in this ellipse by the
        # triangle inequality. Its bends are in the complete visibility graph.
        exact_route = solve(complete, upper)
        if exact_route is None and witness is not None:
            return path_result(*witness, exact=False, lower=direct, method="bounded_visibility_graph")
        return self.graph_result(exact_route, direct, portal)

    def graph_result(self, route, direct, portal):
        if route is None:
            return {"status": "no_path", "is_exact_on_modeled_polygon": False}
        length, path = route
        if portal is not None and not self.coverage.covers(LineString(path)):
            return path_result(length, path, exact=False, lower=direct,
                               method="visibility_graph_with_portal_roundoff")
        return path_result(length, path, exact=True, lower=length, method="complete_visibility_graph")


def visible_surface_path(surface, start, end, search_mm, *, include_failure=False):
    """Find a point path, retaining the historical None return for failures by default."""
    result = SurfaceVisibility(surface).path(start, end, search_mm)
    return result if include_failure or result["status"] == "candidate" else None


def same_face_path(surface, first, second, planar, search_mm):
    """Bound a copper-to-copper path using the planar limiting pair as the witness."""
    if planar is None:
        return {"status": "no_selected_copper"}
    a, b = (next(row for row in rows if (row.stream, row.index) == (anchor["stream"], anchor["index"]))
            for rows, anchor in ((first, planar["a"]), (second, planar["b"])))
    start_copper = a.polygon.intersection(surface)
    end_copper = b.polygon.intersection(surface)
    if start_copper.is_empty or end_copper.is_empty:
        return {"status": "no_witness_within_search"}

    visibility = SurfaceVisibility(surface)
    witness = None
    all_disconnected = True
    for first_part in shapely.get_parts(start_copper):
        for second_part in shapely.get_parts(end_copper):
            start, end = nearest_points(first_part, second_part)
            route = visibility.path(start, end, search_mm)
            all_disconnected &= route["status"] == "no_path"
            if route["status"] == "candidate" and (witness is None or route["length_mm"] < witness[0]["length_mm"]):
                witness = route, start, end
    lower = planar["mm"] if "mm" in planar else a.polygon.distance(b.polygon)
    if witness is None:
        return {"status": "no_path" if all_disconnected else "no_witness_within_search",
                "scope": "planar_limiting_pair", "lower_bound_mm": lower, "is_exact_on_modeled_polygon": False}
    route, start, end = witness
    point_pair = (len(first) == len(second) == 1 and start_copper.geom_type == end_copper.geom_type == "Point")
    length = route["length_mm"]
    exact = (route["is_exact_on_modeled_polygon"] and point_pair) or length == lower
    result = {"status": "candidate", "method": route["method"], "a": a.anchor(start), "b": b.anchor(end),
              "lower_bound_mm": length if exact else lower, "upper_bound_mm": length,
              "is_exact_on_modeled_polygon": exact, "xy_path_mm": route["xy_path_mm"],
              "endpoint_route": route,
              "bound_basis": "The planar distance over all selected copper bounds the path below. The path "
                             "between the reported anchors on the planar limiting pair bounds it above."}
    if exact:
        result["exact_shortest_mm"] = length
        if point_pair:
            result["bound_basis"] = "Shortest path between the two fixed points on the nominal polygon."
    return result


def line_parts(geometry):
    if geometry.geom_type == "LineString" or geometry.geom_type == "LinearRing":
        if geometry.length:
            yield geometry
    elif hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from line_parts(part)


def wall_portal_candidates(config, surface, outline_boundaries, openings, copper, tolerance,
                           *, automatic_openings=None):
    """Check manufacturing evidence and resolve manual portals and automatic wall segments."""
    if not isinstance(config, dict):
        raise ValueError("path_witnesses.cross_face must be an object")
    thickness = config.get("wall_thickness_upper_mm")
    if type(thickness) not in (float, int) or not math.isfinite(thickness) or thickness <= 0:
        raise ValueError("wall_thickness_upper_mm must be a positive finite manufacturing upper bound")
    thickness_evidence = config.get("thickness_evidence")
    if not isinstance(thickness_evidence, str) or not thickness_evidence.strip():
        raise ValueError("A cross-face wall thickness requires manufacturing or measured evidence")
    if "auto_boundary_search" in config and type(config["auto_boundary_search"]) is not bool:
        raise ValueError("auto_boundary_search must be a boolean")
    portals = config.get("portals", [])
    auto = config.get("auto_boundary_search", isinstance(portals, list) and not portals)
    if not isinstance(portals, list) or len(portals) > MAX_WALL_PORTALS or (not auto and not portals):
        raise ValueError(f"Supply 1 to {MAX_WALL_PORTALS} confirmed cross-face portals per scope or enable automatic search")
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
    result = {"wall_thickness_upper_mm": float(thickness), "thickness_evidence": thickness_evidence,
              "portals": validated}
    if auto:
        allowed = config.get("allowed_boundaries")
        if (not isinstance(allowed, list) or not allowed or any(not isinstance(item, str) for item in allowed)
                or len(set(allowed)) != len(allowed)):
            raise ValueError("Automatic cross-face search requires allowed_boundaries listing confirmed insulating walls")
        eligible = {"board_edge", *(item.id for item in (openings if automatic_openings is None else automatic_openings))}
        evidence_by_id = config.get("boundary_evidence", {})
        if (not isinstance(evidence_by_id, dict) or set(evidence_by_id) - set(allowed)
                or any(not isinstance(value, str) or not value.strip() for value in evidence_by_id.values())):
            raise ValueError("boundary_evidence must supply nonempty evidence for listed allowed_boundaries")
        outer_copper = [row.polygon for row in copper]
        tree = shapely.STRtree(outer_copper)
        walls = {}
        for boundary_id in allowed:
            if boundary_id not in eligible or boundary_id not in boundaries:
                raise ValueError(f"Automatic cross-face boundary {boundary_id} is not an eligible modeled insulating wall")
            exposed = boundaries[boundary_id].intersection(surface.boundary)
            touching = tree.query(exposed, predicate="intersects")
            obstruction = shapely.union_all([outer_copper[index] for index in touching])
            insulating = exposed.difference(obstruction)
            segments = [LineString([a, b]) for part in line_parts(insulating)
                        for a, b in zip(part.coords, list(part.coords)[1:]) if a != b]
            walls[boundary_id] = {"segments": segments, "obstruction": obstruction,
                                  "evidence": evidence_by_id.get(boundary_id, thickness_evidence)}
        result["automatic_walls"] = walls
    return result


def prepare_copper(surface, rows):
    return [(row, part) for row in rows for part in shapely.get_parts(row.polygon.intersection(surface))
            if not part.is_empty]


def copper_to_portal(surface, rows, portal, search_mm, *, visibility=None, prepared_copper=None):
    """Evaluate reachable nearest anchors, pruning by each object's planar distance."""
    visibility = visibility or SurfaceVisibility(surface)
    clipped = prepare_copper(surface, rows) if prepared_copper is None else prepared_copper
    if not clipped:
        return None
    distances = shapely.distance([part for _, part in clipped], portal)
    best = None
    for index in np.argsort(distances, kind="stable"):
        if best is not None and distances[index] >= best["length_mm"]:
            break
        row, part = clipped[index]
        start, _ = nearest_points(part, portal)
        route = visibility.path(start, portal, search_mm, rounded_portal=True)
        if route["status"] == "candidate" and (best is None or route["length_mm"] < best["length_mm"]):
            best = {"anchor": row.anchor(start), **route}
    return best


def portal_path(portal, first_side, second_side, thickness, first_is_bottom, method):
    if first_side is None or second_side is None:
        return {**portal, "status": "no_witness_within_search"}
    top, bottom = (second_side, first_side) if first_is_bottom else (first_side, second_side)
    total = top["length_mm"] + thickness + bottom["length_mm"]
    return {**portal, "status": "candidate", "method": method, "upper_bound_mm": total,
            "a": first_side, "b": second_side, "top_path_mm": top["length_mm"],
            "wall_thickness_mm": thickness, "bottom_path_mm": bottom["length_mm"], "total_mm": total,
            "top_xy_path_mm": top["xy_path_mm"], "bottom_xy_path_mm": bottom["xy_path_mm"][::-1]}


def refined_wall_points(evaluate, length):
    """Sample the full segment and refine each sampled local basin."""
    count = max(8, min(128, math.ceil(length / WALL_SAMPLE_STEP_MM)))
    positions = np.linspace(0, length, count + 1)
    values = [evaluate(position) for position in positions]
    best = min(values, key=lambda value: value[0])
    ratio = (math.sqrt(5) - 1) / 2
    for index, value in enumerate(values):
        left_index, right_index = max(0, index - 1), min(count, index + 1)
        neighbors = values[left_index][0], values[right_index][0]
        if not math.isfinite(value[0]) or value[0] > min(neighbors) or value[0] == max(neighbors):
            continue
        lo, hi = positions[left_index], positions[right_index]
        p, q = hi - ratio * (hi - lo), lo + ratio * (hi - lo)
        fp, fq = evaluate(p), evaluate(q)
        while hi - lo > WALL_REFINEMENT_MM:
            best = min(best, fp, fq, key=lambda candidate: candidate[0])
            if fp[0] <= fq[0]:
                hi, q, fq = q, p, fp
                p = hi - ratio * (hi - lo)
                fp = evaluate(p)
            else:
                lo, p, fp = p, q, fq
                q = lo + ratio * (hi - lo)
                fq = evaluate(q)
        best = min(best, fp, fq, key=lambda candidate: candidate[0])
    return best[1]


def automatic_wall_paths(walls, clipped, evaluate, thickness):
    """Search all eligible insulating segments, with planar lower bounds for pruning."""
    if not all(clipped):
        return {"status": "no_selected_copper", "boundaries": []}
    copper = [GeometryCollection([part for _, part in side]) for side in clipped]
    planar = copper[0].distance(copper[1]) + thickness
    results = []
    for boundary_id, wall in walls.items():
        segments = wall["segments"]
        if not segments:
            results.append({"boundary_id": boundary_id, "status": "no_exposed_insulating_segment"})
            continue
        bounds = np.maximum(planar, shapely.distance(copper[0], segments)
                            + shapely.distance(copper[1], segments) + thickness)
        best = None
        for index in np.argsort(bounds, kind="stable"):
            if best is not None and bounds[index] >= best["total_mm"]:
                break
            segment = segments[index]

            def at(position):
                point = segment.interpolate(position)
                if wall["obstruction"].covers(point):
                    return math.inf, None
                portal = {"boundary_id": boundary_id, "evidence": wall["evidence"],
                          "portal_xy_mm": list(point.coords[0])}
                result = evaluate(portal, "automatic_insulating_boundary_search")
                return result.get("total_mm", math.inf), result

            candidate = refined_wall_points(at, segment.length)
            if candidate is not None and candidate["status"] == "candidate":
                if best is None or candidate["total_mm"] < best["total_mm"]:
                    best = candidate
        lower = float(min(bounds))
        if best is None:
            best = {"boundary_id": boundary_id, "status": "no_witness_within_search"}
        results.append({**best, "modeled_objective_lower_bound_mm": lower, "segment_count": len(segments)})
    best = min((row for row in results if row["status"] == "candidate"),
               key=lambda row: row["total_mm"], default=None)
    summary = {"status": "candidate" if best else "no_witness_within_search", "boundaries": results,
               "sampling_max_intervals_per_segment": 128, "local_refinement_mm": WALL_REFINEMENT_MM,
               "portal_coordinate_roundoff_mm": PATH_EPS_MM,
               "bound_basis": "The objective uses the nominated wall thickness upper bound. The sampled and "
                              "locally refined path is an upper witness. The planar segment bounds are lower "
                              "bounds for that modeled objective."}
    if best is not None:
        lower = min(row["modeled_objective_lower_bound_mm"] for row in results
                    if "modeled_objective_lower_bound_mm" in row)
        summary.update({"best": best, "modeled_objective_lower_bound_mm": lower,
                        "is_exact_on_modeled_objective": best["total_mm"] == lower})
    return summary


def cross_face_paths(surface, first, second, config, search_mm):
    """Construct single-wall paths for manual and automatically selected portals."""
    visibility = SurfaceVisibility(surface)
    clipped = prepare_copper(surface, first), prepare_copper(surface, second)
    thickness = config["wall_thickness_upper_mm"]
    first_is_bottom = bool(first and first[0].layer == "bottom")

    def evaluate(portal, method):
        point = Point(portal["portal_xy_mm"])
        a, b = (copper_to_portal(surface, rows, point, search_mm, visibility=visibility, prepared_copper=side)
                for rows, side in zip((first, second), clipped))
        return portal_path(portal, a, b, thickness, first_is_bottom, method)

    result = {"wall_thickness_upper_mm": thickness, "thickness_evidence": config["thickness_evidence"],
              "portals": [evaluate(portal, "two_faces_and_confirmed_wall") for portal in config["portals"]]}
    if "automatic_walls" in config:
        result["automatic_boundary_search"] = automatic_wall_paths(config["automatic_walls"], clipped, evaluate, thickness)
    return result
