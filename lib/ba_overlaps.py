# -*- coding: utf-8 -*-
"""Legibility check after Auto Dimensions: what the tool created that
overlaps something else in the view.

Counted (Luis: everything that hurts legibility):
- a value of a dimension over another value, a tag, a step tag or a text
  note;
- a value over the line of another dimension;
- a tag or step tag over a dimension line, a value, another tag or a text
  note;
- a value, a tag, a step tag or a dimension line over a grid head.
Lines that only cross other lines are normal in a drawing and not counted.
At least one of the two items must have been created in this run.
"""
import math

import Autodesk.Revit.DB as DB

import ba_autodim_common as C
from ba_autodim_common import perp, dot

THIN_MM = 0.15


def _aabb(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _rect_from_bbox(elem, views, frame):
    for v in views:
        try:
            bb = elem.get_BoundingBox(v)
        except Exception:
            bb = None
        if bb is None:
            continue
        xf = bb.Transform if bb.Transform is not None else DB.Transform.Identity
        pts = []
        for x in (bb.Min.X, bb.Max.X):
            for y in (bb.Min.Y, bb.Max.Y):
                pts.append(frame.to2d(xf.OfPoint(DB.XYZ(x, y, bb.Min.Z))))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return None


_HEAD_MM = {}


def _head_radius_mm(doc, grid):
    """Half size of the grid head family, in mm on paper (cached per type)."""
    try:
        gt = doc.GetElement(grid.GetTypeId())
        sid = gt.get_Parameter(DB.BuiltInParameter.GRID_HEAD_TAG).AsElementId()
        key = C.eid(sid)
    except Exception:
        return 6.0
    if key in _HEAD_MM:
        return _HEAD_MM[key]
    r = 6.0
    try:
        sym = doc.GetElement(sid)
        fd = doc.EditFamily(sym.Family)
        try:
            pts = []
            for c in DB.FilteredElementCollector(fd).OfClass(DB.CurveElement):
                pts += list(c.GeometryCurve.Tessellate())
            if pts:
                xs = [p.X for p in pts]
                ys = [p.Y for p in pts]
                r = max(max(xs) - min(xs), max(ys) - min(ys)) / 2.0 * C.MM_PER_FT
        finally:
            fd.Close(False)
    except Exception:
        pass
    _HEAD_MM[key] = r
    return r


def _grid_heads(doc, view, frame, scale):
    """Octagons around the visible grid heads: the circle sits beyond the end
    of the grid line, tangent to it."""
    out = []
    for g in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.Grid):
        try:
            crv = None
            curves = g.GetCurvesInView(DB.DatumExtentType.ViewSpecific, view)
            if curves and curves.Count > 0:
                crv = curves[0]
            crv = crv or g.Curve
        except Exception:
            continue
        r = C.paper_to_ft(_head_radius_mm(doc, g), scale)
        for end, par in ((DB.DatumEnds.End0, 0.0), (DB.DatumEnds.End1, 1.0)):
            try:
                if not g.IsBubbleVisibleInView(end, view):
                    continue
                p = crv.Evaluate(par, True)
                tan = crv.ComputeDerivatives(par, True).BasisX.Normalize()
                if par == 0.0:
                    tan = tan.Negate()
                c = C.add(frame.to2d(p), C.mul(C.unit(frame.vec2d(tan)) or (0.0, 0.0), r))
            except Exception:
                continue
            octo = [C.add(c, (r * math.cos(k * math.pi / 4.0), r * math.sin(k * math.pi / 4.0)))
                    for k in range(8)]
            out.append((C.eid(g.Id), 'head', octo))
    return out


