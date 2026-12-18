# -*- coding: utf-8 -*-
"""Annotation Audit: legibility of every annotation of a view, made by the
BA tools or not.

1. Annotation over annotation. Texts and symbols (dimension values, tags,
   text notes, spot elevations and slopes, generic annotations such as Auto
   Step Tags, detail symbols, grid heads, section heads and elevation marks)
   are checked against each other and against lines (dimension lines,
   leaders, detail lines, line based detail items such as break lines, grid
   lines and callout boundaries; grid lines are not counted, only grid
   heads). Lines that only cross lines
   are normal in a drawing and not reported.
2. Annotation over model. The view is exported as an image with every
   annotation hidden (inside a transaction group that is rolled back, so the
   view is not changed). For each text or symbol the share of dark pixels
   under it is measured: above the threshold in Settings the model makes it
   hard to read. Texts with an opaque background are reported too, since they
   hide the model under them.

Boxes of tags with a leader are taken from the side of the tag away from
the leader; boxes of spot elevations with a leader from their text position.
"""
import math
import os
import tempfile
import shutil

import clr
clr.AddReference('System.Drawing')
import System
from System.Collections.Generic import List
from System.Runtime.InteropServices import Marshal

import Autodesk.Revit.DB as DB

import ba_autodim_common as C
import ba_overlaps as OV
from ba_autodim_common import perp, dot, add, sub, mul

THIN_MM = 0.15
MARK_MM = 4.0          # half size of a section head (paper)

TEXT = {'value', 'tag', 'note', 'spot', 'generic', 'head', 'mark'}
LINE = {'dimline', 'leader', 'detail', 'section', 'callout'}
LABEL = {'value': u'dimension value', 'tag': u'tag', 'note': u'text note', 'spot': u'spot elevation/slope',
         'generic': u'annotation symbol', 'head': u'grid head', 'mark': u'view mark',
         'dimline': u'dimension line', 'leader': u'leader', 'detail': u'detail line',
         'gridline': u'grid line', 'section': u'section line', 'callout': u'callout boundary'}


# ====================================================================== geometry helpers

