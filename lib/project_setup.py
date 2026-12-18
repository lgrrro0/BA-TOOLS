# -*- coding: utf-8 -*-
"""Copy the project setup of a client model into the active project.

Used by the Copy Project Setup button. Copies what both models must share
for coordination:

    shared coordinates   survey point, true north, site location
    project base point   same position relative to the internal origin
    levels               matched by name (elevation updated), else created;
                         template levels the client model lacks can be deleted
    grids                same name and same line: kept; otherwise copied, and
                         template grids not in the client model deleted
    scope boxes          same name and same box: kept; otherwise copied, and
                         template scope boxes not in the client model deleted
                         (views using a replaced scope box get the new one)
    reference planes     named ones; same name and same plane: kept;
                         otherwise copied / replaced / deleted like grids
    matchlines           matched by geometry (they have no name)
    project units        length, area, angle... formats
    project information  parameter values
    plan views           a Structural Plan for each new level

The source is either a linked model (its placement transform is used) or a
.rvt file opened in the background (origin to origin: identity transform).

The planning functions at the top work on plain tuples so they can be
tested outside Revit; the rest needs the Revit API.
"""
import re

try:
    from Autodesk.Revit import DB
    from System.Collections.Generic import List
except ImportError:  # tests outside Revit
    DB = None
    List = None

# 1/256 ft (~1.2 mm): two elevations closer than this are the same.
LEVEL_TOL = 1.0 / 256.0
POINT_TOL = 1.0 / 256.0


# ---------------------- planning (pure) -------------------------------------

def norm_name(name):
    """Name compared ignoring case and repeated / surrounding spaces."""
    return re.sub(r'\s+', u' ', (name or u'').strip()).upper()


def plan_levels(source, target, tol=LEVEL_TOL):
    """Decide what to do with each source level.

    source, target: lists of (name, elevation) in the active project's
    internal coordinates. Returns one dict per source level, by elevation:

        action         'same'   - level with that name already right
                       'update' - level with that name: fix elevation/name
                       'rename' - template level at that elevation whose
                                  name the client model does not use:
                                  rename it (keeps its views)
                       'create' - copy the level from the source
                       'delete' - template level the client model does not
                                  have (one row per such level)
        name, elevation          wanted name / elevation
        target, old_elevation    existing level used (None for 'create')
    """
    by_name = {}
    for name, z in target:
        by_name.setdefault(norm_name(name), (name, z))
    source_keys = set(norm_name(n) for n, _ in source)
    used = set()
    rows = []
    unmatched = []
    for name, z in sorted(source, key=lambda s: s[1]):
        key = norm_name(name)
        if key in by_name and key not in used:
            used.add(key)
            tname, tz = by_name[key]
            same = abs(tz - z) <= tol and tname == name
            rows.append({'action': 'same' if same else 'update',
                         'name': name, 'elevation': z,
                         'target': tname, 'old_elevation': tz})
        else:
            unmatched.append((name, z))
    # Template levels the client model does not name, at the same elevation
    # as an unmatched source level, are renamed instead of duplicated.
    free = [(n, z) for n, z in target
            if norm_name(n) not in used and norm_name(n) not in source_keys]
    for name, z in unmatched:
        hit = None
        for cand in free:
            if abs(cand[1] - z) <= tol:
                hit = cand
                break
        if hit:
            free.remove(hit)
            rows.append({'action': 'rename', 'name': name, 'elevation': z,
                         'target': hit[0], 'old_elevation': hit[1]})
        else:
            rows.append({'action': 'create', 'name': name, 'elevation': z,
                         'target': None, 'old_elevation': None})
    for name, z in free:
        rows.append({'action': 'delete', 'name': name, 'elevation': z,
                     'target': name, 'old_elevation': z})
    rows.sort(key=lambda r: (r['elevation'], norm_name(r['name'])))
    return rows


