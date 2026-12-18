# -*- coding: utf-8 -*-
"""Slabs for Auto Dimensions (structural floors).

Rules agreed with Luis (2026-12-17):
- Every straight outer edge of a slab is dimensioned to the nearest parallel
  grid. An edge shared by two slabs is dimensioned once. An edge that lies on
  a grid is left out. Curved edges are left out for now.
- Depressions (a slab lower than the slabs around most of its edge) get
  their own dimensions: their edges to grids like any slab, plus overall
  width and length when they are rectangular.
- One Auto Step Tag per level change between two slabs, on the longest edge
  they share. distance_Left / distance_Right are the depth of each side below
  the higher one (the family works out height_Difference and puts the text on
  the low side).
- Slab tag: centered on the interior point farthest from the edges, without
  leader. If it sticks out of the slab it is moved aside with a leader, with
  the same rules as the column tags.
- Spot slopes are left out (the Revit API cannot create them; Luis chose to
  skip them).
"""
import math

import Autodesk.Revit.DB as DB

import ba_autodim_common as C
from ba_autodim_common import dot, add, sub, mul, perp, length

STEP_FAMILY = u'Auto Step Tag'
LEVEL_TOL_FT = 1.0 / 384.0          # 1/32" difference counts as a level change
SHARED_TOL_FT = 1.0 / 96.0          # 1/8" between faces of two slabs
DEPRESSION_SHARE = 0.5              # part of the perimeter against higher slabs


# ------------------------------------------------------------------ 2D helpers

def poly_area(pts):
    a = 0.0
    for i in range(len(pts)):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % len(pts)]
        a += x0 * y1 - x1 * y0
    return a / 2.0


def point_in_poly(p, pts):
    x, y = p
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def seg_dist(p, a, b):
    ab = sub(b, a)
    L2 = dot(ab, ab)
    if L2 < 1e-12:
        return length(sub(p, a))
    k = max(0.0, min(1.0, dot(sub(p, a), ab) / L2))
    return length(sub(p, add(a, mul(ab, k))))


def loops_dist(p, loops):
    best = None
    for pts in loops:
        for i in range(len(pts)):
            d = seg_dist(p, pts[i], pts[(i + 1) % len(pts)])
            if best is None or d < best:
                best = d
    return best or 0.0


def inside_region(p, outer, holes):
    return point_in_poly(p, outer) and not any(point_in_poly(p, h) for h in holes)


def pole(outer, holes, passes=3, cells=24, clip=None):
    """Interior point farthest from every edge (grid search, refined). With
    clip (the crop of the view), only the part of the slab inside it counts."""
    xs = [p[0] for p in outer]
    ys = [p[1] for p in outer]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    if clip:
        cx = [p[0] for p in clip]
        cy = [p[1] for p in clip]
        x0, x1, y0, y1 = max(x0, min(cx)), min(x1, max(cx)), max(y0, min(cy)), min(y1, max(cy))
        if x1 <= x0 or y1 <= y0:
            return None
    loops = [outer] + list(holes) + ([clip] if clip else [])
    best, best_d = None, -1.0
    for _ in range(passes):
        dx, dy = (x1 - x0) / cells, (y1 - y0) / cells
        for i in range(cells + 1):
            for j in range(cells + 1):
                p = (x0 + i * dx, y0 + j * dy)
                if not inside_region(p, outer, holes):
                    continue
                if clip and not point_in_poly(p, clip):
                    continue
                d = loops_dist(p, loops)
                if d > best_d:
                    best, best_d = p, d
        if best is None:
            break
        x0, x1 = best[0] - 2 * dx, best[0] + 2 * dx
        y0, y1 = best[1] - 2 * dy, best[1] + 2 * dy
    if best is None and not clip:
        best = (sum(xs) / len(xs), sum(ys) / len(ys))
    return best


