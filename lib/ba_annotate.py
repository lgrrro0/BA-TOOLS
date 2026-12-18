# -*- coding: utf-8 -*-
"""Annotate options of Auto Dimensions: spot elevations on sloped slabs and
break lines where the crop of the view cuts the model.

Spot elevations (Luis, 2026-12-18): slabs only for now. One "High Point" and
one "Low Point" spot elevation per sloped structural slab, at the highest and
lowest point of its top inside the crop. Leader at 45 degrees toward the
inside of the slab, then horizontal. A slab that already has a high (low)
point spot elevation in the view keeps it.

Break lines (option A): every crop edge that cuts slabs, walls, beams or
foundations gets G-Break Line instances. The edge is split between the cut
elements so each instance carries one break symbol centered, as far as
possible, on its element; instances touch so the line looks continuous, and
none is longer than the max length in Settings. Stretches where only a slab
is cut get extra symbols so no instance passes that length. The line sits
inside the crop at half the symbol plus a margin, so the whole symbol shows;
its white space faces the crop edge. Edges that already have break lines are
left alone.
"""
import math

import Autodesk.Revit.DB as DB

import ba_autodim_common as C
import ba_autodim as AD
import ba_autoslab as AS
from ba_autodim_common import dot, add, sub, mul, perp

BREAK_FAMILY = u'G-Break Line'
HIGH_KEY = u'High Point'
LOW_KEY = u'Low Point'
LEVEL_TOL_FT = 0.5 / 12.0


# ====================================================================== spot elevations

def spot_types(doc):
    """(high type, low type) by name, None when missing."""
    high = low = None
    for t in DB.FilteredElementCollector(doc).OfClass(DB.SpotDimensionType):
        try:
            if t.StyleType != DB.DimensionStyleType.SpotElevation:
                continue
        except Exception:
            pass
        p = t.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
        name = p.AsString() if p else u''
        if high is None and HIGH_KEY.lower() in name.lower():
            high = t
        if low is None and LOW_KEY.lower() in name.lower() and u'slab' not in name.lower():
            low = t
    if low is None:
        for t in DB.FilteredElementCollector(doc).OfClass(DB.SpotDimensionType):
            p = t.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
            if p and LOW_KEY.lower() in (p.AsString() or u'').lower():
                low = t
                break
    return high, low


def _existing_spots(doc, view):
    """{floor id: set('high', 'low')} of the spot elevations in the view."""
    out = {}
    for s in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.SpotDimension):
        try:
            t = doc.GetElement(s.GetTypeId())
            p = t.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
            name = (p.AsString() or u'').lower() if p else u''
            kinds = set()
            if HIGH_KEY.lower() in name:
                kinds.add('high')
            if LOW_KEY.lower() in name:
                kinds.add('low')
            mk = C.get_mark(s) or {}
            if mk.get('tool') == 'AutoSpot':
                kinds.add(mk.get('kind'))
            for r in s.References:
                out.setdefault(C.eid(r.ElementId), set()).update(kinds)
        except Exception:
            continue
    return out


def _extremes(si, crop):
    """((z, point, face, ref, inner point) highest, same lowest) of the top of
    a slab inside the crop."""
    hi = lo = None
    try:
        refs = list(DB.HostObjectUtils.GetTopFaces(si.elem))
    except Exception:
        refs = []
    for r in refs:
        f = si.elem.GetGeometryObjectFromReference(r)
        if f is None:
            continue
        try:
            mesh = f.Triangulate()
        except Exception:
            continue
        pts = [mesh.Vertices[i] for i in range(mesh.Vertices.Count)]
        if not pts:
            continue
        cx = sum(p.X for p in pts) / len(pts)
        cy = sum(p.Y for p in pts) / len(pts)
        cz = sum(p.Z for p in pts) / len(pts)
        center = DB.XYZ(cx, cy, cz)
        for p in pts:
            if crop and not AS.point_in_poly(si.frame.to2d(p), crop):
                continue
            item = (p.Z, p, f, r, center)
            if hi is None or p.Z > hi[0]:
                hi = item
            if lo is None or p.Z < lo[0]:
                lo = item
    return hi, lo


def _on_face(face, p, toward):
    """A point of the face a little inside from a vertex."""
    q = DB.XYZ(p.X + (toward.X - p.X) * 0.02, p.Y + (toward.Y - p.Y) * 0.02, p.Z + (toward.Z - p.Z) * 0.02)
    try:
        res = face.Project(q)
        if res is not None:
            return res.XYZPoint
    except Exception:
        pass
    return p