def _aabb(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _box(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _thin(a, b, half):
    d = C.unit(sub(b, a))
    if d is None:
        return None
    n = perp(d)
    return [add(a, mul(n, -half)), add(b, mul(n, -half)), add(b, mul(n, half)), add(a, mul(n, half))]


def _bbox2d(elem, views, frame):
    r = OV._rect_from_bbox(elem, views, frame)
    return _aabb(r) if r else None


def _views_for(doc, view):
    views = [view]
    try:
        ov = doc.GetElement(C.owner_view_id(view))
        if ov is not None and C.eid(ov.Id) != C.eid(view.Id):
            views.append(ov)
    except Exception:
        pass
    return views


def _owned(doc, view, cls):
    """View specific elements of the view (or of its parent, for a dependent
    view), visible or temporarily hidden."""
    return list(C.owned_by_view(doc, view, cls))


def _visible(doc, view, cls=None, bic=None):
    col = DB.FilteredElementCollector(doc, view.Id)
    if cls is not None:
        col = col.OfClass(cls)
    if bic is not None:
        col = col.OfCategory(bic)
    return list(col.WhereElementIsNotElementType())


# ====================================================================== collect

def _tag_items(tag, views, frame, thin, small):
    """Head box and leader of a tag."""
    out = []
    i = C.eid(tag.Id)
    mk = C.get_mark(tag) or {}
    try:
        h = frame.to2d(tag.TagHeadPosition)
    except Exception:
        h = None
    bb = _bbox2d(tag, views, frame)
    if mk.get('rect'):
        x0, y0, x1, y1 = mk['rect']
        out.append((i, 'tag', _box(x0, y0, x1, y1)))
    elif bb and (not tag.HasLeader or h is None):
        out.append((i, 'tag', _box(*bb)))
    elif bb:
        # the box includes the leader: keep the side of the head away from it
        hx = max(min(h[0] - bb[0], bb[2] - h[0]), small)
        hy = max(min(h[1] - bb[1], bb[3] - h[1]), small)
        out.append((i, 'tag', _box(h[0] - hx, h[1] - hy, h[0] + hx, h[1] + hy)))
    if tag.HasLeader and h is not None:
        try:
            refs = list(tag.GetTaggedReferences())
        except Exception:
            refs = []
        for r in refs:
            pts = []
            try:
                if tag.LeaderEndCondition == DB.LeaderEndCondition.Free:
                    pts.append(frame.to2d(tag.GetLeaderEnd(r)))
            except Exception:
                pass
            try:
                if tag.HasLeaderElbow(r):
                    pts.append(frame.to2d(tag.GetLeaderElbow(r)))
            except Exception:
                pass
            pts.append(h)
            for a, b in zip(pts[:-1], pts[1:]):
                seg = _thin(a, b, thin)
                if seg:
                    out.append((i, 'leader', seg))
    return out


def _spot_items(spot, views, frame, scale):
    i = C.eid(spot.Id)
    bb = _bbox2d(spot, views, frame)
    if bb is None:
        return []
    has_leader = False
    try:
        has_leader = spot.HasLeader
    except Exception:
        pass
    if not has_leader:
        return [(i, 'spot', _box(*bb))]
    try:
        tp = frame.to2d(spot.TextPosition)
        end = frame.to2d(spot.LeaderEndPosition)
        half_w = max(abs(end[0] - tp[0]), C.paper_to_ft(3.0, scale))
        half_h = C.paper_to_ft(1.5, scale)
        return [(i, 'spot', _box(tp[0] - half_w, tp[1] - half_h, tp[0] + half_w, tp[1] + half_h))]
    except Exception:
        return [(i, 'spot', _box(*bb))]


def _view_marks(doc, view, frame, scale, thin):
    """Section lines and heads, callout boundaries, elevation marks."""
    out = []
    by_name = {}
    for v in DB.FilteredElementCollector(doc).OfClass(DB.View):
        try:
            if not v.IsTemplate:
                by_name[v.Name] = v
        except Exception:
            continue
    r = C.paper_to_ft(MARK_MM, scale)
    views = _views_for(doc, view)
    for vw in _visible(doc, view, bic=DB.BuiltInCategory.OST_Viewers):
        i = C.eid(vw.Id)
        target = by_name.get(vw.Name)
        try:
            if target is None:
                bb = _bbox2d(vw, views, frame)
                if bb:
                    out.append((i, 'mark', _box(*bb)))
                continue
            if target.ViewType == DB.ViewType.Elevation:
                continue
            cb = target.CropBox
            xf = cb.Transform
            if abs(target.ViewDirection.Z) > 0.9:
                pts = [frame.to2d(xf.OfPoint(DB.XYZ(x, y, cb.Max.Z)))
                       for x, y in ((cb.Min.X, cb.Min.Y), (cb.Max.X, cb.Min.Y),
                                    (cb.Max.X, cb.Max.Y), (cb.Min.X, cb.Max.Y))]
                for k in range(4):
                    seg = _thin(pts[k], pts[(k + 1) % 4], thin)
                    if seg:
                        out.append((i, 'callout', seg))
            else:
                a = frame.to2d(xf.OfPoint(DB.XYZ(cb.Min.X, 0.0, 0.0)))
                b = frame.to2d(xf.OfPoint(DB.XYZ(cb.Max.X, 0.0, 0.0)))
                seg = _thin(a, b, thin)
                if seg:
                    out.append((i, 'section', seg))
                d = C.unit(sub(b, a))
                if d is not None:
                    for p, s in ((a, -1.0), (b, 1.0)):
                        c = add(p, mul(d, s * r * 0.8))
                        out.append((i, 'mark', _box(c[0] - r, c[1] - r, c[0] + r, c[1] + r)))
        except Exception:
            continue
    for em in _visible(doc, view, cls=DB.ElevationMarker):
        bb = _bbox2d(em, views, frame)
        if bb:
            out.append((C.eid(em.Id), 'mark', _box(*bb)))
    return out


def collect_all(doc, view, frame, settings, crop=None):
    """[(element id, kind, polygon)] of every annotation of the view (inside
    the crop region when one is given)."""
    out = _collect(doc, view, frame, settings)
    if not crop:
        return out
    xs = [p[0] for p in crop]
    ys = [p[1] for p in crop]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    keep = []
    for i, k, poly in out:
        a = _aabb(poly)
        if a[2] < x0 or a[0] > x1 or a[3] < y0 or a[1] > y1:
            continue
        keep.append((i, k, poly))
    return keep


def _collect(doc, view, frame, settings):
    scale = view.Scale or 100
    thin = C.paper_to_ft(THIN_MM, scale)
    small = C.paper_to_ft(1.0, scale)
    views = _views_for(doc, view)
    out = []
    for d in _owned(doc, view, DB.Dimension):
        i = C.eid(d.Id)
        if isinstance(d, DB.SpotDimension):
            out += _spot_items(d, views, frame, scale)
            continue
        try:
            crv = d.Curve
        except Exception:
            crv = None
        if not isinstance(crv, DB.Line):
            bb = _bbox2d(d, views, frame)
            if bb:
                out.append((i, 'value', _box(*bb)))
            continue
        try:
            m = C.unit(frame.vec2d(crv.Direction))
            if m is None:
                continue
            for p in C.text_boxes(d, frame, m, settings, scale):
                out.append((i, 'value', p))
            ends = [x for _, lo, hi, _ in C._segments(d, frame, m) for x in (lo, hi)]
            if ends:
                n = perp(m)
                t = dot(frame.to2d(crv.Origin), n)
                out.append((i, 'dimline', C.rect_poly(m, n, min(ends), t - thin, max(ends), t + thin)))
        except Exception:
            continue
    for tag in _owned(doc, view, DB.IndependentTag):
        out += _tag_items(tag, views, frame, thin, small)
    for note in _owned(doc, view, DB.TextNote):
        bb = _bbox2d(note, views, frame)
        if bb:
            out.append((C.eid(note.Id), 'note', _box(*bb)))
    for fi in _owned(doc, view, DB.FamilyInstance):
        try:
            if not fi.ViewSpecific or fi.Category is None:
                continue
            cat = C.eid(fi.Category.Id)
        except Exception:
            continue
        i = C.eid(fi.Id)
        loc = fi.Location
        if cat == int(DB.BuiltInCategory.OST_DetailComponents) and isinstance(loc, DB.LocationCurve):
            try:
                crv = loc.Curve
                pts = [frame.to2d(p) for p in crv.Tessellate()]
                for a, b in zip(pts[:-1], pts[1:]):
                    seg = _thin(a, b, thin)
                    if seg:
                        out.append((i, 'detail', seg))
            except Exception:
                pass
            continue
        bb = _bbox2d(fi, views, frame)
        if bb:
            out.append((i, 'generic', _box(*bb)))
    for dc in _owned(doc, view, DB.CurveElement):
        try:
            if not dc.ViewSpecific:
                continue
            pts = [frame.to2d(p) for p in dc.GeometryCurve.Tessellate()]
        except Exception:
            continue
        for a, b in zip(pts[:-1], pts[1:]):
            seg = _thin(a, b, thin)
            if seg:
                out.append((C.eid(dc.Id), 'detail', seg))
    out += OV._grid_heads(doc, view, frame, scale)
    out += _view_marks(doc, view, frame, scale, thin)
    return out


# ====================================================================== overlaps

def _counts(ka, kb):
    if ka in TEXT and kb in TEXT:
        return True
    return (ka in TEXT and kb in LINE) or (kb in TEXT and ka in LINE)


def find_overlaps(items, cell):
    """[(id a, kind a, id b, kind b)], each pair of elements once."""
    boxes = [(i, k, p, _aabb(p)) for i, k, p in items]
    grid = {}
    for n, (i, k, p, bb) in enumerate(boxes):
        for gx in range(int(math.floor(bb[0] / cell)), int(math.floor(bb[2] / cell)) + 1):
            for gy in range(int(math.floor(bb[1] / cell)), int(math.floor(bb[3] / cell)) + 1):
                grid.setdefault((gx, gy), []).append(n)
    tested, seen, out = set(), set(), []
    for members in grid.values():
        if len(members) < 2:
            continue
        for x in range(len(members)):
            na = members[x]
            ia, ka, pa, ba = boxes[na]
            for y in range(x + 1, len(members)):
                nb = members[y]
                key_n = (na, nb) if na < nb else (nb, na)
                if key_n in tested:
                    continue
                tested.add(key_n)
                ib, kb, pb, bb = boxes[nb]
                if ia == ib or not _counts(ka, kb):
                    continue
                key = (min(ia, ib), max(ia, ib))
                if key in seen:
                    continue
                if ba[2] <= bb[0] or bb[2] <= ba[0] or ba[3] <= bb[1] or bb[3] <= ba[1]:
                    continue
                if not C.polys_overlap(pa, pb):
                    continue
                seen.add(key)
                # text first in the report
                if ka not in TEXT and kb in TEXT:
                    ia, ka, ib, kb = ib, kb, ia, ka
                out.append((ia, ka, ib, kb))
    return out


# ====================================================================== contrast

def _hide_annotations(doc, view):
    if view.ViewTemplateId is not None and C.eid(view.ViewTemplateId) > 0:
        view.ViewTemplateId = DB.ElementId.InvalidElementId
    try:
        view.AreAnnotationCategoriesHidden = True
    except Exception:
        pass
    for cat in doc.Settings.Categories:
        try:
            if cat.CategoryType == DB.CategoryType.Annotation and view.CanCategoryBeHidden(cat.Id):
                view.SetCategoryHidden(cat.Id, True)
        except Exception:
            continue
    for bic in (DB.BuiltInCategory.OST_Lines, DB.BuiltInCategory.OST_DetailComponents,
                DB.BuiltInCategory.OST_Grids, DB.BuiltInCategory.OST_Viewers,
                DB.BuiltInCategory.OST_RasterImages):
        try:
            cid = DB.ElementId(bic)
            if view.CanCategoryBeHidden(cid):
                view.SetCategoryHidden(cid, True)
        except Exception:
            continue
    try:
        view.CropBoxVisible = False
    except Exception:
        pass


_DPI = {72: 'DPI_72', 150: 'DPI_150', 300: 'DPI_300', 600: 'DPI_600'}


def export_model_image(doc, view, dpi):
    """PNG path of the view with every annotation hidden, or (None, reason).
    The view is restored (transaction group rolled back)."""
    folder = tempfile.mkdtemp(prefix='ba_audit_')
    tg = DB.TransactionGroup(doc, u'Annotation Audit (image)')
    tg.Start()
    try:
        t = DB.Transaction(doc, u'Hide annotations')
        t.Start()
        _hide_annotations(doc, view)
        t.Commit()
        opts = DB.ImageExportOptions()
        opts.ExportRange = DB.ExportRange.SetOfViews
        opts.SetViewsAndSheets(List[DB.ElementId]([view.Id]))
        opts.FilePath = os.path.join(folder, 'audit')
        opts.HLRandWFViewsFileType = DB.ImageFileType.PNG
        opts.ShadowViewsFileType = DB.ImageFileType.PNG
        opts.ImageResolution = getattr(DB.ImageResolution, _DPI.get(int(dpi), 'DPI_150'))
        opts.ZoomType = DB.ZoomFitType.Zoom
        opts.Zoom = 100
        doc.ExportImage(opts)
    except Exception as ex:
        tg.RollBack()
        shutil.rmtree(folder, True)
        return None, u'image export failed: %s' % ex
    tg.RollBack()
    pngs = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith('.png')]
    if not pngs:
        shutil.rmtree(folder, True)
        return None, u'image export produced no file'
    return pngs[0], folder


class Pixels(object):
    """Darkness lookup on an exported image."""

    def __init__(self, path):
        bmp = System.Drawing.Bitmap(path)
        try:
            self.w, self.h = bmp.Width, bmp.Height
            rect = System.Drawing.Rectangle(0, 0, self.w, self.h)
            data = bmp.LockBits(rect, System.Drawing.Imaging.ImageLockMode.ReadOnly,
                                System.Drawing.Imaging.PixelFormat.Format24bppRgb)
            try:
                self.stride = abs(data.Stride)
                n = self.stride * self.h
                self.buf = System.Array.CreateInstance(System.Byte, n)
                Marshal.Copy(data.Scan0, self.buf, 0, n)
            finally:
                bmp.UnlockBits(data)
        finally:
            bmp.Dispose()

    def dark_share(self, x0, y0, x1, y1, level):
        """Share (0 to 1) of pixels darker than level in a pixel rectangle."""
        x0, x1 = max(0, int(x0)), min(self.w, int(math.ceil(x1)))
        y0, y1 = max(0, int(y0)), min(self.h, int(math.ceil(y1)))
        if x1 <= x0 or y1 <= y0:
            return None
        area = (x1 - x0) * (y1 - y0)
        step = 1 if area <= 6000 else int(math.ceil(math.sqrt(area / 6000.0)))
        buf, stride = self.buf, self.stride
        lim = level * 1000
        dark = total = 0
        for y in range(y0, y1, step):
            row = y * stride
            for x in range(x0, x1, step):
                k = row + x * 3
                if buf[k] * 114 + buf[k + 1] * 587 + buf[k + 2] * 299 < lim:
                    dark += 1
                total += 1
        return float(dark) / total if total else None


def contrast_check(doc, view, frame, settings, items, crop):
    """([(id, kind, percent)], note). Texts and symbols over dark model ink."""
    if not crop:
        return [], u'the view has no crop region, the image cannot be placed'
    xs = [p[0] for p in crop]
    ys = [p[1] for p in crop]
    cx0, cy0, cx1, cy1 = min(xs), min(ys), max(xs), max(ys)
    path, folder = export_model_image(doc, view, settings['contrast_dpi'])
    if path is None:
        return [], folder
    try:
        px = Pixels(path)
    except Exception as ex:
        shutil.rmtree(folder, True)
        return [], u'could not read the image: %s' % ex
    shutil.rmtree(folder, True)
    sx = px.w / (cx1 - cx0)
    sy = px.h / (cy1 - cy0)
    note = u''
    if abs(sx - sy) / max(sx, sy) > 0.03:
        note = (u'the image does not match the crop region (%dx%d px for %.0fx%.0f ft), '
                u'results may be shifted' % (px.w, px.h, cx1 - cx0, cy1 - cy0))
    level = settings['contrast_dark']
    limit = settings['contrast_pct'] / 100.0
    shrink = C.paper_to_ft(0.2, view.Scale or 100)
    worst = {}
    for i, k, poly in items:
        if k not in TEXT or k == 'head':
            continue
        x0, y0, x1, y1 = _aabb(poly)
        x0, y0, x1, y1 = x0 + shrink, y0 + shrink, x1 - shrink, y1 - shrink
        if x1 <= x0 or y1 <= y0:
            continue
        share = px.dark_share((x0 - cx0) * sx, (cy1 - y1) * sy, (x1 - cx0) * sx, (cy1 - y0) * sy, level)
        if share is None or share <= limit:
            continue
        if i not in worst or share > worst[i][1]:
            worst[i] = (k, share)
    rows = [(i, k, round(s * 100.0)) for i, (k, s) in worst.items()]
    rows.sort(key=lambda r: -r[2])
    return rows, note


# ====================================================================== red highlight

RED = DB.Color(230, 0, 0)


def _has_overrides(ogs):
    try:
        return ogs.ProjectionLineColor.IsValid or ogs.Halftone or ogs.ProjectionLineWeight > 0
    except Exception:
        return False


def paint_red(doc, view, ids):
    """Inside an open transaction. Ids painted (elements that already had an
    override are left as they are). Remembered on the view for clear_red."""
    ogs = DB.OverrideGraphicSettings()
    ogs.SetProjectionLineColor(RED)
    painted = []
    mk = C.get_mark(view) or {}
    done = set(mk.get('ids', []))
    for i in ids:
        eid = DB.ElementId(System.Int64(i))
        try:
            if i not in done and _has_overrides(view.GetElementOverrides(eid)):
                continue
            view.SetElementOverrides(eid, ogs)
            painted.append(i)
        except Exception:
            continue
    C.set_mark(view, {'tool': 'AuditRed', 'ids': sorted(done | set(painted))})
    return painted


def clear_red(doc, view):
    """Inside an open transaction. Returns the number of elements cleared."""
    mk = C.get_mark(view) or {}
    if mk.get('tool') != 'AuditRed':
        return 0
    n = 0
    for i in mk.get('ids', []):
        try:
            view.SetElementOverrides(DB.ElementId(System.Int64(i)), DB.OverrideGraphicSettings())
            n += 1
        except Exception:
            continue
    C.set_mark(view, {'tool': 'AuditRed', 'ids': []})
    return n