def crop_polygon(view, frame):
    """Crop region of the view in the view frame, or None when not cropped."""
    try:
        if not view.CropBoxActive:
            return None
        shapes = view.GetCropRegionShapeManager().GetCropShape()
        if shapes and shapes.Count > 0:
            pts = []
            for crv in shapes[0]:
                for p in crv.Tessellate():
                    q = frame.to2d(p)
                    if not pts or length(sub(q, pts[-1])) > 1e-6:
                        pts.append(q)
            if len(pts) > 1 and length(sub(pts[0], pts[-1])) < 1e-6:
                pts.pop()
            if len(pts) >= 3:
                return pts
        cb = view.CropBox
        xf = cb.Transform
        pts = []
        for x, y in ((cb.Min.X, cb.Min.Y), (cb.Max.X, cb.Min.Y), (cb.Max.X, cb.Max.Y), (cb.Min.X, cb.Max.Y)):
            pts.append(frame.to2d(xf.OfPoint(DB.XYZ(x, y, cb.Min.Z))))
        return pts
    except Exception:
        return None


# ------------------------------------------------------------------ slab info

class SlabEdge(object):
    """A vertical planar side face on the outer boundary of a slab."""

    def __init__(self, slab, ref, n, s, a, b, inner=False):
        self.slab = slab
        self.inner = inner          # face of an opening: only used to find
                                    # slabs placed inside it (steps)
        self.ref = ref
        self.n = n                  # outward normal (view frame)
        self.t = perp(n)
        self.s = s                  # dot(point, n)
        self.a, self.b = a, b       # range along t
        self.length = b - a
        self.shared_with = []       # (other edge, overlap length)
        self.done = False

    def point(self, u):
        return add(mul(self.n, self.s), mul(self.t, u))

    @property
    def mid(self):
        return self.point((self.a + self.b) / 2.0)


class SlabInfo(object):
    cat = 'Slab'
    is_slab = True

    def __init__(self, elem, frame):
        self.elem = elem
        self.id = C.eid(elem.Id)
        self.frame = frame
        self.outer, self.holes = [], []
        self.edges = []
        self.top_faces = []
        self.sloped = False
        self.skip = None
        self.hull = []              # slabs are never obstacles for tags
        self.center = None
        self.crop = None

    @property
    def label(self):
        return u'Slab %s (id %d)' % (self.elem.Name, self.id)

    def top_at(self, p2d):
        """Elevation of the top of the slab at a point of the view frame."""
        p3 = self.frame.to3d(p2d)
        bb = self.elem.get_BoundingBox(None)
        probe = DB.XYZ(p3.X, p3.Y, (bb.Max.Z if bb else p3.Z) + 10.0)
        best = None
        for f in self.top_faces:
            try:
                res = f.Project(probe)
            except Exception:
                res = None
            if res is None:
                continue
            q = res.XYZPoint
            if abs(q.X - p3.X) < 0.01 and abs(q.Y - p3.Y) < 0.01:
                if best is None or q.Z > best:
                    best = q.Z
        return best


def is_structural(floor):
    try:
        return floor.get_Parameter(DB.BuiltInParameter.FLOOR_PARAM_IS_STRUCTURAL).AsInteger() == 1
    except Exception:
        return False


def _sketch_loops(doc, floor, frame):
    """Boundary loops of the floor sketch, in the view frame."""
    loops = []
    try:
        sk = doc.GetElement(floor.SketchId)
        for arr in sk.Profile:
            pts = []
            for crv in arr:
                for p in crv.Tessellate():
                    q = frame.to2d(p)
                    if not pts or length(sub(q, pts[-1])) > 1e-6:
                        pts.append(q)
            if len(pts) > 1 and length(sub(pts[0], pts[-1])) < 1e-6:
                pts.pop()
            if len(pts) >= 3:
                loops.append(pts)
    except Exception:
        pass
    return loops


