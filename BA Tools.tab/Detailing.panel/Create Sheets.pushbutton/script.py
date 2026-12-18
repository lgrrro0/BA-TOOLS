# -*- coding: utf-8 -*-
"""Creates sheets and views from a list, like a spreadsheet.

Each row is one view:
  - Structural Plan / Floor Plan: a NEW plan view with level, scope box,
    view template and view name
  - Schedule / Legend: an EXISTING schedule or legend placed on the sheet

Rows with the same Sheet Number go on the same sheet (new sheets need a
sheet name and title block in any of their rows). An existing sheet number
adds the views to that sheet. Plans without a sheet number are created as
views only.

"Add levels x scope boxes..." fills plan rows from patterns such as
S-{L}{S:02d}. "Check" shows the status of every row; "Create" makes the valid
rows and skips the rest. The list is kept per model between runs, and rows
that were not created stay in it.

Views are placed as a starting layout: schedules and legends stacked at the
top left of the title block, plans side by side to their right."""
__title__ = "Create\nSheets"
__author__ = "Luis Guerrero"

import io
import json
import os

import clr
clr.AddReference('System.Data')
# WPF assemblies must be loaded before importing System.Windows.*
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')
from System import DBNull
from System.Data import DataTable, DataRowView, DataRowState
from System.Windows.Controls import DataGridTextColumn, DataGridComboBoxColumn, DataGridLength, DataGridEditingUnit
from System.Windows.Data import Binding

from pyrevit import revit, DB, forms, script

import sheet_list as sl
import sheet_builder as sb
import schedule_export as se

doc = revit.doc
output = script.get_output()
config = script.get_config()

XAML = os.path.join(os.path.dirname(__file__), 'CreateSheets.xaml')
NO_SCOPE = u'<No scope box>'
VIEW_FAMILY = {u'Structural Plan': DB.ViewFamily.StructuralPlan, u'Floor Plan': DB.ViewFamily.FloorPlan}
VIEW_TYPE = {u'Structural Plan': DB.ViewType.EngineeringPlan, u'Floor Plan': DB.ViewType.FloorPlan}
WIDTHS = {'SheetNumber': 90, 'SheetName': 190, 'TitleBlock': 170, 'Kind': 110, 'Level': 110,
          'ScopeBox': 110, 'Template': 160, 'ViewName': 190, 'ExistingView': 170, 'Status': 260}
COPY_ON_ADD = ('SheetNumber', 'SheetName', 'TitleBlock', 'Kind', 'Template')


def list_file():
    try:
        return script.get_document_data_file('create_sheets_list', 'json')
    except Exception:
        return None


def load_list():
    path = list_file()
    if not path or not os.path.isfile(path):
        return []
    try:
        with io.open(path, 'r', encoding='utf-8') as f:
            rows = json.loads(f.read())
        return [sl.empty_row(**dict((k, v) for k, v in r.items() if k in sl.INPUT_FIELDS)) for r in rows]
    except Exception:
        return []


def save_list(rows):
    path = list_file()
    if not path:
        return
    keep = [dict((f, r.get(f, u'')) for f in sl.INPUT_FIELDS) for r in rows if not sl.is_blank(r)]
    try:
        text = json.dumps(keep, ensure_ascii=True, indent=1)   # ASCII only: same result on IronPython 2 and 3
        with io.open(path, 'w', encoding='utf-8') as f:
            f.write(u'%s' % text)
    except Exception:
        pass


class Catalog(object):
    """What the model has, by name."""

    def __init__(self, doc):
        self.levels = sb.levels_by_elevation(doc)
        self.level_by_name = dict((l.Name, l) for l in self.levels)
        self.scopes = sb.scope_boxes(doc)
        self.scope_by_name = dict((b.Name, b) for b in self.scopes)
        self.templates = {}   # name -> {kind: template}
        for kind, vt in VIEW_TYPE.items():
            for t in sb.plan_templates(doc, vt):
                self.templates.setdefault(t.Name, {})[kind] = t
        self.title_blocks = dict((u'%s: %s' % (t.FamilyName, sb.get_name(t)), t) for t in sb.title_blocks(doc))
        self.schedules = dict((s.Name, s) for s in se.list_schedules(doc))
        self.legends = dict((v.Name, v) for v in sb.legends(doc))
        self.sheets = dict((s.SheetNumber, s) for s in DB.FilteredElementCollector(doc).OfClass(DB.ViewSheet))
        self.views = dict((kind, sb.existing_view_names(doc, vt)) for kind, vt in VIEW_TYPE.items())

    def for_validation(self):
        return {
            'levels': set(self.level_by_name), 'scope_boxes': set(self.scope_by_name),
            'title_blocks': set(self.title_blocks), 'schedules': set(self.schedules),
            'legends': set(self.legends), 'sheets': set(self.sheets), 'views': self.views,
            'templates': dict((name, set(by_kind)) for name, by_kind in self.templates.items()),
        }


