# -*- coding: utf-8 -*-
"""Creates many sheets at once, each with a NEW plan view (Structural Plan or
Floor Plan) cropped to a scope box and with a view template.

1. Choose the view kind: Structural Plan or Floor Plan
2. Choose the levels
3. Choose the scope boxes (or "No scope box")
4. Settings: view type, view template, title block and the patterns for view
   names, sheet numbers and sheet names
5. Review the list: rows that would clash with existing views/sheets are
   unchecked and marked; uncheck anything you do not want
6. One view + one sheet per level x scope box is created

Patterns use {level} {scope} {L} {S} {N}, e.g. sheet number "S-{L}{S:02d}"
gives S-201 for the 2nd level and the 1st scope box (see lib/sheet_builder.py).
Everything is one undo step; a row that fails is rolled back alone."""
__title__ = "Create\nSheets"
__author__ = "Luis Guerrero"

from pyrevit import revit, DB, forms, script
from rpw.ui.forms import FlexForm, Label, TextBox, ComboBox, CheckBox, Separator, Button

import sheet_builder as sb

doc = revit.doc
output = script.get_output()
config = script.get_config()

NO_SCOPE = u'<No scope box>'
NO_TEMPLATE = u'<None>'
KINDS = {
    u'Structural Plan': (DB.ViewFamily.StructuralPlan, DB.ViewType.EngineeringPlan),
    u'Floor Plan': (DB.ViewFamily.FloorPlan, DB.ViewType.FloorPlan),
}


def cfg(name, default):
    try:
        value = config.get_option(name, default)
        return value if value is not None else default
    except Exception:
        return default


class Choice(object):
    def __init__(self, name, value):
        self.name = name
        self.value = value


# 1. View kind ------------------------------------------------------------------
kind = forms.CommandSwitchWindow.show(sorted(KINDS), message='Kind of plan view to create')
if not kind:
    script.exit()
view_family, view_type = KINDS[kind]
vfts = sb.view_family_types(doc, view_family)
if not vfts:
    forms.alert('The model has no %s view type.' % kind, exitscript=True)

# 2. Levels ---------------------------------------------------------------------
all_levels = sb.levels_by_elevation(doc)
picked = forms.SelectFromList.show(
    [forms.TemplateListItem(Choice(u'%s   (%s)' % (l.Name, l.LookupParameter('Elevation').AsValueString()
                                                    if l.LookupParameter('Elevation') else ''), l),
                            name_attr='name') for l in all_levels],
    title='Levels', multiselect=True, button_name='Next', width=450)
if not picked:
    script.exit()
levels = [c.value for c in picked]

# 3. Scope boxes ----------------------------------------------------------------
all_scopes = sb.scope_boxes(doc)
scope_items = [forms.TemplateListItem(Choice(NO_SCOPE, None), checked=not all_scopes, name_attr='name')]
scope_items += [forms.TemplateListItem(Choice(b.Name, b), name_attr='name') for b in all_scopes]
picked = forms.SelectFromList.show(scope_items, title='Scope boxes (one view per level and scope box)',
                                   multiselect=True, button_name='Next', width=450)
if not picked:
    script.exit()
scopes = [c.value for c in picked]
scopes.sort(key=lambda b: (b is not None, b.Name if b is not None else u''))

# 4. Settings -------------------------------------------------------------------
vft_opts = dict((sb.get_name(t), t) for t in vfts)
tpl_opts = {NO_TEMPLATE: None}
tpl_opts.update(dict((t.Name, t) for t in sb.plan_templates(doc, view_type)))
tb_opts = dict((u'%s: %s' % (t.FamilyName, sb.get_name(t)), t) for t in sb.title_blocks(doc))


def pick_default(options, saved):
    return saved if saved in options else sorted(options)[0]


components = [
    Label(u'View type (%s):' % kind),
    ComboBox('vft', vft_opts, default=pick_default(vft_opts, cfg('vft_' + view_type.ToString(), None))),
    Label(u'View template:'),
    ComboBox('template', tpl_opts, default=pick_default(tpl_opts, cfg('template_' + view_type.ToString(),
                                                                       NO_TEMPLATE))),
    Label(u'View name pattern:'),
    TextBox('view_name', default=cfg('view_name', sb.DEFAULT_VIEW_NAME)),
    Separator(),
    CheckBox('make_sheets', u'Create a sheet for each view', default=bool(tb_opts) and cfg('make_sheets', True)),
]
if tb_opts:
    components += [
        Label(u'Title block:'),
        ComboBox('title_block', tb_opts, default=pick_default(tb_opts, cfg('title_block', None))),
        Label(u'Sheet number pattern:'),
        TextBox('sheet_number', default=cfg('sheet_number', sb.DEFAULT_SHEET_NUMBER)),
        Label(u'Sheet name pattern:'),
        TextBox('sheet_name', default=cfg('sheet_name', sb.DEFAULT_SHEET_NAME)),
    ]