def build_slab(doc, view, frame, floor, exact_cos, crop=None):
    si = SlabInfo(floor, frame)
    si.crop = crop
    loops = _sketch_loops(doc, floor, frame)
    if not loops:
        si.skip = u'no sketch boundary'
        return si
    loops.sort(key=lambda l: -abs(poly_area(l)))
    si.outer, si.holes = loops[0], loops[1:]
    si.center = pole(si.outer, si.holes, clip=crop)
    if si.center is None:
        si.skip = u'outside the crop of the view'
        return si
    try:
        for r in DB.HostObjectUtils.GetTopFaces(floor):
            f = floor.GetGeometryObjectFromReference(r)
            if f is None:
                continue
            si.top_faces.append(f)
            if not isinstance(f, DB.PlanarFace) or abs(f.FaceNormal.Z) < 0.99999:
                si.sloped = True
    except Exception:
        pass

    opt = DB.Options()
    opt.ComputeReferences = True
    opt.View = view
    tol = SHARED_TOL_FT
    geo = floor.get_Geometry(opt)
    found = []
    for item in geo or []:
        solids = [item] if isinstance(item, DB.Solid) else []
        if isinstance(item, DB.GeometryInstance):
            solids = [g for g in item.GetInstanceGeometry() if isinstance(g, DB.Solid)]
        for sol in solids:
            for f in sol.Faces:
                if not isinstance(f, DB.PlanarFace) or f.Reference is None:
                    continue
                if abs(f.FaceNormal.Z) > 1e-3:
                    continue
                n = C.unit(frame.vec2d(f.FaceNormal))
                if n is None:
                    continue
                s = dot(frame.to2d(f.Origin), n)
                t = perp(n)
                us = []
                for loop in f.EdgeLoops:
                    for e in loop:
                        for p in e.Tessellate():
                            us.append(dot(frame.to2d(p), t))
                if not us:
                    continue
                a, b = min(us), max(us)
                if b - a < tol:
                    continue
                edge = SlabEdge(si, f.Reference, n, s, a, b)
                # outer boundary faces are dimensioned; faces of openings are
                # kept only to find the slabs set inside them
                if loops_dist(edge.mid, [si.outer]) > tol * 4:
                    if not si.holes or loops_dist(edge.mid, si.holes) > tol * 4:
                        continue
                    edge.inner = True
                # several faces on the same line: keep the longest
                dup = [x for x in found if x.inner == edge.inner and dot(x.n, n) > exact_cos and abs(x.s - s) < tol
                       and not (x.b < a or b < x.a)]
                if dup:
                    if dup[0].length < edge.length:
                        found.remove(dup[0])
                        found.append(edge)
                    continue
                found.append(edge)
    si.edges = found
    if not [e for e in found if not e.inner]:
        si.skip = u'no straight edges found'
    return si


def link_shared(slabs, exact_cos):
    """Fills edge.shared_with between slabs (faces back to back)."""
    edges = [e for s in slabs for e in s.edges]
    for i, e1 in enumerate(edges):
        for e2 in edges[i + 1:]:
            if e1.slab is e2.slab:
                continue
            if dot(e1.n, e2.n) > -exact_cos:
                continue
            if abs(e1.s + e2.s) > SHARED_TOL_FT:
                continue
            # e2 range in e1 coordinates (t2 = -t1)
            a2, b2 = -e2.b, -e2.a
            ov = min(e1.b, b2) - max(e1.a, a2)
            if ov > SHARED_TOL_FT:
                e1.shared_with.append((e2, ov, max(e1.a, a2), min(e1.b, b2)))
                e2.shared_with.append((e1, ov, max(e2.a, -e1.b), min(e2.b, -e1.a)))


def _level_pair(e, other, a, b):
    """Top elevations of both sides at the middle of a shared stretch."""
    u = (a + b) / 2.0
    mid = e.point(u)
    d = 0.5                                     # 6" inside each slab
    za = e.slab.top_at(add(mid, mul(e.n, -d)))
    zb = other.slab.top_at(add(mid, mul(e.n, d)))
    return mid, za, zb


def find_depressions(slabs):
    out = set()
    for si in slabs:
        outer = [e for e in si.edges if not e.inner]
        per = sum(e.length for e in outer) or 1.0
        low = 0.0
        for e in outer:
            for other, ov, a, b in e.shared_with:
                mid, za, zb = _level_pair(e, other, a, b)
                if za is not None and zb is not None and zb - za > LEVEL_TOL_FT:
                    low += ov
        if low / per >= DEPRESSION_SHARE:
            out.add(si.id)
    return out


