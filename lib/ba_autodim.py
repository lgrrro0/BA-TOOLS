# -*- coding: utf-8 -*-
"""Auto Dimensions engine (BA Tools).

Every element is dimensioned with two grids, chosen with these priorities:

1. Grids in contact with the element (crossing its footprint or touching a
   face within the contact tolerance).
   - Main grid: the one parallel to an element edge (within the angle
     tolerance); if none, the one closest to the element center.
   - Second grid: the one closest to 90 degrees from the main grid (at least
     the minimum grid angle apart), then the closest one.
   - Two touching grids that are parallel to each other: the one closest to
     the element is used and the second grid is searched among nearby grids.
2. One grid in contact: it is the main grid, the second is a nearby grid
   (search radius) as perpendicular as possible to it.
3. No grid in contact: the main grid is the nearby grid most orthogonal to
   the element, the second one the most perpendicular to it.

For each measuring direction (along an element edge):
- A grid exactly parallel to the faces being measured is used directly
  (associative dimension, the original v6 logic).
- Otherwise the dimension starts at the intersection of the two grids: an
  invisible detail line through that point, parallel to the faces, is the
  reference.
- With a single grid, its crossing with the element center line is used.

What is measured from that reference:
- Reference inside the element: face, grid, face (row 1) + overall (row 2).
- Reference on a face: grid to the opposite face.
- Reference outside: grid to the element center (columns and beams, center
  reference of the family; columns without it are skipped). Walls have no
  center reference, so they get grid, face, face.
- Round columns: reference to the outer face (the side away from the
  reference), through an invisible line tangent to the circle.
- Walls and beams along their length: one separate dimension per end, from
  the grid closest to that end. An end without a face (joined to another
  element) is asked to the modeler at the end of the run.

Curved grids are used through their tangent at the point closest to the
element (always with an invisible detail line). Segments of multi segment
grids are used as ordinary straight grids.

Column sides: the family reference planes (Left/Right, Front/Back) are used
first, because they stay the same when walls or footings cut the column.
Without them, the faces of the family as modelled give the sides; a side
whose face was cut away in the view gets an invisible detail line. Round columns: from the grid (or the intersection)
to the outer face, through an invisible line tangent to the circle.

Thickened slabs (Structural Framing families) follow their own rules, see
ba_autothick.

Grids themselves are not dimensioned here (Grid Dimensions does that).
"""
import math

import Autodesk.Revit.DB as DB

import ba_autodim_common as C
from ba_autodim_common import dot, cross, sub, add, mul, perp, line_angle, length

ELEMENT_TYPES = [
    (u'Grids', [], 'Grid'),
    (u'Structural Columns', [DB.BuiltInCategory.OST_StructuralColumns], 'Column'),
    (u'Walls', [DB.BuiltInCategory.OST_Walls], 'Wall'),
    (u'Beams (Structural Framing)', [DB.BuiltInCategory.OST_StructuralFraming], 'Framing'),
    (u'Slabs (structural floors)', [DB.BuiltInCategory.OST_Floors], 'Slab'),
    (u'Foundations', [DB.BuiltInCategory.OST_StructuralFoundation], 'Foundation'),
    (u'Thickened Slabs', [DB.BuiltInCategory.OST_StructuralFraming], 'Thickened'),
]

# Structural Framing families with this text in their name are thickened slabs,
# not beams: they have their own option and rules (ba_autothick)
THICKENED_NAME = u'thickened slab'
THICKENED_KEY = 'thickened'

AUX_LEN_PAPER_MM = 1.0  # length of the helper detail lines (mm on paper)
END_SEARCH_MM = 1000.0  # an end face is searched this far from the end of the location line


def category_map(chosen_labels):
    out = {}
    for label, cats, short in ELEMENT_TYPES:
        if label in chosen_labels:
            if short == 'Thickened':
                out[THICKENED_KEY] = short
                continue
            for bic in cats:
                out[C.eid(DB.ElementId(bic))] = short
    return out


def is_thickened(elem):
    try:
        return (isinstance(elem, DB.FamilyInstance) and
                C.eid(elem.Category.Id) == C.eid(DB.ElementId(DB.BuiltInCategory.OST_StructuralFraming)) and
                THICKENED_NAME in elem.Symbol.FamilyName.lower())
    except Exception:
        return False


def category_key(elem):
    if is_thickened(elem):
        return THICKENED_KEY
    try:
        return C.eid(elem.Category.Id) if elem.Category else None
    except Exception:
        return None


def is_nested(elem):
    return isinstance(elem, DB.FamilyInstance) and elem.SuperComponent is not None


# ====================================================================== grids

class GridInfo(object):
    """A grid visible in the view, in 2D view coordinates."""

    def __init__(self, elem, kind):
        self.elem = elem
        self.name = elem.Name
        self.kind = kind            # 'line' or 'arc'
        self.id = C.eid(elem.Id)
        # line
        self.p = self.d = None
        self.t0 = self.t1 = None
        # arc
        self.c = self.r = None
        self.a0 = self.a1 = None
        # ends in 2D and bubble visibility
        self.e0 = self.e1 = None
        self.b0 = self.b1 = False

    def reference(self):
        return DB.Reference(self.elem)


