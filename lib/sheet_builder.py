# -*- coding: utf-8 -*-
"""Batch sheets: one new plan view per (level x scope box), each with a view
template and placed on its own new sheet. Shared helpers for the Create
Sheets button.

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


def _title_block_center(doc, sheet):
    """Center of the title block placed on the sheet (sheet coordinates)."""
    DB = _db()
    tbs = list(DB.FilteredElementCollector(doc, sheet.Id)
               .OfCategory(DB.BuiltInCategory.OST_TitleBlocks).WhereElementIsNotElementType())
    if tbs:
        bb = tbs[0].get_BoundingBox(sheet)
        if bb is not None:
            return (bb.Min + bb.Max) * 0.5
    outline = sheet.Outline
    return DB.XYZ((outline.Min.U + outline.Max.U) / 2.0, (outline.Min.V + outline.Max.V) / 2.0, 0)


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


def create_sheet_with_view(doc, title_block_id, number, name, view):
    """New sheet with the view placed at the center of the title block."""
    DB = _db()
    sheet = DB.ViewSheet.Create(doc, title_block_id)
    sheet.SheetNumber = number
    sheet.Name = name
    doc.Regenerate()   # the title block needs a bounding box before placing the view
    if not DB.Viewport.CanAddViewToSheet(doc, sheet.Id, view.Id):
        raise Exception(u'the view cannot be placed on the sheet')
    DB.Viewport.Create(doc, sheet.Id, view.Id, _title_block_center(doc, sheet))
    return sheet