def _text(value):
    if value is None or isinstance(value, DBNull):
        return u''
    return u'%s' % value


class SheetListWindow(forms.WPFWindow):
    def __init__(self, catalog, rows):
        forms.WPFWindow.__init__(self, XAML)
        self.cat = catalog
        self.accepted = False
        self.result = None
        self.table = DataTable('rows')
        for f in sl.FIELDS + ['StatusKind']:
            self.table.Columns.Add(f)
        self._build_columns()
        self.grid.ItemsSource = self.table.DefaultView
        for r in rows or [sl.empty_row()]:
            self.add(r)
        if rows:
            self.check()

    # ---- grid ---------------------------------------------------------------
    def _build_columns(self):
        c = self.cat
        options = {
            'TitleBlock': [u''] + sorted(c.title_blocks),
            'Kind': list(sl.KINDS),
            'Level': [u''] + [l.Name for l in c.levels],
            'ScopeBox': [u''] + [b.Name for b in c.scopes],
            'Template': [u''] + sorted(c.templates),
            'ExistingView': [u''] + sorted(c.schedules) + sorted(c.legends),
        }
        for field, header in sl.COLUMNS:
            if field in options:
                col = DataGridComboBoxColumn()
                col.ItemsSource = options[field]
                col.SelectedItemBinding = Binding(field)
            else:
                col = DataGridTextColumn()
                col.Binding = Binding(field)
                col.IsReadOnly = field == 'Status'
            col.Header = header
            col.Width = DataGridLength(WIDTHS.get(field, 120))
            self.grid.Columns.Add(col)

    def commit(self):
        try:
            self.grid.CommitEdit(DataGridEditingUnit.Cell, True)
            self.grid.CommitEdit(DataGridEditingUnit.Row, True)
        except Exception:
            pass

    def live_rows(self):
        return [r for r in self.table.Rows if r.RowState not in (DataRowState.Deleted, DataRowState.Detached)]

    def rows(self):
        self.commit()
        return [dict((f, _text(r[f]).strip()) for f in sl.FIELDS) for r in self.live_rows()]

    def add(self, values, index=None):
        r = self.table.NewRow()
        for f in sl.FIELDS:
            r[f] = values.get(f, u'') or u''
        r['StatusKind'] = u''
        if index is None or index >= self.table.Rows.Count:
            self.table.Rows.Add(r)
        else:
            self.table.Rows.InsertAt(r, index)
        return r

    def selected(self):
        """Selected DataRows in list order."""
        rows = [it.Row for it in self.grid.SelectedItems if isinstance(it, DataRowView)]
        return sorted(rows, key=lambda r: self.table.Rows.IndexOf(r))

    def select(self, rows):
        self.grid.SelectedItems.Clear()
        for item in self.grid.Items:
            if isinstance(item, DataRowView) and item.Row in rows:
                self.grid.SelectedItems.Add(item)
                self.grid.ScrollIntoView(item)

    def insert_index(self):
        sel = self.selected()
        return self.table.Rows.IndexOf(sel[-1]) + 1 if sel else self.table.Rows.Count

    def reference(self):
        """Row used for defaults: last selected, else last row."""
        sel = self.selected()
        rows = self.live_rows()
        src = sel[-1] if sel else (rows[-1] if rows else None)
        return dict((f, _text(src[f])) for f in sl.FIELDS) if src is not None else sl.empty_row()

    def drop_blank_rows(self):
        for r in self.live_rows():
            if sl.is_blank(dict((f, _text(r[f])) for f in sl.FIELDS)):
                r.Delete()

    def check(self):
        rows = self.rows()
        statuses = sl.validate(rows, self.cat.for_validation())
        for r, st in zip(self.live_rows(), statuses):
            r['Status'] = st
            r['StatusKind'] = u'error' if sl.is_error(st) else (u'ok' if st else u'')
        filled = [s for s in statuses if s]
        bad = sum(1 for s in filled if sl.is_error(s))
        sheets = len(set(r['SheetNumber'] for r, s in zip(rows, statuses)
                         if s and not sl.is_error(s) and r['SheetNumber']))
        self.summary_tb.Text = u'%d rows · %d ready (%d sheets) · %d with problems' % (
            len(filled), len(filled) - bad, sheets, bad)
        return rows, statuses

    # ---- buttons --------------------------------------------------------------
    def add_click(self, sender, args):
        self.commit()
        ref = self.reference()
        values = sl.empty_row(**dict((f, ref.get(f, u'')) for f in COPY_ON_ADD))
        if values['Kind'] not in sl.PLAN_KINDS:
            values['Template'] = u''
        row = self.add(values, self.insert_index())
        self.select([row])

    def duplicate_click(self, sender, args):
        self.commit()
        sel = self.selected()
        if not sel:
            return
        index = self.insert_index()
        new = []
        for i, src in enumerate(sel):
            values = dict((f, _text(src[f])) for f in sl.FIELDS)
            values['Status'] = u''
            new.append(self.add(values, index + i))
        self.select(new)

    def delete_click(self, sender, args):
        self.commit()
        for r in self.selected():
            r.Delete()
        if not self.live_rows():
            self.add(sl.empty_row())

    def clear_click(self, sender, args):
        if forms.alert(u'Remove every row from the list?', yes=True, no=True):
            for r in self.live_rows():
                r.Delete()
            self.add(sl.empty_row())
            self.summary_tb.Text = u''

    def generate_click(self, sender, args):
        self.commit()
        ref = self.reference()
        kind = forms.CommandSwitchWindow.show(list(sl.PLAN_KINDS), message=u'Kind of plan view to add')
        if not kind:
            return
        levels = forms.SelectFromList.show([l.Name for l in self.cat.levels], title=u'Levels',
                                           multiselect=True, button_name=u'Next', width=420)
        if not levels:
            return
        scope_names = [b.Name for b in self.cat.scopes]
        scopes = forms.SelectFromList.show([NO_SCOPE] + scope_names, title=u'Scope boxes',
                                           multiselect=True, button_name=u'Next', width=420)
        if not scopes:
            return
        scopes = [None if s == NO_SCOPE else s for s in scopes]
        try:
            saved = config.get_option('sheet_number_pattern', sb.DEFAULT_SHEET_NUMBER)
        except Exception:
            saved = sb.DEFAULT_SHEET_NUMBER
        pattern = forms.ask_for_string(
            default=saved, title=u'Sheet numbers',
            prompt=u'Sheet number pattern; leave it empty to add views without sheets.\n' + sb.TOKEN_HELP)
        if pattern is None:
            return
        pattern = pattern.strip()
        patterns = {'view_name': sb.DEFAULT_VIEW_NAME,
                    'sheet_number': pattern or None,
                    'sheet_name': sb.DEFAULT_SHEET_NAME if pattern else None}
        try:
            items = sb.plan_items(levels, scopes, [l.Name for l in self.cat.levels], scope_names,
                                  patterns, set(), set())
        except sb.PatternError as ex:
            forms.alert(u'%s\n\n%s' % (ex, sb.TOKEN_HELP))
            return
        try:
            if pattern:
                config.sheet_number_pattern = pattern
                script.save_config()
        except Exception:
            pass
        title_block = ref.get('TitleBlock') or (sorted(self.cat.title_blocks)[0] if self.cat.title_blocks else u'')
        template = ref.get('Template') if kind in self.cat.templates.get(ref.get('Template'), {}) else u''
        self.drop_blank_rows()
        new = []
        for it in items:
            new.append(self.add(sl.empty_row(
                SheetNumber=it['sheet_number'] or u'', SheetName=it['sheet_name'] or u'',
                TitleBlock=title_block if pattern else u'', Kind=kind, Level=it['level'],
                ScopeBox=it['scope'] or u'', Template=template, ViewName=it['view_name'])))
        self.check()
        self.select(new)

    def check_click(self, sender, args):
        self.check()

    def create_click(self, sender, args):
        rows, statuses = self.check()
        ready = sum(1 for s in statuses if s and not sl.is_error(s))
        bad = sum(1 for s in statuses if sl.is_error(s))
        if not ready:
            forms.alert(u'No row is ready to create. Fix the rows marked with ⚠ (see the Status column).')
            return
        if bad and not forms.alert(u'%d rows have problems and will be skipped (they stay in the list).\n\n'
                                   u'Create the other %d?' % (bad, ready), yes=True, no=True):
            return
        self.result = (rows, statuses)
        self.accepted = True
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()

    def window_closing(self, sender, args):
        if not self.accepted:
            save_list(self.rows())


