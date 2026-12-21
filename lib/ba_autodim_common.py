# -*- coding: utf-8 -*-
"""Shared helpers for the Auto Dimensions and Refresh Dimensions buttons.

- Settings: stored on the shared drive (config/auto_dimensions.json), so the
  whole team uses the same values. Distances on paper are in mm and are
  multiplied by the view scale.
- Marks: every dimension the tool creates carries an Extensible Storage
  entity with the data Refresh Dimensions needs to respace it later.
- ViewFrame: 2D coordinates in the plane of the view (RightDirection,
  UpDirection), so "orthogonal" always means orthogonal to the view.
- Zones: rectangles taken by dimensions and elements, used to avoid
  collisions and to decide where a displaced text has more room.
- fit_texts: keeps the value centered unless it overlaps the end symbols;
  then it slides along the dimension line to the outside.
"""
import os
import json
import codecs
import math

from System import Guid, String
import Autodesk.Revit.DB as DB
from Autodesk.Revit.DB.ExtensibleStorage import Schema, SchemaBuilder, Entity, AccessLevel

MM_PER_FT = 304.8

# ---------------------------------------------------------------- settings

# (key, label, default, unit) in the order shown in the Settings window
SETTINGS_SPEC = [
    ('row1_mm', 'First row offset from the element', 12.5, 'mm on paper'),
    ('row2_mm', 'Second row offset (overall)', 18.5, 'mm on paper'),
    ('collision_step_mm', 'Shift step when two dimensions collide', 3.0, 'mm on paper'),
    ('zone_half_mm', 'Half height of a dimension (collision band)', 2.0, 'mm on paper'),
    ('element_margin_mm', 'Clearance from other elements', 2.0, 'mm on paper'),
    ('symbol_clearance_mm', 'Clearance between the value and the witness line', 1.75, 'mm on paper'),
    ('corner_gap_mm', 'Min gap between values and lines of the same element', 0.5, 'mm on paper'),
    ('char_width_factor', 'Character width / text height (first estimate)', 0.51, 'ratio'),
    ('contact_tol_mm', 'Grid contact tolerance', 5.0, 'mm in model'),
    ('angle_tol_deg', 'Parallel / perpendicular tolerance', 15.0, 'degrees'),
    ('exact_deg', 'Max angle for a direct dimension to a grid', 0.01, 'degrees'),
    ('min_grid_angle_deg', 'Min angle between the two grids used', 30.0, 'degrees'),
    ('search_radius_m', 'Search radius for nearby grids', 10.0, 'm in model'),
    ('thick_main_deg', 'Thickened slabs: max angle of the main grid', 30.0, 'degrees'),
    ('thick_min_len_ft', 'Thickened slabs: shorter ones get only the core', 3.0, 'ft in model'),
    ('grid_overall_mm', 'Grids: overall dimension, in from the grid heads', 5.0, 'mm on paper'),
    ('grid_chain_mm', 'Grids: chain dimension, in from the grid heads', 10.0, 'mm on paper'),
    ('tag_diag_mm', 'Tag leader, diagonal part (45 deg)', 6.0, 'mm on paper'),
    ('tag_shoulder_mm', 'Tag leader, horizontal part', 4.0, 'mm on paper'),
    ('tag_gap_mm', 'Free space around a tag', 0.5, 'mm on paper'),
    ('spot_diag_mm', 'Spot elevation leader, diagonal part', 6.0, 'mm on paper'),
    ('spot_shoulder_mm', 'Spot elevation leader, horizontal part', 4.0, 'mm on paper'),
    ('break_margin_mm', 'Break line: margin inside the crop beyond half the symbol', 0.5, 'mm on paper'),
    ('break_max_m', 'Break line: max length of one instance', 30.0, 'm in model'),
    ('break_min_gap_mm', 'Break line: cut elements closer than this share a symbol', 10.0, 'mm on paper'),
    ('contrast_dpi', 'Audit image resolution (72, 150 or 300)', 150.0, 'dpi'),
    ('contrast_dark', 'Audit: a pixel darker than this is model ink', 200.0, '0 to 255'),
    ('contrast_pct', 'Audit: report when model ink covers more than', 15.0, '% of the box'),
]
DEFAULTS = dict((k, d) for k, _, d, _ in SETTINGS_SPEC)

CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           'config', 'auto_dimensions.json')


def load_settings():
    values = dict(DEFAULTS)
    try:
        with codecs.open(CONFIG_PATH, 'r', 'utf-8') as f:
            stored = json.load(f)
        for k in DEFAULTS:
            if k in stored:
                values[k] = float(stored[k])
    except Exception:
        pass   # no file yet or unreadable: defaults
    return values


def save_settings(values):
    folder = os.path.dirname(CONFIG_PATH)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    data = dict((k, float(values[k])) for k in DEFAULTS)
    with codecs.open(CONFIG_PATH, 'w', 'utf-8') as f:
        json.dump(data, f, indent=2, sort_keys=True)


def paper_to_ft(mm_on_paper, scale):
    """Distance on paper (mm) to model feet at the given view scale."""
    return mm_on_paper * scale / MM_PER_FT


# ---------------------------------------------------------------- marks

SCHEMA_GUID = Guid('6f1c3a52-8d4e-4b7a-9c21-5e0b7d2a9f41')
SCHEMA_NAME = 'BAToolsAutoDimension'
FIELD = 'Data'


def _schema(create=True):
    s = Schema.Lookup(SCHEMA_GUID)
    if s is not None or not create:
        return s
    sb = SchemaBuilder(SCHEMA_GUID)
    sb.SetSchemaName(SCHEMA_NAME)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetDocumentation('Data that BA Tools Auto Dimensions needs to respace its dimensions.')
    sb.AddSimpleField(FIELD, String)
    return sb.Finish()


def set_mark(elem, data):
    """Inside an open transaction."""
    ent = Entity(_schema())
    ent.Set[String](FIELD, json.dumps(data))
    elem.SetEntity(ent)


def get_mark(elem):
    s = _schema(create=False)
    if s is None:
        return None
    try:
        ent = elem.GetEntity(s)
        if ent is None or not ent.IsValid():
            return None
        return json.loads(ent.Get[String](FIELD))
    except Exception:
        return None


def owner_view_id(view):
    """Annotations placed in a dependent view belong to its primary view."""
    try:
        pid = view.GetPrimaryViewId()
        if pid is not None and pid != DB.ElementId.InvalidElementId:
            return pid
    except Exception:
        pass
    return view.Id


def owned_by_view(doc, view, cls):
    """Elements of a class owned by the view (or by its primary view), also
    the ones outside the crop region of a dependent view."""
    return DB.FilteredElementCollector(doc).OfClass(cls).WherePasses(
        DB.ElementOwnerViewFilter(owner_view_id(view)))


def marked_dimensions(doc, view):
    """[(dimension, mark)] for the dimensions of this tool in the view."""
    out = []
    if _schema(create=False) is None:
        return out
    for d in owned_by_view(doc, view, DB.Dimension):
        m = get_mark(d)
        if m and m.get('tool') == 'AutoDim':
            out.append((d, m))
    return out


def eid(i):
    try:
        return int(i.Value)
    except Exception:
        return int(i.IntegerValue)


# ---------------------------------------------------------------- 2D math

def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def add(a, b):
    return (a[0] + b[0], a[1] + b[1])


def mul(a, k):
    return (a[0] * k, a[1] * k)


def length(a):
    return math.hypot(a[0], a[1])


def unit(a):
    L = length(a)
    if L < 1e-12:
        return None
    return (a[0] / L, a[1] / L)


def perp(a):
    return (-a[1], a[0])


def line_angle(d1, d2):
    """Angle between two undirected lines, 0..90 degrees."""
    c = min(1.0, abs(dot(d1, d2)))
    return math.degrees(math.acos(c))