def plan_named(source, target, same_place=None):
    """Match elements by name (grids, scope boxes).

    source, target: lists of (name, geometry). same_place(src_geom,
    tgt_geom) -> bool says whether an element with the same name is already
    in the right place; without it a name match is enough.
    Returns rows {'action', 'name', 'source', 'target'} (source / target are
    indexes into the given lists, or None):

        'keep'     same name (and same place): nothing to do
        'replace'  same name, different place: delete it and copy
        'copy'     not in the project: copy it
        'delete'   in the project but not in the client model
    """
    by_name = {}
    for i, (name, _g) in enumerate(target):
        by_name.setdefault(norm_name(name), []).append(i)
    used = set()
    rows = []
    for si, (name, geom) in sorted(enumerate(source),
                                   key=lambda x: norm_name(x[1][0])):
        free = [ti for ti in by_name.get(norm_name(name), []) if ti not in used]
        if not free:
            rows.append({'action': 'copy', 'name': name, 'source': si,
                         'target': None})
            continue
        ti = free[0]
        if same_place is not None:
            for cand in free:
                if same_place(geom, target[cand][1]):
                    ti = cand
                    break
        used.add(ti)
        keep = same_place is None or same_place(geom, target[ti][1])
        rows.append({'action': 'keep' if keep else 'replace', 'name': name,
                     'source': si, 'target': ti})
    for ti, (name, _g) in sorted(enumerate(target),
                                 key=lambda x: norm_name(x[1][0])):
        if ti not in used:
            rows.append({'action': 'delete', 'name': name, 'source': None,
                         'target': ti})
    return rows


def same_grid_geometry(a, b, tol=POINT_TOL):
    """Grid geometry signatures (see grid_signature) on the same line /
    arc in plan, whatever their extents."""
    if a is None or b is None or a[0] != b[0]:
        return False
    if a[0] == 'line':
        (px, py), (dx, dy) = a[1], a[2]
        (qx, qy), (ex, ey) = b[1], b[2]
        if abs(dx * ey - dy * ex) > 1e-6:      # not parallel
            return False
        return abs((qx - px) * dy - (qy - py) * dx) <= tol  # distance to line
    (px, py), r = a[1], a[2]
    (qx, qy), s = b[1], b[2]
    return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5 <= tol and abs(r - s) <= tol


def _dist(p, q):
    return sum((a - b) ** 2 for a, b in zip(p, q)) ** 0.5


def same_box_geometry(a, b, tol=POINT_TOL):
    """Scope box signatures (see box_signature) with the same corners.
    When either could not be read, the name match is trusted."""
    if a is None or b is None:
        return True
    pa, pb = a[1], b[1]
    if len(pa) != len(pb):
        return False
    return all(any(_dist(p, q) <= tol for q in pb) for p in pa)


def same_plane_geometry(a, b, tol=POINT_TOL):
    """Reference plane signatures (see plane_signature) on the same plane,
    whatever their extents."""
    if a is None or b is None:
        return False
    p, n = a[1], a[2]
    q, m = b[1], b[2]
    cross = (n[1] * m[2] - n[2] * m[1], n[2] * m[0] - n[0] * m[2],
             n[0] * m[1] - n[1] * m[0])
    if sum(c * c for c in cross) ** 0.5 > 1e-6:   # not parallel
        return False
    return abs(sum((qi - pi) * ni for qi, pi, ni in zip(q, p, n))) <= tol


def same_points_geometry(a, b, tol=POINT_TOL):
    """Like same_box_geometry, but unreadable geometry never matches
    (for elements without a name, such as matchlines)."""
    if a is None or b is None:
        return False
    return same_box_geometry(a, b, tol)


def plan_unnamed(source, target, same_place):
    """Match elements without names by geometry. source, target: lists of
    geometry signatures. Rows {'action': 'keep'|'copy'|'delete', 'source',
    'target'} like plan_named."""
    used = set()
    rows = []
    for si, geom in enumerate(source):
        hit = None
        for ti, other in enumerate(target):
            if ti not in used and same_place(geom, other):
                hit = ti
                break
        if hit is None:
            rows.append({'action': 'copy', 'source': si, 'target': None})
        else:
            used.add(hit)
            rows.append({'action': 'keep', 'source': si, 'target': hit})
    for ti in range(len(target)):
        if ti not in used:
            rows.append({'action': 'delete', 'source': None, 'target': ti})
    return rows