# ---- main ------------------------------------------------------------------------
catalog = Catalog(doc)
win = SheetListWindow(catalog, load_list())
win.show_dialog()
if not win.accepted:
    script.exit()
rows, statuses = win.result
groups = sl.group_rows(rows, statuses)

done, failed = [], []
with revit.Transaction(u'Create sheets'):
    for num, name, tb, group in groups:
        st = DB.SubTransaction(doc)
        st.Start()
        try:
            plans, side, warnings = [], [], []
            for r in group:
                kind = r['Kind']
                if kind in sl.PLAN_KINDS:
                    view_type_id = sb.default_view_type_id(doc, VIEW_FAMILY[kind])
                    if view_type_id is None:
                        raise Exception(u'the model has no %s view type' % kind)
                    template = catalog.templates.get(r['Template'], {}).get(kind) if r['Template'] else None
                    view, warning = sb.create_view(doc, view_type_id, catalog.level_by_name[r['Level']],
                                                   r['ViewName'], catalog.scope_by_name.get(r['ScopeBox']),
                                                   template)
                    plans.append(view)
                    if warning:
                        warnings.append(u'%s: %s' % (r['ViewName'], warning))
                elif kind == u'Schedule':
                    side.append(catalog.schedules[r['ExistingView']])
                else:
                    side.append(catalog.legends[r['ExistingView']])
            sheet, is_new = None, False
            if num:
                sheet = catalog.sheets.get(num)
                if sheet is None:
                    symbol = catalog.title_blocks[tb]
                    if not symbol.IsActive:
                        symbol.Activate()
                    sheet, is_new = sb.create_sheet(doc, symbol.Id, num, name), True
                sb.place_on_sheet(doc, sheet, plans, side)
            st.Commit()
            done.append((num, name, sheet, is_new, plans, len(side), warnings, group))
        except Exception as ex:
            st.RollBack()
            failed.append((num or u'-', u', '.join(r['ViewName'] or r['ExistingView'] for r in group), u'%s' % ex))

