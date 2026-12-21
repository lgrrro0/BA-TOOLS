# -*- coding: utf-8 -*-
"""Thickened slabs for Auto Dimensions (BA Tools).

Thickened slabs are Structural Framing families whose name contains
"Thickened Slab". They are dimensioned from their core: the flat bottom
between the tapers.

Core, across the slab:
1. The closest grid parallel to the slab, within the search radius.
2. Without one, the closest grid at 30 degrees or less from the slab is the
   main grid, and the dimension starts at its intersection with the grid most
   perpendicular to it.
3. A parallel grid more than 5 ft away gives way to an intersection at less
   than half its distance: the grid that runs by the slab is the one to use.
A reference inside the core gives edge, grid, edge and the overall width. One
outside gives the distance to the center of the core. Thickened Slab - Edge has
no center reference: its center comes from Width and y Offset Value, with a
helper line.

Ends, along the slab: the same search, for the direction of the end face.
- An end that continues in another thickened slab parallel to this one is not
  dimensioned.
- Slabs shorter than the minimum length get only the core dimension.

Grids: straight grids, curved grids and the segments of multi segment grids.
- Curved grids are parallel where their tangent is parallel to the face being
  measured, next to the slab. Intersections are taken on the real arc.
- A segment only counts along its own extent, never along its extension.
- Both grids must really cross at the intersection used.
"""
import math

import Autodesk.Revit.DB as DB

import ba_autodim as AD
import ba_autodim_common as C
from ba_autodim_common import dot, cross, sub, add, mul, perp, line_angle, length

PARALLEL_DEG = 1.0          # two thickened slabs closer than this are parallel
JOIN_GAP_FT = 0.25          # gap allowed between two slabs that continue each other
CROSS_TOL_FT = 0.05         # tolerance at the ends of a grid when it crosses another
SIDE_SHARE = 0.10           # an edge shorter than this part of the core is a notch
VALUE_TOL_FT = 1.0 / 192.0  # 1/16" between the value and the geometry
FLAT_Z = -0.9998            # bottom faces sloped more than about 1 degree are not a core
PARALLEL_KEEP_FT = 5.0      # a parallel grid this close is always used
PARALLEL_RATIO = 2.0        # farther: only if the intersection is not this many times closer
SIDE_TOL_FT = 1.0 / 96.0    # 1/8" between the family parameters and the geometry
MAX_STEPS = 12


# ================================================================ grid geometry

def mark_segments(grids):
    """Sets gi.parent: the multi segment grid a segment belongs to, or None."""
    fn = (getattr(DB.MultiSegmentGrid, 'GetMultiSegementGridId', None) or
          getattr(DB.MultiSegmentGrid, 'GetMultiSegmentGridId', None))
    for g in grids:
        g.parent = None
        if fn is None:
            continue
        try:
            i = fn(g.elem)
            if i is not None and i != DB.ElementId.InvalidElementId:
                g.parent = C.eid(i)
        except Exception:
            pass


def _on_arc(g, q, tol=0.0):
    a = math.atan2(q[1] - g.c[1], q[0] - g.c[0])
    if AD._angle_between(a, g.a0, g.a1):
        return True
    return tol > 0 and min(length(sub(q, g.e0)), length(sub(q, g.e1))) <= tol


def closest_on_grid(g, p):
    """Point of the grid (within its extent) closest to p."""
    if g.kind == 'line':
        t = min(max(dot(sub(p, g.p), g.d), g.t0), g.t1)
        return add(g.p, mul(g.d, t))
    r = C.unit(sub(p, g.c))
    if r is not None:
        q = add(g.c, mul(r, g.r))
        if _on_arc(g, q):
            return q
    return min((g.e0, g.e1), key=lambda e: length(sub(e, p)))


def tangent_at(g, q):
    if g.kind == 'line':
        return g.d
    return perp(C.unit(sub(q, g.c)) or (1.0, 0.0))


def point_on_segment(p, a, b):
    d = sub(b, a)
    l2 = dot(d, d)
    if l2 < 1e-12:
        return a
    return add(a, mul(d, min(1.0, max(0.0, dot(sub(p, a), d) / l2))))


def nearest(g, a, b):
    """(distance, point on the grid) between the grid and the segment a-b."""
    if g.kind == 'line' and a != b:
        x = C.intersect_lines(g.p, g.d, a, C.unit(sub(b, a)))
        if x is not None:
            t = dot(sub(x, g.p), g.d)
            if g.t0 <= t <= g.t1 and length(sub(point_on_segment(x, a, b), x)) < 1e-6:
                return 0.0, x
    best = None
    steps = 1 if a == b else (24 if g.kind == 'arc' else 1)
    tries = [add(a, mul(sub(b, a), float(i) / steps)) for i in range(steps + 1)]
    tries += [point_on_segment(g.e0, a, b), point_on_segment(g.e1, a, b)]
    for p in tries:
        q = closest_on_grid(g, p)
        d = length(sub(point_on_segment(q, a, b), q))
        if best is None or d < best[0]:
            best = (d, q)
    return best


