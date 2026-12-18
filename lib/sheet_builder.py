# -*- coding: utf-8 -*-
"""Revit helpers for the Create Sheets button: new plan views (scope box +
view template), new sheets, and placing plans, schedules and legends on a
sheet. The list rows themselves live in sheet_list.py.

The "Add levels x scope boxes" button fills rows from patterns (plan_items).
Names and numbers come from patterns (Python format syntax) with these tokens:

    {level}  level name                    LEVEL 2
    {scope}  scope box name ('' if none)   ZONE A
    {L}      level number: position among ALL levels by elevation (1 = lowest)
    {S}      scope box number: position among ALL scope boxes by name (1 = first)
    {N}      running counter of the sheets being created (1, 2, 3...)

Format specs work as usual: {S:02d} -> 01, 02...   Examples:
    sheet number  "S-{L}{S:02d}"           -> S-201
    sheet name    "FRAMING PLAN - {scope}" -> FRAMING PLAN - ZONE A
    view name     "{level} - {scope}"      -> LEVEL 2 - ZONE A

{L} and {S} are based on every level / scope box in the model, not only the
selected ones, so the same level always gets the same number between runs.

The planning part (plan_items) only uses plain values so it can be tested
outside Revit; the Revit part is in the functions below it.
"""

DEFAULT_VIEW_NAME = u"{level} - {scope}"
DEFAULT_SHEET_NUMBER = u"S-{L}{S:02d}"
DEFAULT_SHEET_NAME = u"{level} - {scope}"

TOKEN_HELP = (u"Tokens: {level} {scope} {L} level no. {S} scope box no. {N} counter  "
              u"(e.g. S-{L}{S:02d})")

_TRIM = u' -_·.,'


class PatternError(ValueError):
    pass


def format_name(pattern, values):
    """Applies a pattern; with no scope box, leftover separators at the ends
    ('LEVEL 2 - ') are trimmed and doubled ones (' -  - ') collapsed."""
    try:
        text = pattern.format(**values)
    except (KeyError, IndexError, ValueError) as ex:
        raise PatternError(u"Invalid pattern '{}': {}".format(pattern, ex))
    if not values.get('scope'):
        for sep in (u' -  - ', u' - - ', u' _  _ '):
            text = text.replace(sep, u' - ')
        text = text.strip(_TRIM)
    return text.strip()


def plan_items(levels, scopes, all_level_names, all_scope_names, patterns,
               existing_sheet_numbers, existing_view_names):
    """List of dicts, one per (level, scope) in the given order:
        level, scope (or None), view_name, sheet_number, sheet_name, problem

    levels / scopes: names selected (scopes may be [None] for "no scope box").
    all_level_names: every level name sorted by elevation (for {L}).
    all_scope_names: every scope box name sorted by name (for {S}).
    patterns: dict with 'view_name', 'sheet_number', 'sheet_name'
              (sheet_* may be None when no sheets are created).
    existing_*: sets of names already in the model.
    problem: '' or why that row cannot be created (duplicates included).
    Raises PatternError if a pattern is invalid."""
    items = []
    seen_numbers, seen_views = set(), set()
    n = 0
    for level in levels:
        for scope in scopes:
            n += 1
            values = {
                'level': level,
                'scope': scope or u'',
                'L': all_level_names.index(level) + 1 if level in all_level_names else 0,
                'S': all_scope_names.index(scope) + 1 if scope in all_scope_names else 0,
                'N': n,
            }
            view_name = format_name(patterns['view_name'], values)
            sheet_number = sheet_name = None
            if patterns.get('sheet_number') is not None:
                sheet_number = format_name(patterns['sheet_number'], values)
                sheet_name = format_name(patterns['sheet_name'], values)

            problems = []
            if not view_name:
                problems.append(u'empty view name')
            elif view_name in existing_view_names:
                problems.append(u'view name already exists')
            elif view_name in seen_views:
                problems.append(u'view name repeated in this batch')
            if sheet_number is not None:
                if not sheet_number:
                    problems.append(u'empty sheet number')
                elif sheet_number in existing_sheet_numbers:
                    problems.append(u'sheet number already exists')
                elif sheet_number in seen_numbers:
                    problems.append(u'sheet number repeated in this batch')
            if not problems:
                seen_views.add(view_name)
                if sheet_number:
                    seen_numbers.add(sheet_number)
            items.append({
                'level': level, 'scope': scope,
                'view_name': view_name,
                'sheet_number': sheet_number, 'sheet_name': sheet_name,
                'problem': u'; '.join(problems),
            })
    return items


# ---------------------- Revit ------------------------------------------------

def _db():
    import Autodesk.Revit.DB as DB
    return DB


def get_name(element):
    """Element.Name that also works on IronPython with Revit 2022+."""
    DB = _db()
    return DB.Element.Name.__get__(element)


def view_family_types(doc, view_family):
    DB = _db()
    return sorted((t for t in DB.FilteredElementCollector(doc).OfClass(DB.ViewFamilyType)
                   if t.ViewFamily == view_family), key=get_name)


def levels_by_elevation(doc):
    DB = _db()
    return sorted(DB.FilteredElementCollector(doc).OfClass(DB.Level), key=lambda l: l.Elevation)


def scope_boxes(doc):
    DB = _db()
    boxes = (DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_VolumeOfInterest)
             .WhereElementIsNotElementType())
    return sorted(boxes, key=lambda b: b.Name)