def collect_grids(doc, view, frame):
    grids, skipped = [], []
    for g in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.Grid):
        crv = None
        try:
            curves = g.GetCurvesInView(DB.DatumExtentType.ViewSpecific, view)
            if curves and curves.Count > 0:
                crv = curves[0]
        except Exception:
            crv = None
        if crv is None:
            crv = g.Curve
        try:
            b0 = g.IsBubbleVisibleInView(DB.DatumEnds.End0, view)
            b1 = g.IsBubbleVisibleInView(DB.DatumEnds.End1, view)
        except Exception:
            b0, b1 = True, False
        e0, e1 = frame.to2d(crv.GetEndPoint(0)), frame.to2d(crv.GetEndPoint(1))
        if isinstance(crv, DB.Line):
            d = C.unit(sub(e1, e0))
            if d is None:
                skipped.append((g, 'grid seen end on in this view'))
                continue
            gi = GridInfo(g, 'line')
            gi.p, gi.d = e0, d
            gi.t0, gi.t1 = 0.0, length(sub(e1, e0))
        elif isinstance(crv, DB.Arc):
            gi = GridInfo(g, 'arc')
            gi.c = frame.to2d(crv.Center)
            gi.r = crv.Radius
            a0 = math.atan2(e0[1] - gi.c[1], e0[0] - gi.c[0])
            a1 = math.atan2(e1[1] - gi.c[1], e1[0] - gi.c[0])
            # angular range swept by the arc, through its midpoint
            mid = frame.to2d(crv.Evaluate(0.5, True))
            am = math.atan2(mid[1] - gi.c[1], mid[0] - gi.c[0])
            if not _angle_between(am, a0, a1):
                a0, a1 = a1, a0
            gi.a0, gi.a1 = a0, a1
        else:
            skipped.append((g, 'grid curve type not supported'))
            continue
        gi.e0, gi.e1, gi.b0, gi.b1 = e0, e1, b0, b1
        grids.append(gi)
    return grids, skipped


def _angle_between(a, a0, a1):
    """True if angle a lies on the counter clockwise sweep from a0 to a1."""
    two_pi = 2.0 * math.pi
    span = (a1 - a0) % two_pi
    return ((a - a0) % two_pi) <= span + 1e-9


class VLine(object):
    """A grid seen from one element: a straight line (the grid itself, or the
    tangent of a curved grid at the point closest to the element)."""

    def __init__(self, grid, p, d, native):
        self.grid = grid
        self.p = p
        self.d = d
        self.native = native        # True: the grid reference can be dimensioned


def vline_for(grid, center):
    if grid.kind == 'line':
        return VLine(grid, grid.p, grid.d, True)
    radial = C.unit(sub(center, grid.c))
    if radial is None:
        return None
    a = math.atan2(radial[1], radial[0])
    if not _angle_between(a, grid.a0, grid.a1):
        return None   # element outside the angular range of the arc
    q = add(grid.c, mul(radial, grid.r))
    return VLine(grid, q, perp(radial), False)


def _dist_to_line(pt, p, d):
    return abs(cross(sub(pt, p), d))


# ==================================================================== elements

class ElemInfo(object):
    def __init__(self, elem, cat):
        self.elem = elem
        self.cat = cat
        self.id = C.eid(elem.Id)
        self.linear = cat in ('Wall', 'Framing', 'Thickened')
        self.hull = []
        self.center = None
        self.e1 = None              # main axis (length for walls and beams)
        self.loc = None             # (start, end) 2D for walls and beams
        self.skip = None

    @property
    def label(self):
        try:
            name = self.elem.Name
        except Exception:
            name = u''
        return u'%s %s (id %d)' % (self.cat, name, self.id)

    def span(self, m):
        vals = [dot(p, m) for p in self.hull]
        return min(vals), max(vals)


def _geometry(elem, view):
    opt = DB.Options()
    opt.ComputeReferences = True
    opt.IncludeNonVisibleObjects = False
    opt.View = view
    return elem.get_Geometry(opt)


def _hull_points(elem, view, frame):
    pts = []
    geo = _geometry(elem, view)
    if geo is None:
        return pts
    for item in geo:
        solids = []
        if isinstance(item, DB.GeometryInstance):
            try:
                for s in item.GetInstanceGeometry():
                    if isinstance(s, DB.Solid):
                        solids.append(s)
            except Exception:
                pass
        elif isinstance(item, DB.Solid):
            solids.append(item)
        for s in solids:
            if s.Volume <= 0 and s.Faces.Size == 0:
                continue
            for e in s.Edges:
                try:
                    for p in e.Tessellate():
                        pts.append(frame.to2d(p))
                except Exception:
                    continue
    return pts