def crossings(g, h):
    """Points where two grids really cross, within the extent of both."""
    pts = []
    if g.kind == 'line' and h.kind == 'line':
        x = C.intersect_lines(g.p, g.d, h.p, h.d)
        pts = [x] if x is not None else []
    elif g.kind == 'arc' and h.kind == 'arc':
        v = sub(h.c, g.c)
        d = length(v)
        if 1e-9 < d <= g.r + h.r and d >= abs(g.r - h.r):
            k = (g.r ** 2 - h.r ** 2 + d * d) / (2.0 * d)
            w = math.sqrt(max(0.0, g.r ** 2 - k * k))
            u = C.unit(v)
            base = add(g.c, mul(u, k))
            pts = [add(base, mul(perp(u), w)), add(base, mul(perp(u), -w))]
    else:
        ln, ar = (g, h) if g.kind == 'line' else (h, g)
        t = dot(sub(ar.c, ln.p), ln.d)
        foot = add(ln.p, mul(ln.d, t))
        off = length(sub(foot, ar.c))
        if off <= ar.r:
            w = math.sqrt(max(0.0, ar.r ** 2 - off ** 2))
            pts = [add(foot, mul(ln.d, w)), add(foot, mul(ln.d, -w))]
    out = []
    for x in pts:
        ok = True
        for k in (g, h):
            if k.kind == 'line':
                t = dot(sub(x, k.p), k.d)
                ok = ok and k.t0 - CROSS_TOL_FT <= t <= k.t1 + CROSS_TOL_FT
            else:
                ok = ok and _on_arc(k, x, CROSS_TOL_FT)
        if ok:
            out.append(x)
    return out


# ================================================================= grid choice

def find_datum(grids, a, b, face, settings):
    """Datum to measure, perpendicular to the direction `face`, the part a-b
    of a slab (its core axis, or the width of one end). None without usable
    grids."""
    radius = settings['search_radius_m'] * 1000.0 / C.MM_PER_FT
    exact = settings['exact_deg']
    m = perp(face)
    mid = mul(add(a, b), 0.5)
    f0, f1 = sorted((dot(a, face), dot(b, face)))
    near = []
    for g in grids:
        d, q = nearest(g, a, b)
        if d <= radius:
            near.append((d, q, g))

    # 1. the closest parallel grid
    best = None
    for d, q, g in near:
        if g.kind == 'line':
            if line_angle(g.d, face) > exact:
                continue
            if getattr(g, 'parent', None) is not None:
                e0, e1 = sorted((dot(g.e0, face), dot(g.e1, face)))
                if min(e1, f1) < max(e0, f0) - CROSS_TOL_FT:
                    continue      # only its extension runs along the slab
            cand = AD.Datum(dot(g.p, m), [g], ref=g.reference(), how='parallel grid')
        else:
            cand = None
            for sign in (1.0, -1.0):
                x = add(g.c, mul(m, sign * g.r))
                if not _on_arc(g, x) or not f0 - 1e-6 <= dot(x, face) <= f1 + 1e-6:
                    continue
                c = AD.Datum(dot(x, m), [g], x=x, how='parallel curved grid')
                if cand is None or abs(c.s - dot(mid, m)) < abs(cand.s - dot(mid, m)):
                    cand = c
            if cand is None:
                continue
        off = abs(cand.s - dot(mid, m))
        if off <= radius and (best is None or off < best[0]):
            best = (off, cand)
    if best is not None and best[0] <= PARALLEL_KEEP_FT:
        return best[1]

    # 2. intersection of the closest grid at 30 degrees or less with the grid
    #    most perpendicular to it
    mains = [(d, g) for d, q, g in near
             if line_angle(tangent_at(g, q), face) <= settings['thick_main_deg']]
    mains.sort(key=lambda r: r[0])
    for d, main in mains:
        pick = None
        for g in grids:
            if g is main or g.name == main.name:
                continue
            if getattr(g, 'parent', None) is not None and g.parent == getattr(main, 'parent', None):
                continue
            for x in crossings(main, g):
                dist = length(sub(point_on_segment(x, a, b), x))
                if dist > radius:
                    continue
                ang = line_angle(tangent_at(main, x), tangent_at(g, x))
                if ang < settings['min_grid_angle_deg']:
                    continue
                key = (round(90.0 - ang), dist)
                if pick is None or key < pick[0]:
                    pick = (key, x, g)
        if pick is not None:
            found = AD.Datum(dot(pick[1], m), [main, pick[2]], x=pick[1], how='intersection')
            if best is None or abs(found.s - dot(mid, m)) * PARALLEL_RATIO < best[0]:
                return found
            break
    return best[1] if best is not None else None


