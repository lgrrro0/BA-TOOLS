# -*- coding: utf-8 -*-
"""Tags placed by Auto Dimensions, clear of the dimensions.

Rules (agreed with Luis, 2026-12-17):
- Tags are always horizontal and always have a leader.
- The arrow touches the element at a free corner (the quadrant away from its
  dimensions). The leader leaves the element at 45 degrees in the view, away
  from it, then turns horizontal and keeps going outward to the tag, so the
  elbow is always obtuse (135 degrees).
- Lengths on paper (Settings): diagonal and horizontal part of the leader.
  When the tag or its leader touches a dimension, another tag or another
  element, the diagonal grows one collision step at a time; when a corner
  stays blocked the next corner is tried.
- Each tag carries a mark so Refresh Dimensions can place it again after a
  scale change (unless it was moved by hand).
"""
import math

import Autodesk.Revit.DB as DB

import ba_autodim_common as C
from ba_autodim_common import dot, add, sub, mul, perp

TAG_CATEGORY = {
    int(DB.BuiltInCategory.OST_StructuralColumns): DB.BuiltInCategory.OST_StructuralColumnTags,
    int(DB.BuiltInCategory.OST_Columns): DB.BuiltInCategory.OST_ColumnTags,
    int(DB.BuiltInCategory.OST_Walls): DB.BuiltInCategory.OST_WallTags,
    int(DB.BuiltInCategory.OST_StructuralFraming): DB.BuiltInCategory.OST_StructuralFramingTags,
    int(DB.BuiltInCategory.OST_Floors): DB.BuiltInCategory.OST_FloorTags,
    int(DB.BuiltInCategory.OST_StructuralFoundation): DB.BuiltInCategory.OST_StructuralFoundationTags,
}
MAX_STEPS = 8
THIN_MM = 0.15          # half width of a leader segment as an obstacle (paper)
MOVED_TOL_FT = 1.0 / C.MM_PER_FT
SQ = 1.0 / math.sqrt(2.0)
DIAGONALS = [(SQ, SQ), (-SQ, SQ), (-SQ, -SQ), (SQ, -SQ)]   # view right / up


# ------------------------------------------------------------------ types

def element_category_id(elem):
    try:
        return C.eid(elem.Category.Id)
    except Exception:
        return None


def tag_types_for(doc, elem_cat_id):
    """[(label, type)] of the loaded tag types for an element category."""
    bic = TAG_CATEGORY.get(elem_cat_id)
    if bic is None:
        return []
    out = []
    for s in DB.FilteredElementCollector(doc).OfCategory(bic).WhereElementIsElementType():
        p = s.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
        name = p.AsString() if p else u'?'
        out.append((u'%s : %s' % (s.FamilyName, name), s))
    return sorted(out, key=lambda x: x[0])


def tags_by_element(doc, view):
    """{element id: [tag]} for the tags shown in the view."""
    out = {}
    for tag in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.IndependentTag):
        try:
            ids = list(tag.GetTaggedLocalElementIds())
        except Exception:
            continue
        for i in ids:
            out.setdefault(C.eid(i), []).append(tag)
    return out


def marked_tags(doc, view):
    out = []
    for tag in C.owned_by_view(doc, view, DB.IndependentTag):
        mk = C.get_mark(tag)
        if mk and mk.get('tool') == 'AutoTag':
            out.append((tag, mk))
    return out


# ------------------------------------------------------------------ obstacles

def _thin_segment(a, b, half):
    d = C.unit(sub(b, a))
    if d is None:
        return None
    n = perp(d)
    return [add(a, mul(n, -half)), add(b, mul(n, -half)), add(b, mul(n, half)), add(a, mul(n, half))]


def _bbox_rect(elem, views, frame):
    """Axis aligned rectangle (in the view frame) around an element's bounding
    box in the first view that gives one."""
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
        return (min(xs), min(ys), max(xs), max(ys))
    return None


def _rect_poly(r, grow=0.0):
    x0, y0, x1, y1 = r[0] - grow, r[1] - grow, r[2] + grow, r[3] + grow
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


