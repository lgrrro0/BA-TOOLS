# -*- coding: utf-8 -*-
"""Sheet list for the Create Sheets window: the rows, their validation and
their grouping into sheets. Plain Python on purpose (no Revit imports) so it
can be tested outside Revit; the window fills `catalog` from the model.

One row = one view to create or place:

    Kind            Structural Plan | Floor Plan   -> NEW plan view
                    Schedule | Legend              -> EXISTING view placed on the sheet
    Sheet Number    rows with the same number go on the same sheet; an
                    existing sheet number adds the views to that sheet;
                    empty (plans only) creates the view without a sheet
    Sheet Name, Title Block   only needed for new sheets (any row of the sheet)
    Level, Scope Box, View Template, View Name   for plans
    Existing View   for schedules / legends
"""

PLAN_KINDS = (u'Structural Plan', u'Floor Plan')
PLACE_KINDS = (u'Schedule', u'Legend')
KINDS = PLAN_KINDS + PLACE_KINDS

# (field, header) in column order; Status is filled by validate()
COLUMNS = [
    ('SheetNumber', u'Sheet Number'),
    ('SheetName', u'Sheet Name'),
    ('TitleBlock', u'Title Block'),
    ('Kind', u'Kind'),
    ('Level', u'Level'),
    ('ScopeBox', u'Scope Box'),
    ('Template', u'View Template'),
    ('ViewName', u'View Name (new plan)'),
    ('ExistingView', u'Schedule / Legend'),
    ('Status', u'Status'),
]
FIELDS = [f for f, _ in COLUMNS]
INPUT_FIELDS = [f for f in FIELDS if f != 'Status']

ERROR = u'⚠ '   # statuses that start with this are not created


def empty_row(**values):
    row = dict((f, u'') for f in FIELDS)
    row.update(values)
    return row


def is_blank(row):
    return not any((row.get(f) or u'').strip() for f in INPUT_FIELDS)


def clean(row):
    return dict((f, (row.get(f) or u'').strip()) for f in FIELDS)


def is_error(status):
    return status.startswith(ERROR)


def _sheet_info(rows):
    """{sheet number: (name, title block, [conflict messages])} from the rows
    that carry them (the first non-empty value wins)."""
    info = {}
    for r in rows:
        num = r['SheetNumber']
        if not num:
            continue
        name, tb, conflicts = info.get(num, (u'', u'', []))
        if r['SheetName']:
            if not name:
                name = r['SheetName']
            elif r['SheetName'] != name:
                conflicts.append(u"sheet name differs from '%s'" % name)
        if r['TitleBlock']:
            if not tb:
                tb = r['TitleBlock']
            elif r['TitleBlock'] != tb:
                conflicts.append(u"title block differs from '%s'" % tb)
        info[num] = (name, tb, conflicts)
    return info


def validate(rows, catalog):
    """Status text for every row ('' for blank rows). Errors start with ERROR.

    catalog keys (all sets of names unless noted):
        levels, scope_boxes, title_blocks, schedules, legends, sheets (numbers)
        templates: {template name: set of plan kinds it can be applied to}
        views: {plan kind: set of existing view names of that kind}
    """
    rows = [clean(r) for r in rows]
    sheets = _sheet_info(rows)
    seen_views = dict((k, set()) for k in PLAN_KINDS)
    statuses = []
    for r in rows:
        if is_blank(r):
            statuses.append(u'')
            continue
        errors, notes = [], []
        kind, num = r['Kind'], r['SheetNumber']

        if kind not in KINDS:
            errors.append(u'choose a kind' if not kind else u"unknown kind '%s'" % kind)
        elif kind in PLAN_KINDS:
            if not r['Level']:
                errors.append(u'level missing')
            elif r['Level'] not in catalog['levels']:
                errors.append(u"level '%s' not found" % r['Level'])
            if r['ScopeBox'] and r['ScopeBox'] not in catalog['scope_boxes']:
                errors.append(u"scope box '%s' not found" % r['ScopeBox'])
            if r['Template']:
                kinds = catalog['templates'].get(r['Template'])
                if kinds is None:
                    errors.append(u"view template '%s' not found" % r['Template'])
                elif kind not in kinds:
                    errors.append(u'view template is not for %s views' % kind)
            name = r['ViewName']
            if not name:
                errors.append(u'view name missing')
            elif name in catalog['views'].get(kind, ()):
                errors.append(u'a %s with this name already exists' % kind)
            elif name in seen_views[kind]:
                errors.append(u'view name repeated in the list')
            else:
                seen_views[kind].add(name)
            notes.append(u'new view')
        else:
            pool = catalog['schedules'] if kind == u'Schedule' else catalog['legends']
            if not r['ExistingView']:
                errors.append(u'choose the %s' % kind.lower())
            elif r['ExistingView'] not in pool:
                errors.append(u"%s '%s' not found" % (kind.lower(), r['ExistingView']))
            if not num:
                errors.append(u'a %s needs a sheet number' % kind.lower())

        if num:
            name, tb, conflicts = sheets[num]
            errors.extend(conflicts)
            if num in catalog['sheets']:
                notes.append(u'existing sheet')
            else:
                if not name:
                    errors.append(u'sheet name missing')
                if not tb:
                    errors.append(u'title block missing')
                elif tb not in catalog['title_blocks']:
                    errors.append(u"title block '%s' not found" % tb)
                notes.append(u'new sheet')
        statuses.append(ERROR + u'; '.join(errors) if errors else u'OK · ' + u', '.join(notes))
    return statuses


def group_rows(rows, statuses):
    """Rows that passed validation, grouped by sheet in order of appearance:
    [(sheet number or None, sheet name, title block, [rows])]. Plans without a
    sheet number are one group each (view only)."""
    rows = [clean(r) for r in rows]
    sheets = _sheet_info(rows)
    groups, by_num = [], {}
    for r, st in zip(rows, statuses):
        if not st or is_error(st):
            continue
        num = r['SheetNumber']
        if not num:
            groups.append((None, u'', u'', [r]))
            continue
        if num not in by_num:
            name, tb, _ = sheets[num]
            by_num[num] = (num, name, tb, [])
            groups.append(by_num[num])
        by_num[num][3].append(r)
    return groups