def _at_z(frame, p2, z):
    q = frame.to3d(p2)
    return DB.XYZ(q.X, q.Y, z)


def place_spots(doc, view, frame, settings, slabs, crop):
    """Inside an open transaction. Returns [(slab, status, text)]."""
    scale = view.Scale or 100
    high_t, low_t = spot_types(doc)
    existing = _existing_spots(doc, view)
    diag = C.paper_to_ft(settings['spot_diag_mm'], scale)
    shoulder = C.paper_to_ft(settings['spot_shoulder_mm'], scale)
    out = []
    for si in slabs:
        if not si.sloped:
            continue
        hi, lo = _extremes(si, crop)
        if hi is None or lo is None or hi[0] - lo[0] < LEVEL_TOL_FT:
            out.append((si, 'skip', u'spot elevations: no slope inside the crop'))
            continue
        done = existing.get(si.id, set())
        for kind, item, type_ in (('high', hi, high_t), ('low', lo, low_t)):
            if kind in done:
                out.append((si, 'skip', u'%s point spot elevation already there' % kind))
                continue
            if type_ is None:
                out.append((si, 'skip', u'no spot elevation type with "%s" in its name'
                            % (HIGH_KEY if kind == 'high' else LOW_KEY)))
                continue
            z, p, face, ref, center = item
            origin = _on_face(face, p, center)
            o2 = frame.to2d(origin)
            inward = sub(si.center or o2, o2)
            sx = 1.0 if inward[0] >= 0 else -1.0
            sy = 1.0 if inward[1] >= 0 else -1.0
            d = (sx / math.sqrt(2.0), sy / math.sqrt(2.0))
            bend2 = add(o2, mul(d, diag))
            end2 = add(bend2, (sx * shoulder, 0.0))
            try:
                spot = doc.Create.NewSpotElevation(view, ref, origin, _at_z(frame, bend2, origin.Z),
                                                   _at_z(frame, end2, origin.Z), origin, True)
                spot.ChangeTypeId(type_.Id)
                C.set_mark(spot, {'tool': 'AutoSpot', 'v': 1, 'elem': si.id, 'kind': kind})
                out.append((si, 'ok', u'%s point spot elevation' % kind))
            except Exception as ex:
                out.append((si, 'error', u'%s point spot elevation: %s' % (kind, ex)))
    return out


# ====================================================================== break lines

def break_symbol(doc):
    for s in DB.FilteredElementCollector(doc).OfClass(DB.FamilySymbol):
        try:
            if s.FamilyName == BREAK_FAMILY:
                return s
        except Exception:
            continue
    return None


def _param(elem, name):
    try:
        return elem.LookupParameter(name)
    except Exception:
        return None


def break_offset_ft(symbol, scale, settings):
    """Distance from the crop edge to the break line: half the symbol plus
    the margin. The family sizes the symbol from its View Scale parameter:
    width = Jag Width / (View Scale / 1') * 2 / 3, height = width."""
    jag = 0.125 / 12.0
    p = _param(symbol, u'Jag Width')
    if p is not None and p.HasValue:
        jag = p.AsDouble()
    symb = jag * scale * 2.0 / 3.0
    return symb / 2.0 + C.paper_to_ft(settings['break_margin_mm'], scale), symb


def _poly_intervals(a, d, length_, poly):
    """[(u0, u1)] where the segment a + u*d, 0 <= u <= length_, is inside the
    polygon (even odd rule)."""
    n = perp(d)
    us = []
    cnt = len(poly)
    for i in range(cnt):
        p, q = poly[i], poly[(i + 1) % cnt]
        sp, sq = dot(sub(p, a), n), dot(sub(q, a), n)
        if (sp > 0) == (sq > 0):
            continue
        k = sp / (sp - sq)
        x = add(p, mul(sub(q, p), k))
        us.append(dot(sub(x, a), d))
    us.sort()
    out = []
    for i in range(0, len(us) - 1, 2):
        u0, u1 = max(us[i], 0.0), min(us[i + 1], length_)
        if u1 > u0:
            out.append((u0, u1))
    return out


def _subtract(intervals, holes):
    out = list(intervals)
    for h0, h1 in holes:
        nxt = []
        for a, b in out:
            if h1 <= a or h0 >= b:
                nxt.append((a, b))
                continue
            if h0 > a:
                nxt.append((a, h0))
            if h1 < b:
                nxt.append((h1, b))
        out = nxt
    return out


def _merge(intervals, gap=0.0):
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1] + gap:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