# rows that were not created stay in the list for the next run
created = set(id(r) for d in done for r in d[7])
save_list([r for g in groups for r in g[3] if id(r) not in created] +
          [r for r, s in zip([sl.clean(x) for x in rows], statuses) if sl.is_error(s)])

output.print_md(u'## Create sheets')
output.print_md(u'Sheets: **%d** new, %d existing updated · views: **%d** new · failed: **%d** · skipped: **%d**' % (
    sum(1 for d in done if d[3]), sum(1 for d in done if d[2] is not None and not d[3]),
    sum(len(d[4]) for d in done), len(failed), sum(1 for s in statuses if sl.is_error(s))))
if done:
    table = []
    for num, name, sheet, is_new, plans, n_side, warnings, group in done:
        table.append((output.linkify(sheet.Id, num) if sheet is not None else u'-',
                      (name or sheet.Name) if sheet is not None else u'(view only)',
                      u', '.join(output.linkify(v.Id, v.Name) for v in plans) or u'-',
                      n_side, u'; '.join(warnings)))
    output.print_table(table, columns=['Sheet', 'Sheet name', 'New views', 'Schedules/legends', 'Warnings'])
if failed:
    output.print_md(u'### Failed (rolled back, still in the list)')
    output.print_table(failed, columns=['Sheet', 'Views', 'Error'])