def plan_project_info(source, target):
    """Project Information parameters worth copying.

    source: list of (name, storage, value, display) from the client model.
    target: dict name -> (storage, value, display, read_only) of the active
    project.
    Returns [(name, value, display, old_display)] for parameters that exist
    in the target with the same storage, are writable, have a value in the
    source and differ from the target.
    """
    rows = []
    seen = set()
    for name, storage, value, display in source:
        if name in seen or name not in target:
            continue
        seen.add(name)
        t_storage, t_value, old_display, read_only = target[name]
        if read_only or t_storage != storage:
            continue
        if value is None or (storage == 'String' and not (value or u'').strip()):
            continue
        if value == t_value:
            continue
        rows.append((name, value, display, old_display))
    return rows


def unique_name(base, used):
    """base, or 'base (2)', 'base (3)'... not in `used` (set, updated)."""
    name = base
    n = 2
    while norm_name(name) in used:
        name = u'{} ({})'.format(base, n)
        n += 1
    used.add(norm_name(name))
    return name


# ---------------------- source model ----------------------------------------

def loaded_links(doc):
    """[(link instance, link document)] for loaded Revit links."""
    out = []
    for inst in DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance):
        ldoc = inst.GetLinkDocument()
        if ldoc is not None:
            out.append((inst, ldoc))
    out.sort(key=lambda x: x[0].Name)
    return out


def is_identity(transform, tol=POINT_TOL):
    """True when the transform does not move or rotate (origin to origin)."""
    return (transform.Origin.GetLength() <= tol and
            transform.BasisX.IsAlmostEqualTo(DB.XYZ.BasisX) and
            transform.BasisY.IsAlmostEqualTo(DB.XYZ.BasisY) and
            transform.BasisZ.IsAlmostEqualTo(DB.XYZ.BasisZ))


def open_source(app, path):
    """(document, opened_here). Reuses the document if it is already open;
    otherwise opens it in the background, detached when workshared (the
    central file is never touched). Close it with close_source()."""
    target = path.replace('/', '\\').lower()
    for d in app.Documents:
        if (d.PathName or '').replace('/', '\\').lower() == target:
            return d, False
    model_path = DB.ModelPathUtils.ConvertUserVisiblePathToModelPath(path)
    opts = DB.OpenOptions()
    try:
        if DB.BasicFileInfo.Extract(path).IsWorkshared:
            opts.DetachFromCentralOption = \
                DB.DetachFromCentralOption.DetachAndPreserveWorksets
    except Exception:
        pass
    return app.OpenDocumentFile(model_path, opts), True


def close_source(doc, opened_here):
    if opened_here and doc is not None:
        try:
            doc.Close(False)
        except Exception:
            pass


# ---------------------- reading ---------------------------------------------

def levels(doc):
    return sorted(DB.FilteredElementCollector(doc).OfClass(DB.Level),
                  key=lambda l: l.ProjectElevation)


def grids(doc):
    return sorted(DB.FilteredElementCollector(doc).OfClass(DB.Grid),
                  key=lambda g: g.Name)


def scope_boxes(doc):
    return sorted(DB.FilteredElementCollector(doc)
                  .OfCategory(DB.BuiltInCategory.OST_VolumeOfInterest)
                  .WhereElementIsNotElementType(),
                  key=lambda s: s.Name)


def grid_signature(curve, transform=None):
    """Plain tuple describing a grid in plan (for same_grid_geometry):
    ('line', point, direction) or ('arc', center, radius); None for other
    curves. transform maps the curve into the active project."""
    if transform is not None:
        curve = curve.CreateTransformed(transform)
    if isinstance(curve, DB.Line):
        p, d = curve.GetEndPoint(0), curve.Direction
        length = (d.X ** 2 + d.Y ** 2) ** 0.5 or 1.0
        return ('line', (p.X, p.Y), (d.X / length, d.Y / length))
    if isinstance(curve, DB.Arc):
        c = curve.Center
        return ('arc', (c.X, c.Y), curve.Radius)
    return None