CUT_CATEGORIES = [
    (DB.BuiltInCategory.OST_Floors, 'Slab'),
    (DB.BuiltInCategory.OST_Walls, 'Wall'),
    (DB.BuiltInCategory.OST_StructuralFraming, 'Framing'),
    (DB.BuiltInCategory.OST_StructuralFoundation, 'Foundation'),
]


def _cut_shapes(doc, view, frame):
    """[(id, kind, [polygons], [holes])] of the elements that can be cut."""
    out = []
    for bic, kind in CUT_CATEGORIES:
        for el in DB.FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType():
            if AD.is_nested(el):
                continue
            if kind == 'Slab':
                if not isinstance(el, DB.Floor) or not AS.is_structural(el):
                    continue
                loops = AS._sketch_loops(doc, el, frame)
                if not loops:
                    continue
                loops.sort(key=lambda l: -abs(AS.poly_area(l)))
                out.append((C.eid(el.Id), kind, [loops[0]], loops[1:]))
            else:
                ei = AD.build_element(el, kind, view, frame)
                if ei.hull and len(ei.hull) >= 3:
                    out.append((ei.id, kind, [ei.hull], []))
    return out


def _symbol_points(stretch, others, max_len, min_gap):
    """Break symbol positions along one covered stretch of an edge."""
    c0, c1 = stretch
    pts = sorted((a + b) / 2.0 for a, b in others if c0 <= (a + b) / 2.0 <= c1)
    merged = []
    for p in pts:
        if merged and p - merged[-1][-1] < min_gap:
            merged[-1].append(p)
        else:
            merged.append([p])
    pts = [sum(g) / len(g) for g in merged]
    if not pts:
        pts = [(c0 + c1) / 2.0]
    # no instance longer than max_len: add symbols where only the slab is cut
    changed = True
    while changed:
        changed = False
        bounds = [c0] + pts + [c1]
        for i in range(len(bounds) - 1):
            a, b = bounds[i], bounds[i + 1]
            limit = max_len / 2.0 if (i == 0 or i == len(bounds) - 2) else max_len
            if b - a > limit * 0.999:
                pts.append((a + b) / 2.0)
                pts.sort()
                changed = True
                break
    return pts


def _segments(stretch, pts, half_symbol, max_len):
    """Touching segments, each holding one symbol, centered on it when the
    neighbors allow. No segment is longer than max_len: a longer one is
    split in equal parts (each part gets its own symbol)."""
    c0, c1 = stretch
    segs = []
    b_prev = c0
    for i, p in enumerate(pts):
        if i == len(pts) - 1:
            b = c1
        else:
            nxt = pts[i + 1]
            keep = max(half_symbol * 2.0, 0.25 * (nxt - p))
            want = 2.0 * p - b_prev
            b = min(max(want, p + keep), max(nxt - keep, p + keep))
            b = min(b, c1)
        if b > b_prev:
            segs.append((b_prev, b))
        b_prev = b
    out = []
    for a, b in segs:
        k = int(math.ceil((b - a) / max_len - 1e-9)) if b - a > max_len else 1
        step = (b - a) / k
        for j in range(k):
            out.append((a + j * step, a + (j + 1) * step))
    return out


def _edge_has_breaks(doc, view, frame, a, d, n_out, length_, offset):
    for fi in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.FamilyInstance):
        try:
            if fi.Symbol.FamilyName != BREAK_FAMILY:
                continue
            crv = fi.Location.Curve
        except Exception:
            continue
        p, q = frame.to2d(crv.GetEndPoint(0)), frame.to2d(crv.GetEndPoint(1))
        dist = max(abs(dot(sub(p, a), n_out)), abs(dot(sub(q, a), n_out)))
        if dist > offset * 3.0 + C.paper_to_ft(3.0, view.Scale or 100):
            continue
        u0, u1 = sorted((dot(sub(p, a), d), dot(sub(q, a), d)))
        if u1 > 0 and u0 < length_:
            return True
    return False