def build_element(elem, cat, view, frame):
    ei = ElemInfo(elem, cat)
    pts = _hull_points(elem, view, frame)
    if len(pts) < 3:
        bb = elem.get_BoundingBox(view) or elem.get_BoundingBox(None)
        if bb is None:
            ei.skip = 'no geometry in this view'
            return ei
        for x in (bb.Min.X, bb.Max.X):
            for y in (bb.Min.Y, bb.Max.Y):
                pts.append(frame.to2d(DB.XYZ(x, y, bb.Min.Z)))
    ei.hull = C.convex_hull(pts)
    if len(ei.hull) < 3:
        ei.skip = 'element too small or seen end on'
        return ei
    loc = elem.Location
    if ei.linear:
        crv = getattr(loc, 'Curve', None)
        if not isinstance(crv, DB.Line):
            ei.skip = 'curved or missing location line (not supported yet)'
            return ei
        a, b = frame.to2d(crv.GetEndPoint(0)), frame.to2d(crv.GetEndPoint(1))
        ei.e1 = C.unit(sub(b, a))
        if ei.e1 is None:
            ei.skip = 'element seen end on in this view'
            return ei
        ei.loc = (a, b)
        ei.center = mul(add(a, b), 0.5)
    else:
        e1 = None
        try:
            e1 = C.unit(frame.vec2d(elem.GetTransform().BasisX))
        except Exception:
            pass
        ei.e1 = e1 or (1.0, 0.0)
        pt = getattr(loc, 'Point', None)
        if pt is not None:
            ei.center = frame.to2d(pt)
        else:
            xs = [p[0] for p in ei.hull]
            ys = [p[1] for p in ei.hull]
            ei.center = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
    return ei


# ------------------------------------------------------------ references

def _symbol_to_instance_ref(doc, sym_ref, instance):
    """Face references from GetSymbolGeometry() point at the type; swap the
    element id for the instance id so the dimension sticks to the instance."""
    try:
        stable = sym_ref.ConvertToStableRepresentation(doc)
        i = stable.index(':')
        return DB.Reference.ParseFromStableRepresentation(doc, str(instance.Id.Value) + stable[i:])
    except Exception:
        return None


def faces_along(doc, view, frame, elem, m, exact_cos):
    """[(reference, s)] of the vertical planar faces whose normal is parallel
    to m, sorted by s (position along m)."""
    out = []
    geo = _geometry(elem, view)
    if geo is None:
        return out
    is_family = isinstance(elem, DB.FamilyInstance)

    def consider(ref, normal, origin):
        if ref is None or abs(normal.Z) > 0.01:
            return
        n2 = C.unit(frame.vec2d(normal))
        if n2 is None or abs(dot(n2, m)) < exact_cos:
            return
        out.append((ref, dot(frame.to2d(origin), m)))

    for item in geo:
        try:
            if isinstance(item, DB.GeometryInstance) and is_family:
                xf = item.Transform
                for s in item.GetSymbolGeometry() or []:
                    if not isinstance(s, DB.Solid) or s.Faces.Size == 0:
                        continue
                    for f in s.Faces:
                        if isinstance(f, DB.PlanarFace) and f.Reference is not None:
                            ref = _symbol_to_instance_ref(doc, f.Reference, elem)
                            consider(ref, xf.OfVector(f.FaceNormal), xf.OfPoint(f.Origin))
            elif isinstance(item, DB.Solid) and item.Faces.Size > 0:
                for f in item.Faces:
                    if isinstance(f, DB.PlanarFace):
                        consider(f.Reference, f.FaceNormal, f.Origin)
        except Exception:
            continue
    out.sort(key=lambda r: r[1])
    return out


def _symbol_faces(doc, frame, elem, m, exact_cos):
    """[(reference, s)] of the faces of the family as modelled (not cut by
    walls, footings or joins), parallel to m, sorted by s."""
    out = []
    try:
        opt = DB.Options()
        opt.ComputeReferences = True
        opt.DetailLevel = DB.ViewDetailLevel.Fine
        geo = elem.Symbol.get_Geometry(opt)
        xf = elem.GetTransform()
    except Exception:
        return out
    if geo is None:
        return out

    def walk(items, xform):
        for item in items:
            if isinstance(item, DB.GeometryInstance):
                walk(item.GetSymbolGeometry(), xform.Multiply(item.Transform))
            elif isinstance(item, DB.Solid) and item.Faces.Size > 0:
                for f in item.Faces:
                    if not isinstance(f, DB.PlanarFace) or f.Reference is None:
                        continue
                    wn = xform.OfVector(f.FaceNormal)
                    if abs(wn.Z) > 0.01:
                        continue
                    n2 = C.unit(frame.vec2d(wn))
                    if n2 is None or abs(dot(n2, m)) < exact_cos:
                        continue
                    ref = _symbol_to_instance_ref(doc, f.Reference, elem)
                    if ref is not None:
                        out.append((ref, dot(frame.to2d(xform.OfPoint(f.Origin)), m)))
    try:
        walk(geo, xf)
    except Exception:
        pass
    out.sort(key=lambda r: r[1])
    return out