def reference_planes(doc):
    """Named reference planes (unnamed ones are left alone)."""
    return sorted([rp for rp in DB.FilteredElementCollector(doc)
                   .OfClass(DB.ReferencePlane)
                   if (rp.Name or u'').strip()],
                  key=lambda rp: rp.Name)


def plane_signature(rp, transform=None):
    """('plane', point, normal) of a reference plane in the active project."""
    p, n = rp.BubbleEnd, rp.Normal
    if transform is not None:
        p, n = transform.OfPoint(p), transform.OfVector(n)
    return ('plane', (p.X, p.Y, p.Z), (n.X, n.Y, n.Z))


def matchlines(doc):
    return list(DB.FilteredElementCollector(doc)
                .OfCategory(DB.BuiltInCategory.OST_Matchline)
                .WhereElementIsNotElementType())


def box_signature(element, transform=None):
    """('box', points) of an element in the active project, from the end
    points of its edges (scope box corners, matchline vertices); None if
    its geometry cannot be read."""
    try:
        geom = element.get_Geometry(DB.Options())
    except Exception:
        return None
    corners = []
    for g in geom or []:
        if not isinstance(g, DB.Line):
            continue
        for i in (0, 1):
            p = g.GetEndPoint(i)
            if transform is not None:
                p = transform.OfPoint(p)
            p = (p.X, p.Y, p.Z)
            if not any(_dist(p, q) <= POINT_TOL for q in corners):
                corners.append(p)
    return ('box', tuple(corners)) if corners else None