def rectangular_pairs(si, exact_cos):
    """For a rectangular slab: [(edge, opposite edge)] for both directions."""
    edges = [e for e in si.edges if not e.inner]
    if len(si.outer) != 4 or len(edges) < 4:
        return []
    pairs = []
    used = set()
    for e in edges:
        if id(e) in used:
            continue
        opp = [x for x in edges if x is not e and dot(x.n, e.n) < -exact_cos]
        if not opp:
            continue
        o = max(opp, key=lambda x: x.length)
        used.add(id(e))
        used.add(id(o))
        pairs.append((e, o))
    return pairs if len(pairs) == 2 else []


# ------------------------------------------------------------------ building

class SlabBuilder(object):
    def __init__(self, doc, view, frame, settings, grids, zones, existing_keys):
        self.doc, self.view, self.frame, self.S = doc, view, frame, settings
        self.scale = view.Scale or 100
        self.exact_cos = math.cos(math.radians(settings['exact_deg']))
        self.tol = settings['contact_tol_mm'] / C.MM_PER_FT
        self.radius = settings['search_radius_m'] * 1000.0 / C.MM_PER_FT
        self.lines = [g for g in grids if g.kind == 'line']
        self.zones = zones
        self.existing_keys = existing_keys
        self.created = []           # (dim, m, t_line, mark, slab)
        self.steps = []             # (instance, slab a, slab b)
        self.half = C.paper_to_ft(settings['zone_half_mm'], self.scale)
        self.step_ft = C.paper_to_ft(settings['collision_step_mm'], self.scale)
        # lines and values of every dimension and tag already in the view
        import ba_autotag as AT
        self.obst = AT.Obstacles(doc, view, frame, settings, self.scale, [])
        self.text_h = C.paper_to_ft(2.5, self.scale)
        self.clear = C.paper_to_ft(settings['symbol_clearance_mm'], self.scale)

    def _nearest_grid(self, e):
        best = None
        for g in self.lines:
            if C.line_angle(g.d, e.t) > math.radians(self.S['exact_deg']):
                continue
            s_g = dot(g.p, e.n)
            dist = abs(e.s - s_g)
            if dist > self.radius:
                continue
            if best is None or dist < best[1]:
                best = (g, dist, s_g)
        return best

    def _footprint(self, m, s0, s1, u):
        """Line and value (estimated) of a dimension along m at u."""
        n = perp(m)
        thin = C.paper_to_ft(0.15, self.scale)
        w = len(_ft_in(abs(s1 - s0))) * self.text_h * self.S['char_width_factor']
        line = C.rect_poly(m, n, s0, u - thin, s1, u + thin)
        if (s1 - s0) >= w + 2 * self.clear:
            c = (s0 + s1) / 2.0
            text = C.rect_poly(m, n, c - w / 2.0, u - 1.5 * self.text_h, c + w / 2.0, u + 1.5 * self.text_h)
        else:       # the value will slide out of one end
            text = C.rect_poly(m, n, s0 - w - self.clear, u - 1.5 * self.text_h,
                               s1 + w + self.clear, u + 1.5 * self.text_h)
        return [line, text]

    def _slot(self, m, s0, s1, a, b):
        """Position along the edge (perpendicular to m) where the dimension and
        its value touch no other dimension or tag. Middle of the edge first."""
        mid = (a + b) / 2.0
        span = (b - a) / 2.0
        for k in range(0, 40):
            for sign in ((1,) if k == 0 else (1, -1)):
                u = mid + sign * k * self.step_ft
                if abs(u - mid) > span:
                    continue
                if self.zones.overlaps(m, s0, s1, u - self.half, u + self.half):
                    continue
                if any(self.obst.hits(p) for p in self._footprint(m, s0, s1, u)):
                    continue
                return u
        return mid

    def _make(self, refs, m, u, s0, s1, mark, si):
        n = perp(m)
        # m is the dimension direction; the line sits at u along n
        p0 = self.frame.to3d(add(mul(m, s0), mul(n, u)))
        p1 = self.frame.to3d(add(mul(m, s1), mul(n, u)))
        ra = DB.ReferenceArray()
        for r in refs:
            ra.Append(r)
        try:
            dim = self.doc.Create.NewDimension(self.view, DB.Line.CreateBound(p0, p1), ra)
        except Exception as ex:
            return ('error', u'Revit could not create it: %s' % ex)
        if dim is None:
            return ('error', u'Revit could not create it')
        self.zones.add(m, s0, s1, u - self.half, u + self.half)
        for p in self._footprint(m, s0, s1, u):
            self.obst.add_poly(p)
        mark.update({'tool': 'AutoDim', 'v': 2, 'kind': 'slab', 'fixed': True,
                     'elem': si.id, 'm': [m[0], m[1]], 'perp': u, 'scale': self.scale})
        C.set_mark(dim, mark)
        self.created.append((dim, m, u, mark, si))
        return ('ok', u'')

    def edge_to_grid(self, e):
        si = e.slab
        key = u'%d:slabedge:%.2f:%.3f' % (si.id, C.dir_key(e.n), e.s)
        if key in self.existing_keys:
            return ('skip', u'edge already dimensioned by this tool')
        g = self._nearest_grid(e)
        if g is None:
            return ('skip', u'edge at %.0f deg: no parallel grid nearby' % C.dir_key(e.t))
        grid, dist, s_g = g
        if dist <= self.tol:
            return ('skip', u'edge on grid %s' % grid.name)
        m = e.n
        # the dimension runs along the normal of the edge; coordinates along m
        s0, s1 = min(s_g, e.s), max(s_g, e.s)
        u = self._slot_t(e, s0, s1)
        mark = {'key': key, 'grid': grid.id}
        return self._make([grid.reference(), e.ref], m, u, s0, s1, mark, si)

    def _slot_t(self, e, s0, s1):
        # positions across the dimension are measured along perp(m) = perp(n) = t
        return self._slot(e.n, s0, s1, e.a, e.b)

    def overall(self, si):
        out = []
        for e, o in rectangular_pairs(si, self.exact_cos):
            key = u'%d:slaboverall:%.2f' % (si.id, C.dir_key(e.n))
            if key in self.existing_keys:
                continue
            m = e.n
            s0, s1 = min(e.s, -o.s), max(e.s, -o.s)
            a, b = max(e.a, -o.b), min(e.b, -o.a)
            if b - a < 1e-6:
                continue
            # inside the depression, a quarter of the way along
            u = a + (b - a) * 0.25
            if self.zones.overlaps(m, s0, s1, u - self.half, u + self.half):
                u = a + (b - a) * 0.75
            out.append(self._make([e.ref, o.ref], m, u, s0, s1, {'key': key}, si))
        return out

    # ------------------------------------------------------------ steps
    def step_tags(self, slabs, existing_pairs):
        """One Auto Step Tag per level change, on the longest shared edge."""
        sym = None
        for s in DB.FilteredElementCollector(self.doc).OfClass(DB.FamilySymbol):
            if s.FamilyName == STEP_FAMILY:
                sym = s
                break
        best = {}
        for si in slabs:
            for e in si.edges:
                for other, ov, a, b in e.shared_with:
                    pair = tuple(sorted((si.id, other.slab.id)))
                    if pair in existing_pairs:
                        continue
                    mid, za, zb = _level_pair(e, other, a, b)
                    if za is None or zb is None or abs(za - zb) <= LEVEL_TOL_FT:
                        continue
                    if si.crop and not point_in_poly(mid, si.crop):
                        continue
                    if pair not in best or ov > best[pair][0]:
                        best[pair] = (ov, e, mid, za, zb, other)
        if not best:
            return []
        if sym is None:
            return [('skip', u'family "%s" is not loaded: %d level changes without step tag'
                     % (STEP_FAMILY, len(best)))]
        if not sym.IsActive:
            sym.Activate()
            self.doc.Regenerate()
        out = []
        for pair, (ov, e, mid, za, zb, other) in sorted(best.items()):
            try:
                p3 = self.frame.to3d(mid)
                inst = self.doc.Create.NewFamilyInstance(p3, sym, self.view)
                ang = math.atan2(e.n[1], e.n[0])      # family X across the edge
                if abs(ang) > 1e-9:
                    axis = DB.Line.CreateBound(p3, p3 + self.view.ViewDirection)
                    DB.ElementTransformUtils.RotateElement(self.doc, inst.Id, axis, ang)
                top = max(za, zb)
                # left (-X) is this slab, right (+X) the other one
                for name, val in (('distance_Left', top - za), ('distance_Right', top - zb)):
                    p = inst.LookupParameter(name)
                    if p is not None and not p.IsReadOnly:
                        p.Set(val)
                C.set_mark(inst, {'tool': 'AutoStep', 'v': 1, 'pair': list(pair)})
                self.steps.append((inst, e.slab, other.slab))
                out.append(('ok', u'step %s between slabs %d and %d'
                            % (_ft_in(abs(za - zb)), pair[0], pair[1])))
            except Exception as ex:
                out.append(('error', u'step tag between %d and %d: %s' % (pair[0], pair[1], ex)))
        return out