def collect(doc, view, frame, settings, widths=None):
    """[(element id, kind, polygon)] with kind in 'value', 'line', 'tag',
    'step', 'note'."""
    scale = view.Scale or 100
    thin = C.paper_to_ft(THIN_MM, scale)
    views = [view]
    try:
        ov = doc.GetElement(C.owner_view_id(view))
        if ov is not None:
            views.append(ov)
    except Exception:
        pass
    out = []
    for d in C.owned_by_view(doc, view, DB.Dimension):
        try:
            crv = d.Curve
            if not isinstance(crv, DB.Line):
                continue
            m = C.unit(frame.vec2d(crv.Direction))
            if m is None:
                continue
            i = C.eid(d.Id)
            for p in C.text_boxes(d, frame, m, settings, scale, widths):
                out.append((i, 'value', p))
            ends = [x for _, lo, hi, _ in C._segments(d, frame, m) for x in (lo, hi)]
            if ends:
                n = perp(m)
                t = dot(frame.to2d(crv.Origin), n)
                out.append((i, 'line', C.rect_poly(m, n, min(ends), t - thin, max(ends), t + thin)))
        except Exception:
            continue
    small = C.paper_to_ft(1.5, scale)
    for tag in C.owned_by_view(doc, view, DB.IndependentTag):
        mk = C.get_mark(tag) or {}
        r = None
        if mk.get('rect'):
            x0, y0, x1, y1 = mk['rect']
            r = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        elif not tag.HasLeader:
            r = _rect_from_bbox(tag, views, frame)
        else:
            # the box of a tag with leader includes the leader: keep only a
            # small square at the head
            try:
                h = frame.to2d(tag.TagHeadPosition)
                r = [(h[0] - small, h[1] - small), (h[0] + small, h[1] - small),
                     (h[0] + small, h[1] + small), (h[0] - small, h[1] + small)]
            except Exception:
                r = None
        if r:
            out.append((C.eid(tag.Id), 'tag', r))
    for note in C.owned_by_view(doc, view, DB.TextNote):
        r = _rect_from_bbox(note, views, frame)
        if r:
            out.append((C.eid(note.Id), 'note', r))
    out += _grid_heads(doc, view, frame, scale)
    for fi in C.owned_by_view(doc, view, DB.FamilyInstance):
        mk = C.get_mark(fi) or {}
        try:
            generic = fi.Category is not None and C.eid(fi.Category.Id) == int(DB.BuiltInCategory.OST_GenericAnnotation)
        except Exception:
            generic = False
        if mk.get('tool') == 'AutoStep' or generic:
            r = _rect_from_bbox(fi, views, frame)
            if r:
                out.append((C.eid(fi.Id), 'step', r))
    return out


COUNTS = {
    ('value', 'value'), ('value', 'tag'), ('value', 'step'), ('value', 'note'), ('value', 'line'),
    ('tag', 'line'), ('tag', 'tag'), ('tag', 'step'), ('tag', 'note'),
    ('step', 'line'), ('step', 'step'), ('step', 'note'),
    ('value', 'head'), ('tag', 'head'), ('step', 'head'), ('line', 'head'),
}

LABEL = {'value': u'value', 'line': u'dimension line', 'tag': u'tag', 'step': u'step tag',
         'note': u'text note', 'head': u'grid head'}


def find(doc, view, frame, settings, created_ids, widths=None):
    """[(id a, what a, id b, what b)] for the overlaps that involve at least
    one element of created_ids, each pair once."""
    items = collect(doc, view, frame, settings, widths)
    boxes = [(i, k, p, _aabb(p)) for i, k, p in items]
    created = set(created_ids)
    seen, out = set(), []
    for x in range(len(boxes)):
        ia, ka, pa, ba = boxes[x]
        for y in range(x + 1, len(boxes)):
            ib, kb, pb, bb = boxes[y]
            if ia == ib:
                continue
            if ia not in created and ib not in created:
                continue
            if (ka, kb) not in COUNTS and (kb, ka) not in COUNTS:
                continue
            if ba[2] <= bb[0] or bb[2] <= ba[0] or ba[3] <= bb[1] or bb[3] <= ba[1]:
                continue
            if not C.polys_overlap(pa, pb):
                continue
            key = (min(ia, ib), max(ia, ib))
            if key in seen:
                continue
            seen.add(key)
            out.append((ia, LABEL[ka], ib, LABEL[kb]))
    return out


def print_report(output, doc, rows):
    """Table with a magnifier link (selects both elements and zooms) per row."""
    if not rows:
        output.print_md(u'**No overlaps found** between what was created and the rest of the view.')
        return
    output.print_md(u'### Overlaps to check (%d)' % len(rows))
    output.print_md(u'Click the magnifier to select both elements and zoom to them.')
    table = []
    for ia, wa, ib, wb in rows:
        ids = [DB.ElementId(_i64(ia)), DB.ElementId(_i64(ib))]
        table.append([output.linkify(ids), u'%s of %s' % (wa, _name(doc, ia)),
                      u'%s of %s' % (wb, _name(doc, ib))])
    output.print_table(table, columns=[u'Zoom', u'Overlaps', u'With'])


def _i64(i):
    try:
        from System import Int64
        return Int64(i)
    except Exception:
        return i


def _name(doc, i):
    try:
        e = doc.GetElement(DB.ElementId(_i64(i)))
        cat = e.Category.Name if e.Category else e.GetType().Name
        return u'%s %d' % (cat, i)
    except Exception:
        return str(i)