def place_breaks(doc, view, frame, settings, crop):
    """Inside an open transaction. Returns [(status, text)]."""
    scale = view.Scale or 100
    if not crop:
        return [('skip', u'break lines: the view has no crop region')]
    sym = break_symbol(doc)
    if sym is None:
        return [('skip', u'break lines: family "%s" is not loaded' % BREAK_FAMILY)]
    if not sym.IsActive:
        sym.Activate()
        doc.Regenerate()
    offset, symb = break_offset_ft(sym, scale, settings)
    max_len = settings['break_max_m'] * 1000.0 / C.MM_PER_FT
    min_gap = C.paper_to_ft(settings['break_min_gap_mm'], scale)
    nudge = C.paper_to_ft(0.2, scale)
    shapes = _cut_shapes(doc, view, frame)
    ccw = AS.poly_area(crop) > 0
    out = []
    cnt = len(crop)
    for i in range(cnt):
        a, b = crop[i], crop[(i + 1) % cnt]
        d = C.unit(sub(b, a))
        if d is None:
            continue
        L = C.length(sub(b, a))
        if L < offset * 4:
            continue
        # outward normal: right of the edge on a counter clockwise polygon
        n_out = (d[1], -d[0]) if ccw else (-d[1], d[0])
        probe = add(a, mul(n_out, -nudge))    # just inside the crop
        others, every = [], []
        for eid_, kind, polys, holes in shapes:
            iv = []
            for poly in polys:
                iv += _poly_intervals(probe, d, L, poly)
            hv = []
            for h in holes:
                hv += _poly_intervals(probe, d, L, h)
            iv = _subtract(iv, hv)
            # cut means the element goes on beyond the edge too
            outside = []
            for poly in polys:
                outside += _poly_intervals(add(a, mul(n_out, nudge)), d, L, poly)
            iv = [x for x in iv if any(not (o1 <= x[0] or o0 >= x[1]) for o0, o1 in outside)]
            if not iv:
                continue
            every += iv
            if kind != 'Slab':
                others += iv
        if not every:
            continue
        if _edge_has_breaks(doc, view, frame, a, d, n_out, L, offset):
            out.append(('skip', u'edge %d already has break lines' % (i + 1)))
            continue
        made = 0
        for stretch in _merge(every, min_gap):
            pts = _symbol_points(stretch, others, max_len, min_gap)
            for u0, u1 in _segments(stretch, pts, symb / 2.0, max_len):
                if u1 - u0 < symb * 1.05:
                    continue
                # the family puts its white space on its left: line drawn so
                # that the left side faces the crop edge
                s0 = add(a, add(mul(d, u0), mul(n_out, -offset)))
                s1 = add(a, add(mul(d, u1), mul(n_out, -offset)))
                start, end = s0, s1
                if dot(perp(d), n_out) < 0:
                    start, end = s1, s0
                try:
                    line = DB.Line.CreateBound(frame.to3d(start), frame.to3d(end))
                    fi = doc.Create.NewFamilyInstance(line, sym, view)
                    pv = _param(fi, u'View Scale')
                    if pv is not None and not pv.IsReadOnly:
                        pv.Set(1.0 / scale)
                    pw = _param(fi, u'White Space Depth')
                    if pw is not None and not pw.IsReadOnly:
                        pw.Set(offset + C.paper_to_ft(0.5, scale))
                    C.set_mark(fi, {'tool': 'AutoBreak', 'v': 1, 'n': [n_out[0], n_out[1]],
                                    'edge_s': dot(a, n_out), 'scale': scale})
                    made += 1
                except Exception as ex:
                    out.append(('error', u'edge %d: %s' % (i + 1, ex)))
        if made:
            out.append(('ok', u'edge %d: %d break lines' % (i + 1, made)))
    if not out:
        out.append(('skip', u'break lines: the crop cuts no slab, wall, beam or foundation'))
    return out


def refresh_breaks(doc, view, frame, settings):
    """After a scale change: symbol size and distance to the crop edge.
    Inside an open transaction. Returns the number of break lines updated."""
    scale = view.Scale or 100
    sym = break_symbol(doc)
    if sym is None:
        return 0
    offset, symb = break_offset_ft(sym, scale, settings)
    n_done = 0
    for fi in C.owned_by_view(doc, view, DB.FamilyInstance):
        mk = C.get_mark(fi) or {}
        if mk.get('tool') != 'AutoBreak' or mk.get('scale') == scale:
            continue
        try:
            n = (mk['n'][0], mk['n'][1])
            crv = fi.Location.Curve
            p = frame.to2d(crv.GetEndPoint(0))
            s_now = dot(p, n)
            s_new = mk['edge_s'] - offset
            v = mul(n, s_new - s_now)
            fi.Location.Move(frame.vec3d(v))
            pv = _param(fi, u'View Scale')
            if pv is not None and not pv.IsReadOnly:
                pv.Set(1.0 / scale)
            pw = _param(fi, u'White Space Depth')
            if pw is not None and not pw.IsReadOnly:
                pw.Set(offset + C.paper_to_ft(0.5, scale))
            mk['scale'] = scale
            C.set_mark(fi, mk)
            n_done += 1
        except Exception:
            continue
    return n_done