def _family_planes(frame, elem, m, exact_cos):
    """(low reference, high reference) along m from the family reference
    planes Left/Right or Front/Back, or None."""
    try:
        xf = elem.GetTransform()
    except Exception:
        return None
    pairs = ((xf.BasisX, DB.FamilyInstanceReferenceType.Left, DB.FamilyInstanceReferenceType.Right),
             (xf.BasisY, DB.FamilyInstanceReferenceType.Front, DB.FamilyInstanceReferenceType.Back))
    for basis, low, high in pairs:
        b = C.unit(frame.vec2d(basis))
        if b is None or abs(dot(b, m)) < exact_cos:
            continue
        try:
            r_low, r_high = elem.GetReferences(low), elem.GetReferences(high)
        except Exception:
            return None
        if not r_low or not r_high or r_low.Count == 0 or r_high.Count == 0:
            return None
        if dot(b, m) > 0:
            return r_low[0], r_high[0]
        return r_high[0], r_low[0]
    return None


def section_refs(doc, view, frame, ei, m, exact_cos):
    """(low (ref, s), high (ref, s), source) of the two sides of the element
    along m, or None (round or irregular section)."""
    elem = ei.elem
    if isinstance(elem, DB.FamilyInstance):
        sym = _symbol_faces(doc, frame, elem, m, exact_cos)
        if len(sym) >= 2:
            planes = _family_planes(frame, elem, m, exact_cos)
            if planes is not None:
                return (planes[0], sym[0][1]), (planes[1], sym[-1][1]), 'family planes'
        inst = faces_along(doc, view, frame, elem, m, exact_cos)
        if len(sym) < 2:
            if len(inst) >= 2:
                return inst[0], inst[-1], 'faces'
            return None
        # the faces of the family as modelled give the true sides; where the
        # element in the view lost that face (cut by a wall, a footing...), a
        # reference to the uncut family face does not hold (Revit rejects the
        # dimension), so an invisible detail line is placed there instead
        out = []
        for s_side in (sym[0][1], sym[-1][1]):
            match = [f for f in inst if abs(f[1] - s_side) < 1e-3]
            out.append(match[0] if match else (None, s_side))
        source = 'faces' if all(r[0] is not None for r in out) else 'faces + helper line (element cut)'
        return out[0], out[1], source
    faces = faces_along(doc, view, frame, elem, m, exact_cos)
    if len(faces) >= 2:
        return faces[0], faces[-1], 'faces'
    return None


def center_reference(frame, ei, m, exact_cos):
    """(reference, s) of the family center plane perpendicular to m, or None."""
    elem = ei.elem
    if not isinstance(elem, DB.FamilyInstance):
        return None
    try:
        xf = elem.GetTransform()
    except Exception:
        return None
    for basis, rtype in ((xf.BasisX, DB.FamilyInstanceReferenceType.CenterLeftRight),
                         (xf.BasisY, DB.FamilyInstanceReferenceType.CenterFrontBack)):
        b = C.unit(frame.vec2d(basis))
        if b is None or abs(dot(b, m)) < exact_cos:
            continue
        try:
            refs = elem.GetReferences(rtype)
        except Exception:
            refs = None
        if refs and refs.Count > 0:
            return refs[0], dot(ei.center, m)
    return None


# ===================================================================== planning

class Datum(object):
    """Where a dimension starts: a grid reference, or an invisible detail line
    through point x, perpendicular to the measuring direction."""

    def __init__(self, s, grids, ref=None, x=None, how=''):
        self.s = s
        self.grids = grids
        self.ref = ref
        self.x = x
        self.how = how

    @property
    def names(self):
        return u' x '.join(g.name for g in self.grids)