class Obstacles(object):
    """Dimensions (lines and values), tags and elements in the view, as convex
    polygons in the view frame."""

    def __init__(self, doc, view, frame, settings, scale, elements, skip_tag_ids=()):
        self.polys = []          # (owner element id or None, polygon)
        self.frame = frame
        thin = C.paper_to_ft(THIN_MM, scale)
        for dim in C.owned_by_view(doc, view, DB.Dimension):
            try:
                crv = dim.Curve
                d2 = C.unit(frame.vec2d(crv.Direction))
            except Exception:
                continue
            if d2 is None:
                continue
            mk = C.get_mark(dim) or {}
            owner = mk.get('elem')
            try:
                for p in C.text_boxes(dim, frame, d2, settings, scale):
                    self.polys.append((None, p))
                ends = [x for _, lo, hi, _ in C._segments(dim, frame, d2) for x in (lo, hi)]
                if ends:
                    n = perp(d2)
                    t = dot(frame.to2d(crv.Origin), n)
                    self.polys.append((None, C.rect_poly(d2, n, min(ends), t - thin, max(ends), t + thin)))
                    if mk.get('anchor') is not None:
                        side = mk.get('side', 1)
                        ext = t + side * C.paper_to_ft(2.0, scale)
                        for s in sorted(set(round(e, 5) for e in ends)):
                            self.polys.append((owner, C.rect_poly(d2, n, s - thin, min(mk['anchor'], ext),
                                                                  s + thin, max(mk['anchor'], ext))))
            except Exception:
                continue
        views = [view]
        try:
            views.append(doc.GetElement(C.owner_view_id(view)))
        except Exception:
            pass
        self.views = [v for v in views if v is not None]
        skip = set(skip_tag_ids)
        for tag in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.IndependentTag):
            if C.eid(tag.Id) in skip:
                continue
            self.add_tag(tag, thin)
        for ei in elements:
            if ei.hull:
                self.polys.append((ei.id, list(ei.hull)))

    def add_tag(self, tag, thin=None):
        r = _bbox_rect(tag, self.views, self.frame)
        if r is not None:
            self.polys.append((None, _rect_poly(r)))

    def add_poly(self, poly):
        self.polys.append((None, poly))

    def hits(self, poly, ignore_elem=None):
        for owner, q in self.polys:
            if ignore_elem is not None and owner == ignore_elem:
                continue
            if C.polys_overlap(poly, q):
                return True
        return False


# ------------------------------------------------------------------ placement

def free_direction(dim_items):
    """Direction (view frame) away from the dimensions of an element.
    dim_items: [(m, side)]."""
    v = (0.0, 0.0)
    for m, side in dim_items:
        v = add(v, mul(perp(m), -side))
    return v


def _corner(hull, d):
    return max(hull, key=lambda p: dot(p, d))


def _layout(hull, d, diag, shoulder, size, head_offset):
    """Arrow point, elbow, tag head and the tag rectangle for diagonal d."""
    arrow = _corner(hull, d)
    elbow = add(arrow, mul(d, diag))
    sx = 1.0 if d[0] > 0 else -1.0
    w, h = size
    cx = elbow[0] + sx * (shoulder + w / 2.0)
    center = (cx, elbow[1])
    rect = (cx - w / 2.0, elbow[1] - h / 2.0, cx + w / 2.0, elbow[1] + h / 2.0)
    head = sub(center, head_offset)
    return arrow, elbow, head, rect


def plan(ei, dim_items, obstacles, settings, scale, size, head_offset):
    """Chooses the corner and the leader length. Returns
    (direction, diag_ft, arrow, elbow, head, clear)."""
    if not ei.hull:
        return None
    diag0 = C.paper_to_ft(settings['tag_diag_mm'], scale)
    shoulder = C.paper_to_ft(settings['tag_shoulder_mm'], scale)
    step = C.paper_to_ft(settings['collision_step_mm'], scale)
    gap = C.paper_to_ft(settings['tag_gap_mm'], scale)
    thin = C.paper_to_ft(THIN_MM, scale)
    free = free_direction(dim_items)
    order = sorted(DIAGONALS, key=lambda d: -dot(d, free))
    first = None
    for d in order:
        for k in range(MAX_STEPS + 1):
            diag = diag0 + k * step
            arrow, elbow, head, rect = _layout(ei.hull, d, diag, shoulder, size, head_offset)
            shoulder_end = (rect[0] if d[0] > 0 else rect[2], elbow[1])
            # the diagonal starts a little away from the element, the arrow touches it
            start = add(arrow, mul(d, min(diag * 0.25, C.paper_to_ft(1.0, scale))))
            pieces = [_rect_poly(rect, gap)]
            for a, b in ((start, elbow), (elbow, shoulder_end)):
                seg = _thin_segment(a, b, thin)
                if seg:
                    pieces.append(seg)
            if first is None:
                first = (d, diag, arrow, elbow, head, False)
            if not any(obstacles.hits(p) for p in pieces):
                return (d, diag, arrow, elbow, head, True)
    return first