# ======================================================================== core

class Core(object):
    """Flat bottom of a thickened slab. lo, hi: (reference or None, s) of its
    sides, s along perp(e1). start, end: the same for its ends, along e1."""

    def __init__(self, lo, hi, start, end):
        self.lo, self.hi, self.start, self.end = lo, hi, start, end
        self.center = None      # (reference or None, s), set by prepare

    @property
    def long(self):
        return self.end[1] - self.start[1]


def core_from_edges(edges, e1, exact_cos):
    """edges: [(p, q, reference)] of the bottom faces, 2D."""
    if not edges:
        return None
    e2 = perp(e1)
    pts = [p for e in edges for p in e[:2]]
    s0, s1 = min(dot(p, e1) for p in pts), max(dot(p, e1) for p in pts)
    along, ends = [], []
    for p, q, ref in edges:
        d = C.unit(sub(q, p))
        if d is None:
            continue
        mid, l = mul(add(p, q), 0.5), length(sub(q, p))
        if abs(dot(d, e1)) >= exact_cos:
            along.append((dot(mid, e2), l, ref))
        elif abs(dot(d, e2)) >= exact_cos:
            ends.append((dot(mid, e1), l, ref))

    def at(items, s):
        hit = [i for i in items if abs(i[0] - s) < 2e-3 and i[2] is not None]
        return (max(hit, key=lambda i: i[1])[2] if hit else None, s)

    sides = [s for s, _, _ in along
             if sum(i[1] for i in along if abs(i[0] - s) < 2e-3) >= SIDE_SHARE * (s1 - s0)]
    if not sides:
        return None               # no straight side (a single one: the other is curved)
    return Core(at(along, min(sides)), at(along, max(sides)), at(ends, s0), at(ends, s1))


def usable(doc, ref):
    """The reference, or None for an edge cut by a joined element: Revit
    accepts those but measures to another point."""
    try:
        return None if 'CUT_EDGE' in ref.ConvertToStableRepresentation(doc) else ref
    except Exception:
        return None


def read_core(doc, view, frame, ei, exact_cos):
    edges = []

    def walk(solid, xf, swap):
        for f in solid.Faces:
            if not isinstance(f, DB.PlanarFace) or xf.OfVector(f.FaceNormal).Z > FLAT_Z:
                continue
            for loop in f.EdgeLoops:
                for e in loop:
                    crv = e.AsCurve()
                    p = frame.to2d(xf.OfPoint(crv.GetEndPoint(0)))
                    q = frame.to2d(xf.OfPoint(crv.GetEndPoint(1)))
                    if not isinstance(crv, DB.Line):
                        edges.extend([(p, p, None), (q, q, None)])   # only for the extents
                        continue
                    ref = e.Reference
                    if ref is not None and swap:
                        ref = AD._symbol_to_instance_ref(doc, ref, ei.elem)
                    edges.append((p, q, usable(doc, ref)))

    for item in AD._geometry(ei.elem, view) or []:
        if isinstance(item, DB.Solid) and item.Faces.Size > 0:
            walk(item, DB.Transform.Identity, False)
        elif isinstance(item, DB.GeometryInstance):
            for s in item.GetSymbolGeometry() or []:
                if isinstance(s, DB.Solid) and s.Faces.Size > 0:
                    walk(s, item.Transform, True)
    return core_from_edges(edges, ei.e1, exact_cos)


def edge_center(line_s, lo_s, hi_s, offset, width):
    """Center of the core of a Thickened Slab - Edge. The family draws its core
    from `offset` to `offset + width` on one side of the location line; the far
    side is the one with the taper, which joined elements do not cut. None when
    the geometry does not match."""
    far = offset + width
    if abs(hi_s - (line_s + far)) <= SIDE_TOL_FT:
        return line_s + offset + width / 2.0
    if abs(lo_s - (line_s - far)) <= SIDE_TOL_FT:
        return line_s - offset - width / 2.0
    return None