class Planner(object):
    def __init__(self, grids, settings):
        self.grids = grids
        self.S = settings
        self.tol = settings['contact_tol_mm'] / C.MM_PER_FT
        self.radius = settings['search_radius_m'] * 1000.0 / C.MM_PER_FT
        self.exact = settings['exact_deg']
        self.angle_tol = settings['angle_tol_deg']
        self.min_angle = settings['min_grid_angle_deg']

    # ------------------------------------------------------------ grid tests
    def _near(self, ei, vl):
        """Distance from the element footprint to the grid, or None if the
        grid (its visible extent) is not near."""
        ds = [cross(sub(p, vl.p), vl.d) for p in ei.hull]
        if min(ds) <= 0 <= max(ds):
            dist = 0.0
        else:
            dist = min(abs(x) for x in ds)
        if vl.grid.kind == 'line':
            ts = [dot(sub(p, vl.p), vl.d) for p in ei.hull]
            g = vl.grid
            reach = self.radius if dist > self.tol else self.tol
            if max(ts) < g.t0 - reach or min(ts) > g.t1 + reach:
                return None
        return dist

    def candidates(self, ei):
        out = []
        for g in self.grids:
            vl = vline_for(g, ei.center)
            if vl is None:
                continue
            dist = self._near(ei, vl)
            if dist is None or dist > self.radius:
                continue
            vl.dist = dist
            vl.cdist = _dist_to_line(ei.center, vl.p, vl.d)
            a = line_angle(vl.d, ei.e1)
            vl.ang = min(a, 90.0 - a)          # 0 = parallel to an edge
            vl.touch = dist <= self.tol
            out.append(vl)
        return out

    def _second(self, main, pool):
        best = None
        for vl in pool:
            if vl is main or vl.grid is main.grid:
                continue
            a = line_angle(vl.d, main.d)
            if a < self.min_angle:
                continue
            key = (90.0 - a, vl.cdist)
            if best is None or key < best[0]:
                best = (key, vl)
        return best[1] if best else None

    def choose(self, ei):
        """(main, second, case text)."""
        cands = self.candidates(ei)
        touching = [v for v in cands if v.touch]
        if len(touching) >= 2:
            par = [v for v in touching if v.ang <= self.angle_tol]
            main = min(par, key=lambda v: (v.ang, v.cdist)) if par else min(touching, key=lambda v: v.cdist)
            second = self._second(main, touching)
            if second is not None:
                return main, second, u'2+ grids in contact'
            second = self._second(main, cands)
            return main, second, u'parallel grids in contact, nearest to the element used'
        if len(touching) == 1:
            main = touching[0]
            return main, self._second(main, cands), u'1 grid in contact'
        if not cands:
            return None, None, u'no grid within the search radius'
        main = min(cands, key=lambda v: (v.ang, v.cdist))
        return main, self._second(main, cands), u'no grid in contact'

    # ------------------------------------------------------------ datums
    def datum_for(self, ei, m, main, second):
        """Datum for a dimension along m (from the main and second grids)."""
        n = perp(m)
        for vl in (main, second):
            if vl is not None and vl.native and line_angle(vl.d, n) <= self.exact:
                return Datum(dot(vl.p, m), [vl.grid], ref=vl.grid.reference(), how='grid')
        if main is not None and second is not None:
            x = C.intersect_lines(main.p, main.d, second.p, second.d)
            if x is not None and length(sub(x, ei.center)) <= self.radius:
                return Datum(dot(x, m), [main.grid, second.grid], x=x, how='intersection')
        for vl in (main, second):
            if vl is not None and line_angle(vl.d, n) <= self.angle_tol:
                x = C.intersect_lines(vl.p, vl.d, ei.center, m)
                if x is not None:
                    return Datum(dot(x, m), [vl.grid], x=x, how='grid crossing')
        return None

    def end_datum(self, ei, m, end_pt):
        """Datum for one end of a wall or beam: the grid closest to that end,
        roughly perpendicular to the element (within the angle tolerance)."""
        n = perp(m)
        best = None
        for g in self.grids:
            vl = vline_for(g, end_pt)
            if vl is None or line_angle(vl.d, n) > self.angle_tol:
                continue
            x = C.intersect_lines(vl.p, vl.d, ei.loc[0], m)
            if x is None:
                continue
            d = abs(dot(sub(x, end_pt), m))
            if d > self.radius:
                continue
            if vl.grid.kind == 'line':
                g_ = vl.grid
                t = dot(sub(x, g_.p), g_.d)
                if t < g_.t0 - self.radius or t > g_.t1 + self.radius:
                    continue
            if best is None or d < best[0]:
                best = (d, vl, x)
        if best is None:
            return None
        _, vl, x = best
        if vl.native and line_angle(vl.d, n) <= self.exact:
            return Datum(dot(vl.p, m), [vl.grid], ref=vl.grid.reference(), how='grid')
        return Datum(dot(x, m), [vl.grid], x=x, how='grid crossing')


# ===================================================================== building