def dir_key(m):
    """Bucket for parallel dimension lines (undirected), 0.1 degree."""
    a = math.degrees(math.atan2(m[1], m[0])) % 180.0
    return round(a, 1) % 180.0


def intersect_lines(p1, d1, p2, d2):
    den = cross(d1, d2)
    if abs(den) < 1e-9:
        return None
    t = cross(sub(p2, p1), d2) / den
    return add(p1, mul(d1, t))


def convex_hull(points):
    pts = sorted(set((round(p[0], 6), round(p[1], 6)) for p in points))
    if len(pts) <= 2:
        return pts

    def half(seq):
        h = []
        for p in seq:
            while len(h) >= 2 and cross(sub(h[-1], h[-2]), sub(p, h[-2])) <= 0:
                h.pop()
            h.append(p)
        return h
    lower, upper = half(pts), half(reversed(pts))
    return lower[:-1] + upper[:-1]


class ViewFrame(object):
    """2D coordinates in the plane of the view."""

    def __init__(self, view):
        self.O = view.Origin
        self.u = view.RightDirection
        self.v = view.UpDirection

    def to2d(self, p):
        d = p - self.O
        return (d.DotProduct(self.u), d.DotProduct(self.v))

    def vec2d(self, w):
        return (w.DotProduct(self.u), w.DotProduct(self.v))

    def to3d(self, p):
        return self.O + self.u.Multiply(p[0]) + self.v.Multiply(p[1])

    def vec3d(self, a):
        return self.u.Multiply(a[0]) + self.v.Multiply(a[1])


# ---------------------------------------------------------------- zones

class Zones(object):
    """Rectangles in the frame of a dimension direction m: (s0, t0, s1, t1),
    s along m, t along perp(m). Only zones of parallel dimensions collide."""

    def __init__(self):
        self.by_dir = {}

    def add(self, m, s0, s1, t0, t1):
        self.by_dir.setdefault(dir_key(m), []).append((min(s0, s1), min(t0, t1), max(s0, s1), max(t0, t1)))

    def overlaps(self, m, s0, s1, t0, t1):
        a = (min(s0, s1), min(t0, t1), max(s0, s1), max(t0, t1))
        for z in self.by_dir.get(dir_key(m), []):
            if a[2] <= z[0] or z[2] <= a[0] or a[3] <= z[1] or z[3] <= a[1]:
                continue
            return True
        return False

    def blockers_on_band(self, m, t0, t1):
        """s intervals of zones that cross the band t0..t1."""
        out = []
        for z in self.by_dir.get(dir_key(m), []):
            if z[3] <= min(t0, t1) or max(t0, t1) <= z[1]:
                continue
            out.append((z[0], z[2]))
        return out


def zones_from_view_dims(doc, view, frame, half_ft, skip_ids=()):
    """Zones of every straight dimension in the view (used by Refresh)."""
    zones = Zones()
    for d in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.Dimension):
        if eid(d.Id) in skip_ids:
            continue
        try:
            crv = d.Curve
            if not isinstance(crv, DB.Line):
                continue
            m = unit(frame.vec2d(crv.Direction))
            if m is None:
                continue
            n = perp(m)
            o = frame.to2d(crv.Origin)
            t = dot(o, n)
            s_vals = []
            if d.NumberOfSegments > 1:
                for seg in d.Segments:
                    c = dot(frame.to2d(seg.Origin), m)
                    h = (seg.Value or 0.0) / 2.0
                    s_vals += [c - h, c + h]
            else:
                c = dot(frame.to2d(d.Origin), m)
                h = (d.Value or 0.0) / 2.0
                s_vals = [c - h, c + h]
            zones.add(m, min(s_vals), max(s_vals), t - half_ft, t + half_ft)
        except Exception:
            continue
    return zones


# ---------------------------------------------------------------- text