def views_using_scope_box(doc):
    """scope box id (int) -> [views] cropped by it."""
    out = {}
    for v in DB.FilteredElementCollector(doc).OfClass(DB.View):
        if v.IsTemplate:
            continue
        p = v.get_Parameter(DB.BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
        if p is None:
            continue
        sid = p.AsElementId()
        if sid is not None and sid != DB.ElementId.InvalidElementId:
            out.setdefault(_id_int(sid), []).append(v)
    return out


def assign_scope_box(views, scope_box):
    """Sets the scope box on the views; returns how many accepted it."""
    n = 0
    for v in views:
        p = v.get_Parameter(DB.BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
        if p is not None and not p.IsReadOnly:
            try:
                p.Set(scope_box.Id)
                n += 1
            except Exception:
                pass
    return n


def views_by_level(doc):
    """level id (int) -> [views] for views generated by a level."""
    out = {}
    for v in DB.FilteredElementCollector(doc).OfClass(DB.View):
        if v.IsTemplate:
            continue
        lvl = getattr(v, 'GenLevel', None)
        if lvl is not None:
            out.setdefault(_id_int(lvl.Id), []).append(v)
    return out


def delete_elements(doc, elements):
    """Deletes the elements (unpinning them first); returns how many
    elements Revit removed in total (views, hosted elements included)."""
    ids = List[DB.ElementId]()
    for el in elements:
        if el.Pinned:
            el.Pinned = False
        ids.Add(el.Id)
    if ids.Count == 0:
        return 0
    return doc.Delete(ids).Count


def rename_level_views(doc, level, old_name, used_names):
    """Views of the level still named like the level's old name get its
    new name. Returns the number of views renamed."""
    n = 0
    for v in views_by_level(doc).get(_id_int(level.Id), []):
        if norm_name(v.Name) == norm_name(old_name):
            try:
                v.Name = level.Name     # plan and ceiling plan may share it
            except Exception:
                v.Name = unique_name(level.Name, used_names)
            used_names.add(norm_name(v.Name))
            n += 1
    return n


def host_z(transform, z):
    """Elevation z of the source model in the active project."""
    return transform.OfPoint(DB.XYZ(0, 0, z)).Z


def _storage_name(param):
    st = param.StorageType
    if st == DB.StorageType.String:
        return 'String'
    if st == DB.StorageType.Integer:
        return 'Integer'
    if st == DB.StorageType.Double:
        return 'Double'
    return None


def _param_value(param, storage):
    if storage == 'String':
        return param.AsString() or u''
    if storage == 'Integer':
        return param.AsInteger()
    return round(param.AsDouble(), 9)


def _param_display(param, storage):
    if storage == 'String':
        return param.AsString() or u''
    try:
        text = param.AsValueString()
        if text:
            return text
    except Exception:
        pass
    return unicode(_param_value(param, storage))  # noqa: F821 (IronPython)


def project_info_params(doc):
    """[(name, storage, value, display, read_only, parameter)]"""
    out = []
    for p in doc.ProjectInformation.Parameters:
        storage = _storage_name(p)
        if storage is None or (not p.HasValue and storage != 'String'):
            continue
        out.append((p.Definition.Name, storage, _param_value(p, storage),
                    _param_display(p, storage), p.IsReadOnly, p))
    out.sort(key=lambda r: r[0])
    return out


# ---------------------- writing ---------------------------------------------

_HANDLER = []


def _copy_options():
    """Copy options that reuse the project's types when names match
    (no dialog, no 'Level Head 1' duplicates)."""
    if not _HANDLER:
        class _UseDestinationTypes(DB.IDuplicateTypeNamesHandler):
            def OnDuplicateTypeNamesFound(self, args):
                return DB.DuplicateTypeAction.UseDestinationTypes
        _HANDLER.append(_UseDestinationTypes())
    opts = DB.CopyPasteOptions()
    opts.SetDuplicateTypeNamesHandler(_HANDLER[0])
    return opts


def copy_element(src_doc, element, dst_doc, transform):
    """Copy one element; returns the new element (or raises)."""
    ids = List[DB.ElementId]([element.Id])
    new_ids = DB.ElementTransformUtils.CopyElements(
        src_doc, ids, dst_doc, transform, _copy_options())
    for nid in new_ids:
        return dst_doc.GetElement(nid)
    raise Exception('Revit did not copy the element')


def _move(doc, element, vector):
    if vector.GetLength() <= POINT_TOL / 16.0:
        return
    pinned = element.Pinned
    if pinned:
        element.Pinned = False
    DB.ElementTransformUtils.MoveElement(doc, element.Id, vector)
    if pinned:
        element.Pinned = True


def set_level_elevation(doc, level, z):
    _move(doc, level, DB.XYZ(0, 0, z - level.ProjectElevation))


def acquire_coordinates(doc, link_instance):
    doc.AcquireCoordinates(link_instance.Id)


def copy_project_position(src_doc, dst_doc):
    """Shared coordinates of the internal origin (east/west, north/south,
    elevation, angle to true north), for origin-to-origin models."""
    pos = src_doc.ActiveProjectLocation.GetProjectPosition(DB.XYZ.Zero)
    dst_doc.ActiveProjectLocation.SetProjectPosition(
        DB.XYZ.Zero,
        DB.ProjectPosition(pos.EastWest, pos.NorthSouth, pos.Elevation,
                           pos.Angle))


def copy_site_location(src_doc, dst_doc):
    src, dst = src_doc.SiteLocation, dst_doc.SiteLocation
    dst.Latitude = src.Latitude
    dst.Longitude = src.Longitude
    dst.TimeZone = src.TimeZone
    try:
        dst.PlaceName = src.PlaceName
    except Exception:
        pass


def project_base_point(doc):
    return DB.BasePoint.GetProjectBasePoint(doc)


def survey_point(doc):
    return DB.BasePoint.GetSurveyPoint(doc)


def move_project_base_point(src_doc, dst_doc, transform):
    """Moves the project base point to where the client model has it.
    Returns the distance moved (ft)."""
    want = transform.OfPoint(project_base_point(src_doc).Position)
    pbp = project_base_point(dst_doc)
    vector = want - pbp.Position
    _move(dst_doc, pbp, vector)
    return vector.GetLength()


def point_gap(src_point, dst_point, transform):
    """Distance (ft) between a source base point and the matching one in
    the active project."""
    return (transform.OfPoint(src_point.Position) - dst_point.Position).GetLength()


def levels_and_grids_workset(doc):
    """User workset named like 'Shared Levels and Grids', or None."""
    if not doc.IsWorkshared:
        return None
    for ws in DB.FilteredWorksetCollector(doc).OfKind(DB.WorksetKind.UserWorkset):
        name = ws.Name.lower()
        if 'grid' in name or 'level' in name or 'eje' in name or 'nivel' in name:
            return ws
    return None


def _id_int(eid):
    value = getattr(eid, 'Value', None)
    return int(value if value is not None else eid.IntegerValue)


def set_workset(element, workset):
    if workset is None:
        return
    p = element.get_Parameter(DB.BuiltInParameter.ELEM_PARTITION_PARAM)
    if p is not None and not p.IsReadOnly:
        p.Set(_id_int(workset.Id))


def default_structural_plan_type(doc):
    tid = doc.GetDefaultElementTypeId(DB.ElementTypeGroup.ViewTypeStructuralPlan)
    if tid is not None and tid != DB.ElementId.InvalidElementId:
        return tid
    for vft in DB.FilteredElementCollector(doc).OfClass(DB.ViewFamilyType):
        if vft.ViewFamily == DB.ViewFamily.StructuralPlan:
            return vft.Id
    return None


def plan_templates(doc):
    kinds = (DB.ViewType.EngineeringPlan, DB.ViewType.FloorPlan)
    return sorted([v for v in DB.FilteredElementCollector(doc).OfClass(DB.ViewPlan)
                   if v.IsTemplate and v.ViewType in kinds],
                  key=lambda v: v.Name)


def view_names(doc):
    return set(norm_name(v.Name)
               for v in DB.FilteredElementCollector(doc).OfClass(DB.View)
               if not v.IsTemplate)


def create_plan_view(doc, view_type_id, level, used_names, template=None):
    """Structural plan for the level; returns (view, warning or None)."""
    view = DB.ViewPlan.Create(doc, view_type_id, level.Id)
    view.Name = unique_name(level.Name, used_names)
    warning = None
    if template is not None:
        if view.IsValidViewTemplate(template.Id):
            view.ViewTemplateId = template.Id
        else:
            warning = u'template "{}" does not apply to this view'.format(template.Name)
    return view, warning


def format_value(units, spec, legacy_unit_type, value):
    """Value (internal units) formatted with the given Units."""
    try:
        return DB.UnitFormatUtils.Format(units, getattr(DB.SpecTypeId, spec),
                                         value, False)
    except Exception:
        pass
    try:
        return DB.UnitFormatUtils.Format(
            units, getattr(DB.UnitType, legacy_unit_type), value, False, False)
    except Exception:
        return None


def format_length(doc, feet):
    text = format_value(doc.GetUnits(), 'Length', 'UT_Length', feet)
    return text if text is not None else u'{:.3f} ft'.format(feet)


# Sample values (internal units) used to show how each model formats them.
UNIT_SAMPLES = [
    (u'Length', 'Length', 'UT_Length', 10.5729166),       # 10'-6 7/8"
    (u'Area', 'Area', 'UT_Area', 1234.5678),               # ft2
    (u'Volume', 'Volume', 'UT_Volume', 98.7654),           # ft3
    (u'Angle', 'Angle', 'UT_Angle', 0.4537856),            # 26.0 degrees
    (u'Slope', 'Slope', 'UT_Slope', 0.0208333),            # 1/4" per ft
]


def unit_differences(src_doc, dst_doc):
    """[(label, project text, client text)] for sample values the two
    models format differently."""
    out = []
    su, du = src_doc.GetUnits(), dst_doc.GetUnits()
    for label, spec, legacy, value in UNIT_SAMPLES:
        a = format_value(du, spec, legacy, value)
        b = format_value(su, spec, legacy, value)
        if a is not None and b is not None and a != b:
            out.append((label, a, b))
    return out


def copy_units(src_doc, dst_doc):
    dst_doc.SetUnits(src_doc.GetUnits())


def set_param(param, storage, value):
    if storage == 'String':
        param.Set(value or u'')
    elif storage == 'Integer':
        param.Set(int(value))
    else:
        param.Set(float(value))