components += [
    Separator(),
    Label(sb.TOKEN_HELP, Width=520, Height=40),
    Button(u'Preview'),
]
form = FlexForm(u'Create Sheets · settings', components, Width=560)
if not form.show():
    script.exit()
v = form.values
make_sheets = bool(tb_opts) and bool(v.get('make_sheets'))
patterns = {
    'view_name': v['view_name'],
    'sheet_number': v.get('sheet_number') if make_sheets else None,
    'sheet_name': v.get('sheet_name') if make_sheets else None,
}

try:
    for name, value in (('view_name', v['view_name']), ('make_sheets', make_sheets),
                        ('sheet_number', v.get('sheet_number', sb.DEFAULT_SHEET_NUMBER)),
                        ('sheet_name', v.get('sheet_name', sb.DEFAULT_SHEET_NAME))):
        setattr(config, name, value)
    setattr(config, 'vft_' + view_type.ToString(), sb.get_name(v['vft']))
    setattr(config, 'template_' + view_type.ToString(),
            v['template'].Name if v['template'] is not None else NO_TEMPLATE)
    if make_sheets:
        config.title_block = u'%s: %s' % (v['title_block'].FamilyName, sb.get_name(v['title_block']))
    script.save_config()
except Exception:
    pass  # remembering the settings is optional

# 5. Preview --------------------------------------------------------------------
try:
    items = sb.plan_items(
        [l.Name for l in levels], [b.Name if b is not None else None for b in scopes],
        [l.Name for l in all_levels], [b.Name for b in all_scopes], patterns,
        sb.existing_sheet_numbers(doc), sb.existing_view_names(doc, view_type))
except sb.PatternError as ex:
    forms.alert(u'%s\n\n%s' % (ex, sb.TOKEN_HELP), exitscript=True)

level_by_name = dict((l.Name, l) for l in levels)
scope_by_name = dict((b.Name, b) for b in scopes if b is not None)


def row_label(it):
    head = u'%s  ·  %s' % (it['sheet_number'], it['sheet_name']) if make_sheets else it['view_name']
    tail = u'   [view: %s]' % it['view_name'] if make_sheets else u''
    return head + tail + (u'   ⚠ %s' % it['problem'] if it['problem'] else u'')


picked = forms.SelectFromList.show(
    [forms.TemplateListItem(Choice(row_label(it), it), checked=not it['problem'], name_attr='name')
     for it in items],
    title=u'%d %s to create (rows with ⚠ are skipped)' % (
        sum(1 for it in items if not it['problem']), u'sheets' if make_sheets else u'views'),
    multiselect=True, button_name=u'Create', width=900, height=600)
if not picked:
    script.exit()
todo = [c.value for c in picked if not c.value['problem']]
skipped = [c.value for c in picked if c.value['problem']]

# 6. Create ---------------------------------------------------------------------
done, failed = [], []
with revit.Transaction(u'Create sheets'):
    for it in todo:
        st = DB.SubTransaction(doc)
        st.Start()
        try:
            view, warning = sb.create_view(doc, v['vft'].Id, level_by_name[it['level']], it['view_name'],
                                           scope_by_name.get(it['scope']), v['template'])
            sheet = None
            if make_sheets:
                sheet = sb.create_sheet_with_view(doc, v['title_block'].Id, it['sheet_number'],
                                                  it['sheet_name'], view)
            st.Commit()
            done.append((it, view, sheet, warning))
        except Exception as ex:
            st.RollBack()
            failed.append((it, u'%s' % ex))

# 7. Report ---------------------------------------------------------------------
output.print_md(u'## Create sheets · %s' % kind)
output.print_md(u'Created **%d** · failed **%d** · skipped **%d**' % (len(done), len(failed), len(skipped)))
if done:
    rows = []
    for it, view, sheet, warning in done:
        rows.append((output.linkify(sheet.Id, it['sheet_number']) if sheet else u'-',
                     it['sheet_name'] or u'-', output.linkify(view.Id, it['view_name']), warning or u''))
    output.print_table(rows, columns=['Sheet', 'Sheet name', 'View', 'Warning'])
if failed:
    output.print_md(u'### Failed')
    output.print_table([(it['sheet_number'] or u'-', it['view_name'], why) for it, why in failed],
                       columns=['Sheet', 'View', 'Error'])
if skipped:
    output.print_md(u'### Skipped')
    output.print_table([(it['sheet_number'] or u'-', it['view_name'], it['problem']) for it in skipped],
                       columns=['Sheet', 'View', 'Reason'])