# ------------------------------------------------------------------ Revit side

def measure(tag, views, frame, head2d):
    """Size (w, h) of a tag without leader and the offset of its rectangle
    center from its head position, in the view frame."""
    r = _bbox_rect(tag, views, frame)
    if r is None:
        return None, None
    w, h = r[2] - r[0], r[3] - r[1]
    center = ((r[0] + r[2]) / 2.0, (r[1] + r[3]) / 2.0)
    return (w, h), sub(center, head2d)


def apply(doc, tag, elem, frame, arrow, elbow, head):
    """Leader with a free end at the arrow point, elbow, tag head."""
    ref = DB.Reference(elem)
    tag.TagOrientation = DB.TagOrientation.Horizontal
    if not tag.HasLeader:
        tag.HasLeader = True
    tag.LeaderEndCondition = DB.LeaderEndCondition.Free
    tag.TagHeadPosition = frame.to3d(head)
    tag.SetLeaderEnd(ref, frame.to3d(arrow))
    tag.SetLeaderElbow(ref, frame.to3d(elbow))


class Tagger(object):
    """Creates or moves tags inside an open transaction."""

    def __init__(self, doc, view, frame, settings, elements):
        self.doc, self.view, self.frame, self.S = doc, view, frame, settings
        self.scale = view.Scale or 100
        self.elements = elements
        self.views = [view]
        try:
            ov = doc.GetElement(C.owner_view_id(view))
            if ov is not None:
                self.views.append(ov)
        except Exception:
            pass
        self.obstacles = None

    def prepare(self, skip_tag_ids=()):
        self.obstacles = Obstacles(self.doc, self.view, self.frame, self.S, self.scale,
                                   self.elements, skip_tag_ids)

    def _unleader(self, tag):
        try:
            tag.HasLeader = False
        except Exception:
            pass
        tag.TagOrientation = DB.TagOrientation.Horizontal

    def place(self, ei, tag, dim_items):
        """Places an existing tag (new or old). Returns (status, text)."""
        doc = self.doc
        center = ei.center or _corner(ei.hull, (1.0, 0.0))
        self._unleader(tag)
        tag.TagHeadPosition = self.frame.to3d(center)
        doc.Regenerate()
        size, offset = measure(tag, self.views, self.frame, center)
        if size is None:
            return ('error', u'tag has no size in this view')
        res = plan(ei, dim_items, self.obstacles, self.S, self.scale, size, offset)
        if res is None:
            return ('error', u'element has no outline')
        d, diag, arrow, elbow, head, clear = res
        try:
            apply(doc, tag, ei.elem, self.frame, arrow, elbow, head)
        except Exception as ex:
            return ('error', u'could not set the leader: %s' % ex)
        doc.Regenerate()
        self.obstacles.add_tag(tag)
        cx, cy = head[0] + offset[0], head[1] + offset[1]
        C.set_mark(tag, {'tool': 'AutoTag', 'v': 1, 'elem': ei.id, 'dir': [d[0], d[1]],
                         'head': [head[0], head[1]], 'scale': self.scale,
                         'rect': [cx - size[0] / 2.0, cy - size[1] / 2.0,
                                  cx + size[0] / 2.0, cy + size[1] / 2.0]})
        return ('ok', u'' if clear else u'tag still touches something, check it')

    def create(self, ei, type_id, dim_items):
        center = ei.center or _corner(ei.hull, (1.0, 0.0))
        try:
            tag = DB.IndependentTag.Create(self.doc, type_id, self.view.Id, DB.Reference(ei.elem),
                                           False, DB.TagOrientation.Horizontal, self.frame.to3d(center))
        except Exception as ex:
            return None, ('error', u'Revit could not tag it: %s' % ex)
        return tag, self.place(ei, tag, dim_items)


def head_moved(tag, mk, frame):
    """True when someone moved the tag after it was placed."""
    try:
        h = frame.to2d(tag.TagHeadPosition)
        return C.length(sub(h, (mk['head'][0], mk['head'][1]))) > MOVED_TOL_FT
    except Exception:
        return False


def dim_items_for(doc, view, elem_id):
    """[(m, side)] of the marked dimensions of an element in the view."""
    out = []
    for d, mk in C.marked_dimensions(doc, view):
        if mk.get('elem') == elem_id and 'm' in mk:
            out.append(((mk['m'][0], mk['m'][1]), mk.get('side', -1)))
    return out