def drop_flat_steps(doc, builder, results):
    """The BARevit updater "Update Auto-Step Tags" measures the step again
    when the transaction is committed. A step tag that reads 0 (the level
    change is covered by another floor, for example) is deleted. Call it
    inside a new transaction, after the one that placed the tags."""
    out = list(results)
    for inst, a, b in list(builder.steps):
        try:
            p = inst.LookupParameter('height_Difference')
            if p is not None and abs(p.AsDouble()) < LEVEL_TOL_FT:
                doc.Delete(inst.Id)
                builder.steps.remove((inst, a, b))
                out = [r for r in out if not (r[0] == 'ok' and (u'%d and %d' % tuple(sorted((a.id, b.id)))) in r[1])]
                out.append(('skip', u'level change between slabs %d and %d is covered by another '
                                    u'floor: no step tag' % tuple(sorted((a.id, b.id)))))
        except Exception:
            continue
    return out


def _ft_in(ft):
    inches = round(ft * 12.0 * 8.0) / 8.0
    return u'%d\'-%s"' % (int(inches // 12), ('%g' % (inches % 12)))


def existing_step_pairs(doc, view):
    out = set()
    for e in C.owned_by_view(doc, view, DB.FamilyInstance):
        mk = C.get_mark(e)
        if mk and mk.get('tool') == 'AutoStep' and mk.get('pair'):
            out.add(tuple(sorted(mk['pair'])))
    return out


# ------------------------------------------------------------------ run

def dimension_slabs(builder, slabs):
    """All slab dimensions. Returns {slab id: [(status, text)]}."""
    link_shared(slabs, builder.exact_cos)
    depressions = find_depressions(slabs)
    results = dict((s.id, []) for s in slabs)
    for si in slabs:
        for e in sorted(si.edges, key=lambda x: -x.length):
            if e.done or e.inner:
                continue
            e.done = True
            if si.crop and not point_in_poly(e.mid, si.crop):
                continue        # outside the crop of the view
            for other, ov, a, b in e.shared_with:
                # a shared edge is dimensioned once (the other side is marked done)
                if ov >= 0.9 * other.length:
                    other.done = True
            results[si.id].append(builder.edge_to_grid(e))
        if si.id in depressions:
            res = builder.overall(si)
            results[si.id] += res or [('ok', u'depression (not rectangular, edges only)')]
    return results, depressions


def tag_inside(tagger, si, tag):
    """Slab tag centered on the interior point; with a leader (column rules)
    when it sticks out of the slab."""
    frame = tagger.frame
    tagger._unleader(tag)
    tag.TagHeadPosition = frame.to3d(si.center)
    tagger.doc.Regenerate()
    from ba_autotag import _bbox_rect
    r = _bbox_rect(tag, tagger.views, frame)
    if r is not None:
        corners = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
        if all(inside_region(c, si.outer, si.holes) for c in corners):
            C.set_mark(tag, {'tool': 'AutoTag', 'v': 1, 'elem': si.id, 'inside': True,
                             'head': [si.center[0], si.center[1]], 'scale': tagger.scale,
                             'rect': list(r)})
            tagger.obstacles.add_tag(tag)
            return ('ok', u'')
    # does not fit: aside with a leader, like a column
    proxy = _Proxy(si)
    return tagger.place(proxy, tag, [])


class _Proxy(object):
    """What Tagger.place needs, with the slab outline as hull."""

    def __init__(self, si):
        self.elem = si.elem
        self.id = si.id
        self.hull = list(si.outer)
        self.center = si.center