def plan_templates(doc, view_type):
    """View templates for views of this ViewType (FloorPlan / EngineeringPlan)."""
    DB = _db()
    return sorted((v for v in DB.FilteredElementCollector(doc).OfClass(DB.View)
                   if v.IsTemplate and v.ViewType == view_type), key=lambda v: v.Name)


def title_blocks(doc):
    DB = _db()
    types = (DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_TitleBlocks)
             .WhereElementIsElementType())
    return sorted(types, key=lambda t: u'{}: {}'.format(t.FamilyName, get_name(t)))


def existing_view_names(doc, view_type):
    DB = _db()
    return set(v.Name for v in DB.FilteredElementCollector(doc).OfClass(DB.View)
               if not v.IsTemplate and v.ViewType == view_type)


def existing_sheet_numbers(doc):
    DB = _db()
    return set(s.SheetNumber for s in DB.FilteredElementCollector(doc).OfClass(DB.ViewSheet))


def legends(doc):
    DB = _db()
    return sorted((v for v in DB.FilteredElementCollector(doc).OfClass(DB.View)
                   if v.ViewType == DB.ViewType.Legend and not v.IsTemplate), key=lambda v: v.Name)


def default_view_type_id(doc, view_family):
    """The project's default view type for Structural / Floor plans, or the first one."""
    DB = _db()
    group = {DB.ViewFamily.StructuralPlan: DB.ElementTypeGroup.ViewTypeStructuralPlan,
             DB.ViewFamily.FloorPlan: DB.ElementTypeGroup.ViewTypeFloorPlan}.get(view_family)
    if group is not None:
        tid = doc.GetDefaultElementTypeId(group)
        if tid is not None and tid != DB.ElementId.InvalidElementId:
            return tid
    types = view_family_types(doc, view_family)
    return types[0].Id if types else None


def _title_block_box(doc, sheet):
    """(min x, min y, max x, max y) of the title block on the sheet, or of the sheet outline."""
    DB = _db()
    tbs = list(DB.FilteredElementCollector(doc, sheet.Id)
               .OfCategory(DB.BuiltInCategory.OST_TitleBlocks).WhereElementIsNotElementType())
    if tbs:
        bb = tbs[0].get_BoundingBox(sheet)
        if bb is not None:
            return bb.Min.X, bb.Min.Y, bb.Max.X, bb.Max.Y
    o = sheet.Outline
    return o.Min.U, o.Min.V, o.Max.U, o.Max.V


SHEET_MARGIN = 0.75 / 12.0   # ft on paper: 3/4" from the title block edge
SHEET_GAP = 0.25 / 12.0      # ft on paper: between stacked schedules/legends


def create_view(doc, view_type_id, level, view_name, scope_box=None, template=None):
    """New plan view on level, named, cropped to the scope box and with the
    view template. Returns (view, warning or '')."""
    DB = _db()
    view = DB.ViewPlan.Create(doc, view_type_id, level.Id)
    view.Name = view_name
    warning = u''
    if scope_box is not None:
        view.CropBoxActive = True
        p = view.get_Parameter(DB.BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
        if p is None or p.IsReadOnly:
            warning = u'scope box could not be assigned'
        else:
            p.Set(scope_box.Id)
    if template is not None:
        if view.IsValidViewTemplate(template.Id):
            view.ViewTemplateId = template.Id
        else:
            warning = (warning + u'; ' if warning else u'') + u'view template not valid for this view'
    return view, warning


def create_sheet(doc, title_block_id, number, name):
    DB = _db()
    sheet = DB.ViewSheet.Create(doc, title_block_id)
    sheet.SheetNumber = number
    sheet.Name = name
    return sheet


def place_on_sheet(doc, sheet, plans, side_views):
    """Places the views on the sheet (a starting layout, meant to be adjusted):
    schedules and legends (side_views) stacked from the top-left corner of the
    title block downward; plans side by side, centered in the space to their
    right (or in the whole title block when there are no side views).
    Raises if Revit refuses a view (e.g. a plan already on another sheet)."""
    DB = _db()
    doc.Regenerate()   # the title block needs a bounding box
    x0, y0, x1, y1 = _title_block_box(doc, sheet)
    left, top = x0 + SHEET_MARGIN, y1 - SHEET_MARGIN
    column_width = 0.0
    for v in side_views:
        if isinstance(v, DB.ViewSchedule):
            el = DB.ScheduleSheetInstance.Create(doc, sheet.Id, v.Id, DB.XYZ(left, top, 0))
        else:
            if not DB.Viewport.CanAddViewToSheet(doc, sheet.Id, v.Id):
                raise Exception(u"'%s' cannot be placed on this sheet" % v.Name)
            el = DB.Viewport.Create(doc, sheet.Id, v.Id, DB.XYZ(left, top, 0))
        doc.Regenerate()
        bb = el.get_BoundingBox(sheet)
        if bb is None:
            continue
        DB.ElementTransformUtils.MoveElement(doc, el.Id, DB.XYZ(left - bb.Min.X, top - bb.Max.Y, 0))
        top -= (bb.Max.Y - bb.Min.Y) + SHEET_GAP
        column_width = max(column_width, bb.Max.X - bb.Min.X)
    if not plans:
        return
    start = left + column_width + SHEET_MARGIN if column_width else x0
    slot = (x1 - start) / float(len(plans))
    cy = (y0 + y1) / 2.0
    for i, v in enumerate(plans):
        if not DB.Viewport.CanAddViewToSheet(doc, sheet.Id, v.Id):
            raise Exception(u"'%s' cannot be placed on this sheet" % v.Name)
        DB.Viewport.Create(doc, sheet.Id, v.Id, DB.XYZ(start + slot * (i + 0.5), cy, 0))