class Builder(object):
    """Creates dimensions inside an open transaction and keeps what was made."""

    def __init__(self, doc, view, frame, settings, elements):
        self.doc, self.view, self.frame, self.S = doc, view, frame, settings
        self.scale = view.Scale or 100
        self.k = C.paper_to_ft(1.0, self.scale)       # model ft per mm on paper
        self.exact_cos = math.cos(math.radians(settings['exact_deg']))
        self.tol = settings['contact_tol_mm'] / C.MM_PER_FT
        self.zones = C.Zones()
        self.elements = elements
        self.created = []          # (dimension, m, t_line, mark, aux ids, element info, label)
        self.aux_style = None
        self._style_checked = False
        self.existing_keys = set()
        for d, mk in C.marked_dimensions(doc, view):
            if mk.get('key'):
                self.existing_keys.add(mk['key'])

    # ------------------------------------------------------------ helpers
    def aux_line(self, x, m):
        """Short helper detail line through x, perpendicular to m."""
        n = perp(m)
        h = C.paper_to_ft(AUX_LEN_PAPER_MM, self.scale) / 2.0
        a, b = self.frame.to3d(add(x, mul(n, -h))), self.frame.to3d(add(x, mul(n, h)))
        if not self._style_checked:     # first use, inside the transaction
            self._style_checked = True
            self.aux_style = _invisible_style(self.doc)
        dc = self.doc.Create.NewDetailCurve(self.view, DB.Line.CreateBound(a, b))
        if self.aux_style is not None:
            try:
                dc.LineStyle = self.aux_style
            except Exception:
                pass
        set_aux_mark(dc)
        return dc

    @property
    def style_warning(self):
        return self._style_checked and self.aux_style is None

    def datum_ref(self, datum, m, aux_ids):
        if datum.ref is not None:
            return datum.ref
        dc = self.aux_line(datum.x, m)
        aux_ids.append(C.eid(dc.Id))
        return dc.GeometryCurve.Reference

    def _side_ref(self, ei, m, side_ref, aux_ids):
        """(ref, s); a side without reference gets an invisible detail line."""
        if side_ref[0] is not None:
            return side_ref
        pt = add(ei.center, mul(m, side_ref[1] - dot(ei.center, m)))
        dc = self.aux_line(pt, m)
        aux_ids.append(C.eid(dc.Id))
        return (dc.GeometryCurve.Reference, side_ref[1])

    def _place(self, ei, m, s_lo, s_hi, base_t, side, row_mm):
        """Perpendicular position of the dimension line, shifted until it does
        not collide with other dimensions or elements. Returns (t, extra_mm)."""
        n = perp(m)
        half = C.paper_to_ft(self.S['zone_half_mm'], self.scale)
        step = C.paper_to_ft(self.S['collision_step_mm'], self.scale)
        margin = C.paper_to_ft(self.S['element_margin_mm'], self.scale)
        t = base_t + side * C.paper_to_ft(row_mm, self.scale)
        t0 = t
        for _ in range(12):
            if self.zones.overlaps(m, s_lo, s_hi, t - half, t + half):
                t += side * step
                continue
            hit = False
            for other in self.elements:
                if other is ei or not other.hull:
                    continue
                os0, os1 = other.span(m)
                if os1 < s_lo or os0 > s_hi:
                    continue
                ot0, ot1 = other.span(n)
                if ot0 - margin < t < ot1 + margin:
                    t = (ot1 + margin) if side > 0 else (ot0 - margin)
                    hit = True
            if not hit:
                break
        extra_mm = (t - t0) * side / self.k if self.k else 0.0
        return t, extra_mm

    def make(self, refs_s, m, t, label, mark, aux_ids, ei=None):
        """refs_s: [(reference, s)]. Creates the dimension along m at t."""
        refs_s = sorted(refs_s, key=lambda r: r[1])
        s_lo, s_hi = refs_s[0][1], refs_s[-1][1]
        if s_hi - s_lo < 1e-6:
            return None
        n = perp(m)
        p0 = self.frame.to3d(add(mul(m, s_lo), mul(n, t)))
        p1 = self.frame.to3d(add(mul(m, s_hi), mul(n, t)))
        ra = DB.ReferenceArray()
        for r, _ in refs_s:
            ra.Append(r)
        try:
            dim = self.doc.Create.NewDimension(self.view, DB.Line.CreateBound(p0, p1), ra)
        except Exception as ex:
            return 'Revit could not create it: %s' % ex
        if dim is None:
            return 'Revit could not create it'
        half = C.paper_to_ft(self.S['zone_half_mm'], self.scale)
        self.zones.add(m, s_lo, s_hi, t - half, t + half)
        mark.setdefault('corner_mm', 0.0)
        mark.update({'tool': 'AutoDim', 'v': 2, 'm': [m[0], m[1]], 'perp': t,
                     'scale': self.scale, 'aux': list(aux_ids)})
        C.set_mark(dim, mark)
        self.created.append((dim, m, t, mark, list(aux_ids), ei, label))
        return dim

    # ------------------------------------------------------------ element jobs
    def side_for(self, ei, m, other_datum):
        """Side of the dimension line: toward the grid of the other direction
        (same rule as v6), below / left by default."""
        n = perp(m)
        if other_datum is not None and other_datum.x is None and other_datum.grids:
            g = other_datum.grids[0]
            if g.kind == 'line':
                return 1 if dot(sub(g.p, ei.center), n) > 0 else -1
        if other_datum is not None and other_datum.x is not None:
            return 1 if dot(sub(other_datum.x, ei.center), n) > 0 else -1
        return -1

    def section(self, ei, m, datum, side, key):
        """Dimension across the element along m from datum. Returns a list of
        (status, text)."""
        if key in self.existing_keys:
            return [('skip', u'already dimensioned by this tool')]
        sides = section_refs(self.doc, self.view, self.frame, ei, m, self.exact_cos)
        n = perp(m)
        t_lo, t_hi = ei.span(n)
        base_t = t_hi if side > 0 else t_lo
        aux_ids = []
        mark = {'elem': ei.id, 'key': key, 'anchor': base_t, 'side': side}
        out = []
        if sides is None:
            if ei.cat == 'Wall':
                return [('skip', u'no faces found')]
            # round section: from the grid to the outer face, through a helper
            # line tangent to the circle on the side away from the grid
            s_lo, s_hi = ei.span(m)
            s_c, r = (s_lo + s_hi) / 2.0, (s_hi - s_lo) / 2.0
            sign = 1.0 if s_c >= datum.s - 1e-9 else -1.0
            s_edge = s_c + sign * r
            ref = self.datum_ref(datum, m, aux_ids)
            edge_pt = add(ei.center, mul(m, s_edge - dot(ei.center, m)))
            dc = self.aux_line(edge_pt, m)
            aux_ids.append(C.eid(dc.Id))
            refs = [(ref, datum.s), (dc.GeometryCurve.Reference, s_edge)]
            t, extra = self._place(ei, m, min(datum.s, s_edge), max(datum.s, s_edge), base_t, side, self.S['row1_mm'])
            mark.update({'row_mm': self.S['row1_mm'], 'extra_mm': extra})
            return [self._result(self.make(refs, m, t, u'round column, to outer face', mark, aux_ids, ei))]
        lo, hi, source = sides
        lo, hi = self._side_ref(ei, m, lo, aux_ids), self._side_ref(ei, m, hi, aux_ids)
        tol = self.tol
        s_d = datum.s
        if lo[1] - tol <= s_d <= hi[1] + tol:
            on_lo, on_hi = abs(s_d - lo[1]) <= tol, abs(s_d - hi[1]) <= tol
            ref = self.datum_ref(datum, m, aux_ids)
            if on_lo or on_hi:
                refs = [(ref, s_d), hi if on_lo else lo]
                t, extra = self._place(ei, m, min(r[1] for r in refs), max(r[1] for r in refs),
                                       base_t, side, self.S['row1_mm'])
                mark.update({'row_mm': self.S['row1_mm'], 'extra_mm': extra})
                out.append(self._result(self.make(refs, m, t, u'grid on face', mark, aux_ids, ei)))
            else:
                refs = [lo, (ref, s_d), hi]
                t, extra = self._place(ei, m, lo[1], hi[1], base_t, side, self.S['row1_mm'])
                mark.update({'row_mm': self.S['row1_mm'], 'extra_mm': extra})
                out.append(self._result(self.make(refs, m, t, u'grid inside', mark, aux_ids, ei)))
                row2 = self.S['row2_mm'] + max(0.0, extra)   # keep the gap if row 1 was pushed out
                t2, extra2 = self._place(ei, m, lo[1], hi[1], base_t, side, row2)
                mark2 = {'elem': ei.id, 'key': key + ':overall', 'anchor': base_t, 'side': side,
                         'row_mm': row2, 'extra_mm': extra2}
                out.append(self._result(self.make([lo, hi], m, t2, u'overall', mark2, [], ei)))
            return out
        # datum outside the element
        if ei.cat == 'Wall':
            ref = self.datum_ref(datum, m, aux_ids)
            refs = [(ref, s_d), lo, hi]
            label = u'grid outside, to faces'
        else:
            cref = center_reference(self.frame, ei, m, self.exact_cos)
            if cref is None:
                return [('skip', u'grid outside the element and the family has no center reference')]
            ref = self.datum_ref(datum, m, aux_ids)
            refs = [(ref, s_d), cref]
            label = u'grid outside, to center'
        s_vals = [r[1] for r in refs]
        t, extra = self._place(ei, m, min(s_vals), max(s_vals), base_t, side, self.S['row1_mm'])
        mark.update({'row_mm': self.S['row1_mm'], 'extra_mm': extra})
        return [self._result(self.make(refs, m, t, label, mark, aux_ids, ei))]

    def end(self, ei, m, which, datum, side, key, end_face):
        """One end of a wall or beam: datum to the end face (or to an
        invisible line at the visible end when end_face is ('aux', s))."""
        if key in self.existing_keys:
            return ('skip', u'already dimensioned by this tool')
        if abs(datum.s - end_face[1]) <= self.tol:
            return ('skip', u'grid on the %s end, nothing to dimension' % which)
        n = perp(m)
        t_lo, t_hi = ei.span(n)
        base_t = t_hi if side > 0 else t_lo
        aux_ids = []
        ref = self.datum_ref(datum, m, aux_ids)
        face = end_face
        if face[0] == 'aux':
            pt = ei.loc[0] if which == 'start' else ei.loc[1]
            dc = self.aux_line(pt, m)
            aux_ids.append(C.eid(dc.Id))
            face = (dc.GeometryCurve.Reference, face[1])
        refs = [(ref, datum.s), face]
        s_vals = [r[1] for r in refs]
        t, extra = self._place(ei, m, min(s_vals), max(s_vals), base_t, side, self.S['row1_mm'])
        mark = {'elem': ei.id, 'key': key, 'anchor': base_t, 'side': side,
                'row_mm': self.S['row1_mm'], 'extra_mm': extra}
        return self._result(self.make(refs, m, t, u'%s end' % which, mark, aux_ids, ei))

    @staticmethod
    def _result(r):
        if r is None:
            return ('skip', u'zero length')
        if isinstance(r, str) or isinstance(r, type(u'')):
            return ('error', r)
        return ('ok', u'')