def center_of(ei):
    """(reference or None, s) of the center of the core. Families with a center
    plane give its reference; the others get a helper line. When joined
    elements cut the core, the center is the one of the uncut core."""
    c = ei.core
    mid = (c.lo[1] + c.hi[1]) / 2.0
    try:
        width = ei.elem.LookupParameter('Width').AsDouble()
    except Exception:
        return None, mid
    try:
        refs = ei.elem.GetReferences(DB.FamilyInstanceReferenceType.CenterFrontBack)
        if refs and refs.Count > 0:
            if abs(c.hi[1] - c.lo[1] - width) <= SIDE_TOL_FT:
                return refs[0], mid
            return None, mid
        offset = ei.elem.LookupParameter('y Offset Value').AsDouble()
        s = edge_center(dot(ei.loc[0], perp(ei.e1)), c.lo[1], c.hi[1], offset, width)
        if s is not None:
            return None, s
    except Exception:
        pass
    return None, mid


def prepare(doc, view, frame, elements, settings):
    """Reads the core of every thickened slab, before dimensioning them."""
    exact_cos = math.cos(math.radians(settings['exact_deg']))
    for ei in elements:
        ei.core = read_core(doc, view, frame, ei, exact_cos)
        if ei.core is not None:
            ei.core.center = center_of(ei)


def continues(ei, which, others):
    """The parallel thickened slab that goes on from this end, or None."""
    e1, e2 = ei.e1, perp(ei.e1)
    c = ei.core
    s_end = (c.start if which == 'start' else c.end)[1]
    out = -1.0 if which == 'start' else 1.0
    own0, own1 = c.lo[1], c.hi[1]
    if own1 - own0 < JOIN_GAP_FT:         # only one straight side
        own0, own1 = ei.span(e2)
    for o in others:
        if o is ei or not o.hull or line_angle(o.e1, e1) > PARALLEL_DEG:
            continue
        t0, t1 = o.span(e2)
        if min(t1, own1) - max(t0, own0) <= JOIN_GAP_FT / 2.0:
            continue
        s0, s1 = o.span(e1)
        near_s, far_s = (s0, s1) if out > 0 else (s1, s0)
        if (near_s - s_end) * out <= JOIN_GAP_FT and (far_s - s_end) * out > JOIN_GAP_FT:
            return o
    return None


# ==================================================================== creation

def _place(b, m, s_lo, s_hi, anchor, side, row_mm):
    """Position of the dimension line, clear of other dimensions. Thickened
    slabs meet each other everywhere, so they do not push dimensions away."""
    half = C.paper_to_ft(b.S['zone_half_mm'], b.scale)
    step = C.paper_to_ft(b.S['collision_step_mm'], b.scale)
    t = t0 = anchor + side * C.paper_to_ft(row_mm, b.scale)
    for _ in range(MAX_STEPS):
        if not b.zones.overlaps(m, s_lo, s_hi, t - half, t + half):
            break
        t += side * step
    return t, (t - t0) * side / b.k


def _ref(b, side_ref, m, t, aux):
    """Reference of a side of the core; a helper line at t if it has none."""
    if side_ref[0] is not None:
        return side_ref
    dc = b.aux_line(add(mul(m, side_ref[1]), mul(perp(m), t)), m)
    aux.append(C.eid(dc.Id))
    return dc.GeometryCurve.Reference, side_ref[1]


def _make(b, ei, m, datum, sides, anchor, side, row_mm, key, label, t_ref):
    """One dimension through the datum (None: only the sides). Returns
    ((status, text), extra_mm)."""
    s_vals = [r[1] for r in sides] + ([datum.s] if datum is not None else [])
    t, extra = _place(b, m, min(s_vals), max(s_vals), anchor, side, row_mm)
    aux = []
    refs = [_ref(b, r, m, t_ref, aux) for r in sides]
    if datum is not None:
        refs.append((b.datum_ref(datum, m, aux), datum.s))
    mark = {'elem': ei.id, 'key': key, 'anchor': anchor, 'side': side,
            'row_mm': row_mm, 'extra_mm': extra, 'span': max(s_vals) - min(s_vals)}
    return b._result(b.make(refs, m, t, label, mark, aux, ei)), extra


def drop_wrong(doc, entries):
    """Deletes the dimensions whose value is not the distance worked out from
    the geometry. Inside an open transaction. Returns how many."""
    n = 0
    for e in entries:
        dim, mark, ei = e[0], e[3], e[5]
        if ei is None or ei.cat != 'Thickened' or not dim.IsValidObject:
            continue
        got = dim.Value if dim.NumberOfSegments < 2 else sum(s.Value for s in dim.Segments)
        if got is None or abs(got - mark['span']) > VALUE_TOL_FT:
            doc.Delete(dim.Id)
            n += 1
    return n