def _text_width_ft(dim, text, settings, scale):
    """Estimated width of the value in model feet."""
    height_ft = 2.5 / MM_PER_FT   # 2.5 mm if the type gives nothing
    width_factor = 1.0
    try:
        dt = dim.DimensionType
        p = dt.get_Parameter(DB.BuiltInParameter.TEXT_SIZE)
        if p and p.AsDouble() > 0:
            height_ft = p.AsDouble()
        p = dt.get_Parameter(DB.BuiltInParameter.TEXT_WIDTH_SCALE)
        if p and p.AsDouble() > 0:
            width_factor = p.AsDouble()
    except Exception:
        pass
    n = max(1, len(text or u''))
    return n * height_ft * settings['char_width_factor'] * width_factor * scale


def _reset_text(obj):
    try:
        obj.ResetTextPosition()
    except Exception:
        pass


def _segments(dim, frame, m):
    """[(segment object, s_lo, s_hi, value text)] sorted along m."""
    out = []
    if dim.NumberOfSegments > 1:
        for seg in dim.Segments:
            if seg.Value is None:
                continue
            c = dot(frame.to2d(seg.Origin), m)
            h = seg.Value / 2.0
            out.append((seg, c - h, c + h, seg.ValueString))
    elif dim.Value is not None:
        c = dot(frame.to2d(dim.Origin), m)
        h = dim.Value / 2.0
        out.append((dim, c - h, c + h, dim.ValueString))
    out.sort(key=lambda r: r[1])
    return out


def _move_text(obj, frame, m, s_target):
    try:
        if not obj.IsTextPositionAdjustable():
            return False
        tp = obj.TextPosition
        s_now = dot(frame.to2d(tp), m)
        obj.TextPosition = tp + frame.vec3d(mul(m, s_target - s_now))
        return True
    except Exception:
        return False


def fit_texts(dim, frame, m, settings, scale, zones=None, t_line=None, extra_blockers=()):
    """Keeps every value centered unless it does not fit between its end
    symbols. A value that does not fit slides along the dimension line to the
    outside: in a two segment chain the first goes out of the low end and the
    second out of the high end; a single value goes to the end with more room.
    Needs a regenerated document. Returns [(segment or dimension, side)] of
    the values moved (side -1: out of the low end, +1: out of the high end)."""
    segs = _segments(dim, frame, m)
    if not segs:
        return []
    clear = paper_to_ft(settings['symbol_clearance_mm'], scale)
    half = paper_to_ft(settings['zone_half_mm'], scale)
    blockers = list(extra_blockers)
    if zones is not None and t_line is not None:
        blockers += zones.blockers_on_band(m, t_line - half, t_line + half)
    s_min, s_max = segs[0][1], segs[-1][2]
    blockers = [b for b in blockers if b[1] < s_min - 1e-6 or b[0] > s_max + 1e-6]

    def room(end_s, sign, need):
        """Free length beyond an end of the dimension, capped at 3 x need."""
        best = 3.0 * need
        for a, b in blockers:
            if sign > 0 and a >= end_s:
                best = min(best, a - end_s)
            elif sign < 0 and b <= end_s:
                best = min(best, end_s - b)
        return best

    moved = []
    for i, (obj, lo, hi, text) in enumerate(segs):
        w = _text_width_ft(dim, text, settings, scale)
        if (hi - lo) >= w + 2.0 * clear:
            continue
        need = w + 2.0 * clear
        if len(segs) == 1:
            r_lo, r_hi = room(s_min, -1, need), room(s_max, 1, need)
            sign = 1 if r_hi >= r_lo else -1
        elif i == 0:
            sign = -1
        elif i == len(segs) - 1:
            sign = 1
        else:
            continue   # middle segment: not expected with this tool's rules
        target = (s_max + clear + w / 2.0) if sign > 0 else (s_min - clear - w / 2.0)
        if _move_text(obj, frame, m, target):
            moved.append((obj, sign))
    return moved