def set_aux_mark(dc):
    C.set_mark(dc, {'tool': 'AutoDimAux', 'v': 1})


HELPER_STYLE = u'BA AutoDim Helper'


def _invisible_style(doc):
    """Line style of the helper detail lines. Revit hides a dimension whose
    end references are lines of the <Invisible lines> style, so the helper
    lines use a thin black style of their own, kept very short (they sit in
    the gap at the foot of the witness line)."""
    try:
        lines = DB.Category.GetCategory(doc, DB.BuiltInCategory.OST_Lines)
        for sc in lines.SubCategories:
            if sc.Name == HELPER_STYLE:
                return sc.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
        sc = doc.Settings.Categories.NewSubcategory(lines, HELPER_STYLE)
        sc.LineColor = DB.Color(0, 0, 0)
        sc.SetLineWeight(1, DB.GraphicsStyleType.Projection)
        return sc.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
    except Exception:
        return None


# ===================================================================== element run

def is_round(builder, ei):
    """True when the element has no pair of parallel faces or planes (round
    section). Cached on the element info."""
    if getattr(ei, 'round', None) is None:
        try:
            ei.round = (ei.cat != 'Wall' and
                        section_refs(builder.doc, builder.view, builder.frame, ei, ei.e1,
                                     builder.exact_cos) is None)
        except Exception:
            ei.round = False
    return ei.round