def core_plan(s_lo, s_hi, s_d, tol):
    """Which sides go with the datum: ('inside', 'lo', 'hi')."""
    if abs(s_d - s_lo) <= tol:
        return 'hi'
    if abs(s_d - s_hi) <= tol:
        return 'lo'
    if s_lo < s_d < s_hi:
        return 'inside'
    return 'lo' if s_d < s_lo else 'hi'


def dimension(b, grids, ei, others):
    """Core and end dimensions of one slab. Returns ([(status, text)], case)."""
    c = ei.core
    if c is None:
        return [('skip', u'no flat bottom (core): sloped bottom, or absorbed by joined elements')], u'-'
    e1, e2 = ei.e1, perp(ei.e1)
    out = []
    mid_s = (c.lo[1] + c.hi[1]) / 2.0

    def pt(s):
        return add(mul(e1, s), mul(e2, mid_s))

    # ------------------------------------------------ core, across the slab
    key = u'%d:core' % ei.id
    datum = find_datum(grids, pt(c.start[1]), pt(c.end[1]), e1, b.S)
    case = datum.how if datum is not None else u'no grid for the core'
    # perp(e2) points against e1, so positions along the slab change sign
    n_sign = -1
    row = C.paper_to_ft(b.S['row1_mm'], b.scale)
    if key in b.existing_keys:
        out.append(('skip', u'core: already dimensioned by this tool'))
    elif datum is None:
        out.append(('skip', u'core: no parallel grid or grid intersection within the search radius'))
    else:
        # the end of the slab closest to the grid (or intersection) used
        g = datum.grids[0]
        mid_l = (c.start[1] + c.end[1]) / 2.0
        target = datum.x if datum.x is not None else closest_on_grid(g, pt(mid_l))
        at_end = dot(target, e1) > mid_l
        anchor = (c.end if at_end else c.start)[1]
        side = -1 if at_end else 1            # into the slab
        if c.long < 2.0 * row:
            side = -side                      # short slab: outside its end
        anchor, side = anchor * n_sign, side * n_sign
        which = core_plan(c.lo[1], c.hi[1], datum.s, b.tol)
        sides = {'lo': [c.lo], 'hi': [c.hi], 'inside': [c.lo, c.hi]}[which]
        if which != 'inside' and c.center is not None:
            sides = [c.center]
        t_ref = anchor            # helper lines at the end of the slab, by the dimension
        if which != 'inside' and abs(sides[0][1] - datum.s) <= b.tol:
            res, extra = ('note', u'the grid is on the center, nothing to dimension'), 0.0
        else:
            res, extra = _make(b, ei, e2, datum, sides, anchor, side, b.S['row1_mm'], key,
                               u'core', t_ref)
        out.append((res[0], u'core, %s%s' % (datum.names, (u', ' + res[1]) if res[1] else u'')))
        if which == 'inside':
            res, _ = _make(b, ei, e2, None, sides, anchor, side, b.S['row2_mm'] + max(0.0, extra),
                           key + u':overall', u'core overall', t_ref)
            out.append((res[0], u'core overall%s' % ((u', ' + res[1]) if res[1] else u'')))

    # ------------------------------------------------ ends, along the slab
    if c.long < b.S['thick_min_len_ft']:
        out.append(('note', u'short slab, only the core is dimensioned'))
        return out, case
    t_lo, t_hi = ei.span(e2)
    for which, face in (('start', c.start), ('end', c.end)):
        key = u'%d:%s:end' % (ei.id, which)
        if key in b.existing_keys:
            out.append(('skip', u'%s: already dimensioned by this tool' % which))
            continue
        other = continues(ei, which, others)
        if other is not None:
            out.append(('note', u'%s: continues in the parallel slab %d' % (which, other.id)))
            continue
        base = mul(e1, face[1])
        datum = find_datum(grids, add(base, mul(e2, c.lo[1])), add(base, mul(e2, c.hi[1])), e2, b.S)
        if datum is None:
            out.append(('skip', u'%s: no parallel grid or grid intersection within the search radius' % which))
            continue
        # find_datum measures along perp(e2), which points against e1
        datum.s = datum.s * n_sign
        if abs(datum.s - face[1]) <= b.tol:
            out.append(('note', u'%s: on the grid, nothing to dimension' % which))
            continue
        side = 1 if datum.x is not None and dot(datum.x, e2) > mid_s else -1
        res, _ = _make(b, ei, e1, datum, [face], t_hi if side > 0 else t_lo, side,
                       b.S['row1_mm'], key, u'%s end' % which, mid_s)
        out.append((res[0], u'%s, %s%s' % (which, datum.names, (u', ' + res[1]) if res[1] else u'')))
    return out, case