def _bbox_span(dim, view, frame, m):
    bb = dim.get_BoundingBox(view)
    if bb is None:
        return None
    ss = [dot(frame.to2d(DB.XYZ(x, y, bb.Min.Z)), m)
          for x in (bb.Min.X, bb.Max.X) for y in (bb.Min.Y, bb.Max.Y)]
    return min(ss), max(ss)


def correct_texts(dim, view, frame, m, settings, scale, moved):
    """Second pass, after a regeneration: the real width of a moved value is
    read from the dimension bounding box (its outer end is the value), and
    the value is placed so that it keeps the clearance from the witness line.
    Counting characters is only a first estimate: Revit draws some values
    wider. Returns {id(segment): real width} of the moved values."""
    widths = {}
    segs = _segments(dim, frame, m)
    if not segs or not moved:
        return widths
    s_min, s_max = segs[0][1], segs[-1][2]
    clear = paper_to_ft(settings['symbol_clearance_mm'], scale)
    span = _bbox_span(dim, view, frame, m)
    if span is None:
        return widths
    for obj, sign in moved:
        try:
            tp = dot(frame.to2d(obj.TextPosition), m)
        except Exception:
            continue
        half = (span[1] - tp) if sign > 0 else (tp - span[0])
        if half <= 0:
            continue
        widths[id(obj)] = 2.0 * half
        target = (s_max + clear + half) if sign > 0 else (s_min - clear - half)
        if abs(target - tp) > 1e-4:
            _move_text(obj, frame, m, target)
    return widths


def text_boxes(dim, frame, m, settings, scale, widths=None):
    """Oriented rectangles (4 corners) of the values of a dimension."""
    out = []
    try:
        h = dim.DimensionType.get_Parameter(DB.BuiltInParameter.TEXT_SIZE).AsDouble() * scale
    except Exception:
        h = 2.5 / MM_PER_FT * scale
    n = perp(m)
    for obj, lo, hi, text in _segments(dim, frame, m):
        try:
            tp = frame.to2d(obj.TextPosition)
        except Exception:
            continue
        w = (widths or {}).get(id(obj)) or _text_width_ft(dim, text, settings, scale)
        cs, ct = dot(tp, m), dot(tp, n)
        out.append(rect_poly(m, n, cs - w / 2.0, ct - h / 2.0, cs + w / 2.0, ct + h / 2.0))
    return out


def rect_poly(m, n, s0, t0, s1, t1, grow=0.0):
    s0, t0, s1, t1 = s0 - grow, t0 - grow, s1 + grow, t1 + grow
    return [add(mul(m, a), mul(n, b)) for a, b in ((s0, t0), (s1, t0), (s1, t1), (s0, t1))]


def polys_overlap(p, q):
    """Separating axis test for two convex quadrilaterals."""
    for P in (p, q):
        for i in range(len(P)):
            e = sub(P[(i + 1) % len(P)], P[i])
            ax = (-e[1], e[0])
            pa = [dot(v, ax) for v in p]
            qa = [dot(v, ax) for v in q]
            if max(pa) <= min(qa) or max(qa) <= min(pa):
                return False
    return True


def dim_lines(dim, frame, m, anchor, side, scale):
    """Dimension line and witness lines as thin rectangles."""
    n = perp(m)
    thin = 0.02
    t = dot(frame.to2d(dim.Curve.Origin), n)
    ends = []
    for obj, lo, hi, text in _segments(dim, frame, m):
        ends += [lo, hi]
    if not ends:
        return []
    out = [rect_poly(m, n, min(ends), t - thin, max(ends), t + thin)]
    ext = t + side * paper_to_ft(2.0, scale)
    for s in sorted(set(round(e, 5) for e in ends)):
        out.append(rect_poly(m, n, s - thin, min(anchor, ext), s + thin, max(anchor, ext)))
    return out