def dimension_element(builder, planner, ei, pending_ends):
    """Dimensions one element. Returns [(status, text)] and appends ends
    without a face to pending_ends."""
    results = []
    main, second, case = planner.choose(ei)
    if main is None:
        return [('skip', case)], case
    e1, e2 = ei.e1, perp(ei.e1)
    if ei.linear:
        jobs = [('section', e2)]
    else:
        jobs = [('section', e1), ('section', e2)]

    d1 = planner.datum_for(ei, e1, main, second)
    d2 = planner.datum_for(ei, e2, main, second)
    datums = {C.dir_key(e1): d1, C.dir_key(e2): d2}

    # round columns: one dimension only, to the most vertical grid, so the
    # dimension line (and its value) is the most horizontal in the view
    if not ei.linear and is_round(builder, ei):
        usable = [m for m in (e1, e2) if datums[C.dir_key(m)] is not None]
        if usable:
            jobs = [('section', max(usable, key=lambda m: abs(m[0])))]
    # side of each dimension line: toward the grid used for the other direction
    sides = {C.dir_key(e1): builder.side_for(ei, e1, d2), C.dir_key(e2): builder.side_for(ei, e2, d1)}

    for kind, m in jobs:
        datum = datums[C.dir_key(m)]
        side = sides[C.dir_key(m)]
        key = u'%d:section:%s' % (ei.id, C.dir_key(m))
        if datum is None:
            results.append(('skip', u'no usable grid for the direction at %.1f deg' % C.dir_key(m)))
            continue
        for status, text in builder.section(ei, m, datum, side, key):
            results.append((status, (u'%s, %s' % (datum.how, text)) if text else datum.how))

    if ei.linear:
        m = e1
        exact_cos = builder.exact_cos
        faces = faces_along(builder.doc, builder.view, builder.frame, ei.elem, m, exact_cos)
        a, b = ei.loc
        s_a, s_b = dot(a, m), dot(b, m)
        side = sides[C.dir_key(m)]
        reach = END_SEARCH_MM / C.MM_PER_FT
        for which, pt, s_end in (('start', a, s_a), ('end', b, s_b)):
            datum = planner.end_datum(ei, m, pt)
            key = u'%d:%s:%s' % (ei.id, which, C.dir_key(m))
            if datum is None:
                results.append(('skip', u'%s end: no grid near this end' % which))
                continue
            # the outermost face facing along the element, if it is near the end of
            # the location line (walls stick out or are cut back at joins)
            face = None
            if faces:
                f = faces[0] if s_end <= (s_a + s_b) / 2.0 else faces[-1]
                if abs(f[1] - s_end) <= reach:
                    face = f
            if face is None:
                pending_ends.append((ei, m, which, datum, side, key, s_end))
                results.append(('ask', u'%s end has no face (joined element)' % which))
                continue
            status, text = builder.end(ei, m, which, datum, side, key, face)
            results.append((status, u'%s end, %s%s' % (which, datum.how, (u', ' + text) if text else u'')))
    return results, case