def move_dim_to(doc, frame, dim, mark, t_new):
    m = (mark['m'][0], mark['m'][1])
    n = perp(m)
    t_now = dot(frame.to2d(dim.Curve.Origin), n)
    if abs(t_new - t_now) > 1e-6:
        DB.ElementTransformUtils.MoveElement(doc, dim.Id, frame.vec3d(mul(n, t_new - t_now)))
    mark['perp'] = t_new
    set_mark(dim, mark)


def mark_t(mark, scale):
    """Position of the dimension line from its mark."""
    return mark['anchor'] + mark['side'] * paper_to_ft(
        mark['row_mm'] + mark.get('extra_mm', 0.0) + mark.get('corner_mm', 0.0), scale)


def resolve_corners(doc, view, frame, items, settings, scale, widths=None, max_steps=8):
    """Dimensions of one element: while a value touches a line or a value of
    another dimension of the same element, the dimension that is hit (and its
    overall) moves one step further out. items: [(dim, mark)].
    Returns the number of steps applied."""
    step = settings['collision_step_mm']
    gap = paper_to_ft(settings['corner_gap_mm'], scale)
    steps = 0
    for _ in range(max_steps):
        geo = []
        for dim, mk in items:
            m = (mk['m'][0], mk['m'][1])
            texts = [_grow(p, gap) for p in text_boxes(dim, frame, m, settings, scale, widths)]
            geo.append((dim, mk, dir_key(m), texts,
                        dim_lines(dim, frame, m, mk['anchor'], mk['side'], scale) +
                        text_boxes(dim, frame, m, settings, scale, widths)))
        hit_dir = None
        for dim_a, mk_a, key_a, texts_a, _ in geo:
            for dim_b, mk_b, key_b, _, targets_b in geo:
                if key_a == key_b:
                    continue
                if any(polys_overlap(x, y) for x in texts_a for y in targets_b):
                    hit_dir = key_b
                    break
            if hit_dir is not None:
                break
        if hit_dir is None:
            break
        for dim, mk in items:
            if dir_key((mk['m'][0], mk['m'][1])) == hit_dir:
                mk['corner_mm'] = mk.get('corner_mm', 0.0) + step
                move_dim_to(doc, frame, dim, mk, mark_t(mk, scale))
        doc.Regenerate()
        steps += 1
    return steps


def _grow(poly, g):
    """Grows a rectangle given as 4 corners by g on every side."""
    c = mul(add(poly[0], poly[2]), 0.5)
    out = []
    for p in poly:
        d = unit(sub(p, c)) or (0.0, 0.0)
        out.append(add(p, mul(d, g * 1.4142)))
    return out


def reset_texts(dim):
    if dim.NumberOfSegments > 1:
        for seg in dim.Segments:
            _reset_text(seg)
    else:
        _reset_text(dim)


# ---------------------------------------------------------------- failures

class DimFailureSwallower(DB.IFailuresPreprocessor):
    """Deletes the dimensions Revit rejects (for example references that are
    not parallel) instead of showing a dialog, and keeps the messages."""

    def __init__(self):
        self.errors = []

    def PreprocessFailures(self, accessor):
        for f in accessor.GetFailureMessages():
            try:
                sev = f.GetSeverity()
                if sev == DB.FailureSeverity.Error:
                    self.errors.append(f.GetDescriptionText())
                    ids = f.GetFailingElementIds()
                    if ids and ids.Count > 0:
                        accessor.DeleteElements(ids)
                    else:
                        accessor.ResolveFailure(f)
                elif sev == DB.FailureSeverity.Warning:
                    accessor.DeleteWarning(f)
            except Exception:
                try:
                    accessor.ResolveFailure(f)
                except Exception:
                    pass
        return DB.FailureProcessingResult.Continue


def start_transaction(doc, name, handler):
    t = DB.Transaction(doc, name)
    opts = t.GetFailureHandlingOptions()
    opts.SetFailuresPreprocessor(handler)
    opts.SetClearAfterRollback(True)
    t.SetFailureHandlingOptions(opts)
    t.Start()
    return t
