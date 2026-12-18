# -*- coding: utf-8 -*-
"""Copy the project setup of a client model into the active project."""
__title__ = 'Copy Project\nSetup'
__doc__ = ('Copies from the client model (link or .rvt file) what both '
           'models must share: shared coordinates, survey point, project '
           'base point, project units, levels, grids, scope boxes, named '
           'reference planes, matchlines and Project Information. Template '
           'elements the client model does not have are deleted, and plan '
           'views are created for new levels.')

import clr
clr.AddReference('System.Data')
from System.Data import DataTable

from pyrevit import revit, DB, forms, script

import project_setup as ps

doc = revit.doc
app = doc.Application
output = script.get_output()
config = script.get_config()

SECTIONS = ['coords', 'units', 'levels', 'views', 'grids', 'scopes',
            'refplanes', 'matchlines', 'info']
LABEL = {'create': 'Create', 'update': 'Update', 'rename': 'Rename',
         'delete': 'Delete', 'copy': 'Copy', 'replace': 'Replace',
         'set': 'Set'}
# Rows checked by default, per (section, action). Anything not listed: True.
DEFAULT_INCLUDE = {}
WARN = u'⚠ '
NO_TEMPLATE = u'<None>'


def L(feet):
    return ps.format_length(doc, feet)


def degrees(radians):
    return radians * 180.0 / 3.141592653589793


# ---------------------- transactions ----------------------------------------

class _SwallowWarnings(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, accessor):
        for f in list(accessor.GetFailureMessages()):
            if f.GetSeverity() == DB.FailureSeverity.Warning:
                accessor.DeleteWarning(f)
        return DB.FailureProcessingResult.Continue


def run_step(title, fn):
    """Runs fn() in its own transaction. Returns (result, error)."""
    t = DB.Transaction(doc, title)
    opts = t.GetFailureHandlingOptions()
    opts.SetFailuresPreprocessor(_SwallowWarnings())
    t.SetFailureHandlingOptions(opts)
    t.Start()
    try:
        result = fn()
        if t.Commit() != DB.TransactionStatus.Committed:
            return None, u'Revit rejected the changes'
        return result, None
    except Exception as e:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        return None, u'{}'.format(e)


# ---------------------- source model and analysis ---------------------------

class Source(object):
    def __init__(self, label, sdoc, transform, link=None, path=None,
                 opened_here=False):
        self.label = label
        self.doc = sdoc
        self.xf = transform
        self.link = link
        self.path = path
        self.opened_here = opened_here

    def close(self):
        ps.close_source(self.doc, self.opened_here)


class Analysis(object):
    """What the client model has, what the project has, and the plans."""

    def __init__(self, src):
        s, xf = src.doc, src.xf
        self.src = src

        # coordinates
        spos = s.ActiveProjectLocation.GetProjectPosition(DB.XYZ.Zero)
        tpos = doc.ActiveProjectLocation.GetProjectPosition(DB.XYZ.Zero)
        self.shared_text = (
            u'Client: E/W {}, N/S {}, elev. {}, true north {:.4f}°\n'
            u'Project now: E/W {}, N/S {}, elev. {}, true north {:.4f}°'
            .format(L(spos.EastWest), L(spos.NorthSouth), L(spos.Elevation),
                    degrees(spos.Angle), L(tpos.EastWest), L(tpos.NorthSouth),
                    L(tpos.Elevation), degrees(tpos.Angle)))
        gap = ps.point_gap(ps.project_base_point(s), ps.project_base_point(doc), xf)
        self.pbp_text = (u'Already at the client position.' if gap <= ps.POINT_TOL
                         else u'Moves {} to the client position.'.format(L(gap)))

        # levels
        self.src_levels = ps.levels(s)
        self.tgt_levels = ps.levels(doc)
        plan = ps.plan_levels(
            [(l.Name, ps.host_z(xf, l.ProjectElevation)) for l in self.src_levels],
            [(l.Name, l.ProjectElevation) for l in self.tgt_levels])
        self.level_rows = [r for r in plan if r['action'] != 'same']
        self.levels_same = len(plan) - len(self.level_rows)
        self.src_level = dict((l.Name, l) for l in self.src_levels)
        self.tgt_level = dict((l.Name, l) for l in self.tgt_levels)
        by_level = ps.views_by_level(doc)
        self.level_views = dict((l.Name, len(by_level.get(ps._id_int(l.Id), [])))
                                for l in self.tgt_levels)

        # grids: same name on the same line is kept
        self.src_grids = ps.grids(s)
        self.tgt_grids = ps.grids(doc)
        plan = ps.plan_named(
            [(g.Name, ps.grid_signature(g.Curve, xf)) for g in self.src_grids],
            [(g.Name, ps.grid_signature(g.Curve)) for g in self.tgt_grids],
            ps.same_grid_geometry)
        self.grid_rows = [r for r in plan if r['action'] != 'keep']
        self.grids_same = len(plan) - len(self.grid_rows)

        # scope boxes: same name and same box is kept
        self.src_scopes = ps.scope_boxes(s)
        self.tgt_scopes = ps.scope_boxes(doc)
        plan = ps.plan_named(
            [(b.Name, ps.box_signature(b, xf)) for b in self.src_scopes],
            [(b.Name, ps.box_signature(b)) for b in self.tgt_scopes],
            ps.same_box_geometry)
        self.scope_users = ps.views_using_scope_box(doc)

        # named reference planes: same name and same plane is kept
        self.src_refplanes = ps.reference_planes(s)
        self.tgt_refplanes = ps.reference_planes(doc)
        plan = ps.plan_named(
            [(rp.Name, ps.plane_signature(rp, xf)) for rp in self.src_refplanes],
            [(rp.Name, ps.plane_signature(rp)) for rp in self.tgt_refplanes],
            ps.same_plane_geometry)
        self.refplane_rows = [r for r in plan if r['action'] != 'keep']
        self.refplanes_same = len(plan) - len(self.refplane_rows)

        # matchlines have no name: matched by geometry
        self.src_matchlines = ps.matchlines(s)
        self.tgt_matchlines = ps.matchlines(doc)
        plan = ps.plan_unnamed(
            [ps.box_signature(m, xf) for m in self.src_matchlines],
            [ps.box_signature(m) for m in self.tgt_matchlines],
            ps.same_points_geometry)
        for r in plan:
            r['name'] = (u'Client matchline {}'.format(r['source'] + 1)
                         if r['source'] is not None else
                         u'Project matchline {}'.format(r['target'] + 1))
        self.matchline_rows = [r for r in plan if r['action'] != 'keep']
        self.matchlines_same = len(plan) - len(self.matchline_rows)

        # project units
        self.unit_diffs = ps.unit_differences(s, doc)
        self.scope_rows = [r for r in plan if r['action'] != 'keep']
        self.scopes_same = len(plan) - len(self.scope_rows)

        # project information
        tgt = ps.project_info_params(doc)
        self.info_params = dict((n, (st, p)) for n, st, _v, _d, _ro, p in tgt)
        self.info_rows = ps.plan_project_info(
            [(n, st, v, d) for n, st, v, d, _ro, _p in ps.project_info_params(s)],
            dict((n, (st, v, d, ro)) for n, st, v, d, ro, _p in tgt))


def level_detail(a, r):
    act = r['action']
    if act == 'create':
        return u'new at {}'.format(L(r['elevation']))
    if act == 'rename':
        return u'"{}" at the same elevation is renamed (keeps its views)'.format(
            r['target'])
    if act == 'delete':
        n = a.level_views.get(r['target'], 0)
        return u'not in the client model{}'.format(
            u'; also deletes {} view{}'.format(n, u's' if n != 1 else u'') if n else u'')
    parts = []
    if r['target'] != r['name']:
        parts.append(u'name "{}" → "{}"'.format(r['target'], r['name']))
    if abs(r['old_elevation'] - r['elevation']) > ps.LEVEL_TOL:
        parts.append(u'elevation {} → {}'.format(L(r['old_elevation']),
                                                      L(r['elevation'])))
    return u', '.join(parts)


NAMED_DETAIL = {
    'copy': u'new',
    'replace': u'same name in another location: deleted and copied again',
    'delete': u'not in the client model',
}


# ---------------------- window ----------------------------------------------

class SetupWindow(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, 'CopyProjectSetup.xaml')
        self.result = None
        self.analysis = None
        self.tables = {}
        self.rows = {}
        self._loading = False
        self.sources = [
            Source(u'Link:  ' + inst.Name, ldoc, inst.GetTotalTransform(), link=inst)
            for inst, ldoc in ps.loaded_links(doc)]

        self.templates = ps.plan_templates(doc)
        names = [NO_TEMPLATE] + [t.Name for t in self.templates]
        self.template_cb.ItemsSource = names
        saved_template = config.get_option('copy_setup_template', NO_TEMPLATE)
        self.template_cb.SelectedIndex = (names.index(saved_template)
                                          if saved_template in names else 0)

        # sections are on unless turned off last time (new sections start on)
        off = config.get_option('copy_setup_sections_off', [])
        for key in SECTIONS:
            getattr(self, key + '_on').IsChecked = key not in off
        self.shared_cb.IsChecked = True
        self.pbp_cb.IsChecked = True
        self.rename_views_cb.IsChecked = True
        self.coords_exp.IsExpanded = True
        self._apply_enabled()
        self._set_sources(0 if self.sources else None)

    # --- source ---------------------------------------------------------------
    def _set_sources(self, index):
        self._loading = True
        self.source_cb.ItemsSource = [s.label for s in self.sources]
        self.source_cb.SelectedIndex = -1 if index is None else index
        self._loading = False
        if index is not None:
            self._load(self.sources[index])

    def source_changed(self, sender, args):
        if self._loading or self.source_cb.SelectedIndex < 0:
            return
        self._load(self.sources[self.source_cb.SelectedIndex])

    def browse_click(self, sender, args):
        path = forms.pick_file(file_ext='rvt', title=u'Client model')
        if not path:
            return
        for i, s in enumerate(self.sources):
            if s.path and s.path.lower() == path.lower():
                self._set_sources(i)
                return
        try:
            sdoc, opened = ps.open_source(app, path)
        except Exception as e:
            forms.alert(u'Could not open the file:\n{}'.format(e))
            return
        if sdoc.Equals(doc):
            forms.alert(u'That file is the active project.')
            return
        self.sources.append(Source(u'File:  ' + path, sdoc, DB.Transform.Identity,
                                   path=path, opened_here=opened))
        self._set_sources(len(self.sources) - 1)

    def _load(self, src):
        try:
            a = Analysis(src)
        except Exception as e:
            forms.alert(u'Could not read the client model:\n{}'.format(e))
            return
        self.analysis = a
        if src.link is None:
            info = (u'Opened in the background (read only, closed when done). '
                    u'Both models are assumed to share the internal origin '
                    u'(origin to origin).')
        elif ps.is_identity(src.xf):
            info = u'Link placed origin to origin: internal origins match.'
        else:
            info = (WARN + u'The link is not placed origin to origin: the '
                    u'internal origins differ. Everything is copied where the '
                    u'link is.')
        self.source_info.Text = info
        self.shared_info.Text = (a.shared_text + (u'\nUses Acquire Coordinates from the link.'
                                                  if src.link is not None else u''))
        self.pbp_info.Text = a.pbp_text

        self._fill('levels', a.level_rows,
                   lambda r: (r['name'], level_detail(a, r)))
        self._fill('grids', a.grid_rows,
                   lambda r: (r['name'], NAMED_DETAIL[r['action']]))
        self._fill('scopes', a.scope_rows,
                   lambda r: (r['name'], NAMED_DETAIL[r['action']]))
        self._fill('refplanes', a.refplane_rows,
                   lambda r: (r['name'], NAMED_DETAIL[r['action']]))
        self._fill('matchlines', a.matchline_rows,
                   lambda r: (r['name'], NAMED_DETAIL[r['action']]))
        info_rows = [dict(action='set', row=r) for r in a.info_rows]
        self._fill('info', info_rows,
                   lambda r: (r['row'][0], u'{}  →  {}'.format(
                       r['row'][3] or u'(empty)', r['row'][2])))
        self.levels_info.Text = u'{} level(s) already match.'.format(a.levels_same)
        self.grids_info.Text = (u'{} grid(s) already match (same name and line). '
                                u'Deleting or replacing a grid also removes its '
                                u'dimensions and tags.'.format(a.grids_same))
        self.scopes_info.Text = (u'{} scope box(es) already match (same name and '
                                 u'box). Views using a replaced scope box get the '
                                 u'new one; views using a deleted one lose it.'
                                 .format(a.scopes_same))
        self.refplanes_info.Text = (
            u'{} named reference plane(s) already match (same name and plane). '
            u'Unnamed reference planes are not touched. Deleting a reference '
            u'plane also deletes what is hosted on it.'.format(a.refplanes_same))
        self.matchlines_info.Text = u'{} matchline(s) already match.'.format(
            a.matchlines_same)
        self.units_info.Text = (
            u'\n'.join(u'{:<7} {}  \u2192  {}'.format(label, mine, theirs)
                       for label, mine, theirs in a.unit_diffs)
            if a.unit_diffs else u'Same units as the client model.')
        self.info_info.Text = (u'Only writable parameters that have a value in '
                               u'the client model and differ here.')
        self.sections_panel.IsEnabled = True
        self.run_btn.IsEnabled = True
        self._update_summary()

    # --- tables ---------------------------------------------------------------
    def _fill(self, key, rows, describe):
        table = DataTable()
        table.Columns.Add('Include', clr.GetClrType(bool))
        table.Columns.Add('Action', clr.GetClrType(str))
        table.Columns.Add('Name', clr.GetClrType(str))
        table.Columns.Add('Detail', clr.GetClrType(str))
        table.Columns.Add('Index', clr.GetClrType(int))
        for i, r in enumerate(rows):
            name, detail = describe(r)
            include = DEFAULT_INCLUDE.get((key, r['action']), True)
            table.Rows.Add(include, LABEL[r['action']], name, detail, i)
        table.ColumnChanged += self._cell_changed
        self.tables[key] = table
        self.rows[key] = rows
        getattr(self, key + '_grid').ItemsSource = table.DefaultView

    def _cell_changed(self, sender, args):
        self._update_summary()

    def _set_all(self, key, value):
        table = self.tables.get(key)
        if table is None:
            return
        for row in table.Rows:
            row['Include'] = value
        self._update_summary()

    def all_click(self, sender, args):
        self._set_all(sender.Tag, True)

    def none_click(self, sender, args):
        self._set_all(sender.Tag, False)

    def picked(self, key):
        if not self._on(key) or key not in self.tables:
            return []
        return [self.rows[key][int(row['Index'])]
                for row in self.tables[key].Rows if row['Include'] == True]

    # --- sections -------------------------------------------------------------
    def _on(self, key):
        return getattr(self, key + '_on').IsChecked == True

    def _apply_enabled(self):
        for key in SECTIONS:
            getattr(self, key + '_body').IsEnabled = self._on(key)

    def section_toggled(self, sender, args):
        self._apply_enabled()
        self._update_summary()

    def row_toggled(self, sender, args):
        self._update_summary()

    def _count(self, rows):
        out = {}
        for r in rows:
            out[r['action']] = out.get(r['action'], 0) + 1
        return out

    def _update_summary(self):
        if self.analysis is None:
            return
        parts = []
        if self._on('coords'):
            if self.shared_cb.IsChecked == True:
                parts.append(u'coordinates')
            if self.pbp_cb.IsChecked == True:
                parts.append(u'base point')
        if self._on('units') and self.analysis.unit_diffs:
            parts.append(u'units')
        for key, noun in (('levels', u'levels'), ('grids', u'grids'),
                          ('scopes', u'scope boxes'),
                          ('refplanes', u'reference planes'),
                          ('matchlines', u'matchlines'), ('info', u'parameters')):
            counts = self._count(self.picked(key))
            if counts:
                parts.append(u'{}: {}'.format(noun, u', '.join(
                    u'{} {}'.format(n, LABEL[k].lower())
                    for k, n in sorted(counts.items()))))
        if self._on('views'):
            n = sum(1 for r in self.picked('levels') if r['action'] == 'create')
            if n:
                parts.append(u'{} new plan view(s)'.format(n))
        self.summary_tb.Text = (u'Will do — ' + u'; '.join(parts)) if parts \
            else u'Nothing selected.'

    # --- run ------------------------------------------------------------------
    def run_click(self, sender, args):
        a = self.analysis
        if a is None:
            return
        template = None
        if self.template_cb.SelectedIndex > 0:
            template = self.templates[self.template_cb.SelectedIndex - 1]
        r = {
            'shared': self._on('coords') and self.shared_cb.IsChecked == True,
            'pbp': self._on('coords') and self.pbp_cb.IsChecked == True,
            'levels': self.picked('levels'),
            'rename_views': self._on('levels') and self.rename_views_cb.IsChecked == True,
            'views': self._on('views'),
            'template': template,
            'grids': self.picked('grids'),
            'scopes': self.picked('scopes'),
            'refplanes': self.picked('refplanes'),
            'matchlines': self.picked('matchlines'),
            'units': self._on('units') and bool(a.unit_diffs),
            'info': [x['row'] for x in self.picked('info')],
        }
        if not (r['shared'] or r['pbp'] or r['units'] or r['levels']
                or r['grids'] or r['scopes'] or r['refplanes']
                or r['matchlines'] or r['info']):
            forms.alert(u'Nothing selected.')
            return

        # deletions are confirmed
        lines = []
        dl = [x for x in r['levels'] if x['action'] == 'delete']
        if dl:
            views = sum(a.level_views.get(x['target'], 0) for x in dl)
            lines.append(u'{} level(s) and their {} view(s)'.format(len(dl), views))
        dg = [x for x in r['grids'] if x['action'] in ('delete', 'replace')]
        if dg:
            lines.append(u'{} grid(s), with their dimensions and tags'.format(len(dg)))
        ds = [x for x in r['scopes'] if x['action'] in ('delete', 'replace')]
        if ds:
            lines.append(u'{} scope box(es)'.format(len(ds)))
        dr = [x for x in r['refplanes'] if x['action'] in ('delete', 'replace')]
        if dr:
            lines.append(u'{} reference plane(s), with what is hosted on them'
                         .format(len(dr)))
        dm = [x for x in r['matchlines'] if x['action'] == 'delete']
        if dm:
            lines.append(u'{} matchline(s)'.format(len(dm)))
        if lines and not forms.alert(
                u'This deletes from the project:\n\n- ' + u'\n- '.join(lines) +
                u'\n\nIt can be undone with Ctrl+Z. Continue?', yes=True, no=True):
            return

        config.copy_setup_sections_off = [k for k in SECTIONS if not self._on(k)]
        config.copy_setup_template = self.template_cb.SelectedItem or NO_TEMPLATE
        script.save_config()
        self.result = r
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()

    def window_closing(self, sender, args):
        pass


# ---------------------- run -------------------------------------------------

def execute(a, r):
    src = a.src
    s, xf = src.doc, src.xf
    report = []        # (item, status, detail)
    new_elements = []  # copied levels / grids / scope boxes (pin + workset)

    def add(item, status, detail=u''):
        report.append((item, status, detail))

    # --- coordinates ---------------------------------------------------------
    if r['shared']:
        if src.link is not None:
            _, err = run_step(u'Acquire coordinates',
                              lambda: ps.acquire_coordinates(doc, src.link))
        else:
            _, err = run_step(u'Shared coordinates',
                              lambda: ps.copy_project_position(s, doc))
        if err:
            add(u'Shared coordinates', WARN + u'Error', err)
        else:
            _, site_err = run_step(u'Site location',
                                   lambda: ps.copy_site_location(s, doc))
            pos = doc.ActiveProjectLocation.GetProjectPosition(DB.XYZ.Zero)
            add(u'Shared coordinates', u'OK',
                u'E/W {}, N/S {}, elev. {}, true north {:.4f}°{}'.format(
                    L(pos.EastWest), L(pos.NorthSouth), L(pos.Elevation),
                    degrees(pos.Angle),
                    u' (site location: {})'.format(site_err) if site_err else u''))
            gap = ps.point_gap(ps.survey_point(s), ps.survey_point(doc), xf)
            add(u'Survey Point', u'OK' if gap <= ps.POINT_TOL else WARN + u'Check',
                u'matches the client' if gap <= ps.POINT_TOL else
                u'{} away from the client survey point'.format(L(gap)))

    if r['pbp']:
        moved, err = run_step(u'Project base point',
                              lambda: ps.move_project_base_point(s, doc, xf))
        if err:
            add(u'Project Base Point', WARN + u'Error', err)
        else:
            add(u'Project Base Point', u'OK',
                u'moved {}'.format(L(moved)) if moved > ps.POINT_TOL
                else u'already matched')

    if r['units']:
        _, err = run_step(u'Project units', lambda: ps.copy_units(s, doc))
        add(u'Project Units', WARN + u'Error' if err else u'OK',
            err or u'; '.join(u'{}: {} \u2192 {}'.format(*d) for d in a.unit_diffs))

    # --- grids, scope boxes, reference planes, matchlines --------------------
    #     delete first, then copy
    def sync_named(item, rows, src_list, tgt_list, users=None):
        gone = [tgt_list[x['target']] for x in rows
                if x['action'] in ('delete', 'replace')]
        # views cropped by a scope box that is replaced keep using it
        moved_views = {}
        if users:
            for x in rows:
                if x['action'] == 'replace':
                    old = tgt_list[x['target']]
                    moved_views[x['source']] = users.get(ps._id_int(old.Id), [])
        if gone:
            names = u'{}: {}'.format(len(gone), u', '.join(e.Name for e in gone))
            n, err = run_step(u'Delete ' + item,
                              lambda: ps.delete_elements(doc, gone))
            add(item + u' deleted', WARN + u'Error' if err else u'OK', err or names)
            if err:
                rows = [x for x in rows if x['action'] == 'copy']
        copied = []
        for x in rows:
            if x['action'] not in ('copy', 'replace'):
                continue
            el = src_list[x['source']]
            new, err = run_step(u'Copy ' + item,
                                lambda el=el: ps.copy_element(s, el, doc, xf))
            if err:
                add(u'{} {}'.format(item, el.Name), WARN + u'Error', err)
            else:
                copied.append(new.Name)
                new_elements.append(new)
                views = moved_views.get(x['source'])
                if views:
                    n, err = run_step(u'Reassign scope box', lambda new=new, views=views:
                                      ps.assign_scope_box(views, new))
                    add(u'{} {}'.format(item, new.Name), WARN + u'Error' if err else u'OK',
                        err or u'{} view(s) now use the replaced scope box'.format(n))
        if copied:
            add(item + u' copied', u'OK',
                u'{}: {}'.format(len(copied), u', '.join(copied)))

    if r['grids']:
        sync_named(u'Grids', r['grids'], a.src_grids, a.tgt_grids)
    if r['scopes']:
        sync_named(u'Scope boxes', r['scopes'], a.src_scopes, a.tgt_scopes,
                   a.scope_users)
    if r['refplanes']:
        sync_named(u'Reference planes', r['refplanes'], a.src_refplanes,
                   a.tgt_refplanes)
    if r['matchlines']:
        sync_named(u'Matchlines', r['matchlines'], a.src_matchlines,
                   a.tgt_matchlines)

    # --- levels: update / rename, create, then delete ------------------------
    used_views = ps.view_names(doc)
    created = []
    for x in r['levels']:
        if x['action'] not in ('update', 'rename'):
            continue

        def do(x=x):
            lvl = a.tgt_level[x['target']]
            ps.set_level_elevation(doc, lvl, x['elevation'])
            renamed = 0
            if lvl.Name != x['name']:
                lvl.Name = x['name']
                if r['rename_views']:
                    renamed = ps.rename_level_views(doc, lvl, x['target'], used_views)
            return renamed
        renamed, err = run_step(u'Update level', do)
        detail = level_detail(a, x)
        if renamed:
            detail += u'; {} view(s) renamed'.format(renamed)
        add(u'Level ' + x['name'], WARN + u'Error' if err else LABEL[x['action']],
            err or detail)

    for x in r['levels']:
        if x['action'] != 'create':
            continue

        def do(x=x):
            lvl = ps.copy_element(s, a.src_level[x['name']], doc, xf)
            ps.set_level_elevation(doc, lvl, x['elevation'])
            if lvl.Name != x['name']:
                lvl.Name = x['name']
            return lvl
        lvl, err = run_step(u'Copy level', do)
        if err:
            add(u'Level ' + x['name'], WARN + u'Error', err)
        else:
            created.append(lvl)
            new_elements.append(lvl)
            add(u'Level ' + x['name'], u'Created', L(x['elevation']))

    gone = [a.tgt_level[x['target']] for x in r['levels'] if x['action'] == 'delete']
    if gone:
        n, err = run_step(u'Delete levels', lambda: ps.delete_elements(doc, gone))
        add(u'Levels deleted', WARN + u'Error' if err else u'OK',
            err or u'{} ({} elements removed with them, views included)'.format(
                u', '.join(x['target'] for x in r['levels'] if x['action'] == 'delete'),
                max(n - len(gone), 0)))

    # --- plan views for new levels -------------------------------------------
    if r['views'] and created:
        vft = ps.default_structural_plan_type(doc)
        if vft is None:
            add(u'Plan views', WARN + u'Error', u'the project has no Structural Plan view type')
        else:
            for lvl in created:
                res, err = run_step(u'Plan view', lambda lvl=lvl: ps.create_plan_view(
                    doc, vft, lvl, used_views, r['template']))
                if err:
                    add(u'View ' + lvl.Name, WARN + u'Error', err)
                else:
                    view, warning = res
                    add(u'View ' + view.Name, (WARN + u'Created') if warning else u'Created',
                        output.linkify(view.Id) + (u'  ' + warning if warning else u''))

    # --- pin + workset for what was copied -----------------------------------
    workset = ps.levels_and_grids_workset(doc)

    def finish():
        for el in new_elements:
            ps.set_workset(el, workset)
            if isinstance(el, (DB.Level, DB.Grid)):
                el.Pinned = True
    if new_elements:
        _, err = run_step(u'Pin and workset', finish)
        if err:
            add(u'Pin / workset', WARN + u'Error', err)

    # --- project information -------------------------------------------------
    if r['info']:
        def do_info():
            failed = []
            for name, value, _disp, _old in r['info']:
                storage, p = a.info_params[name]
                try:
                    ps.set_param(p, storage, value)
                except Exception:
                    failed.append(name)
            return failed
        failed, err = run_step(u'Project information', do_info)
        add(u'Project Information', WARN + u'Error' if err else u'OK',
            err or u'{} parameter(s) set{}'.format(
                len(r['info']) - len(failed or []),
                u'; could not set: ' + u', '.join(failed) if failed else u''))
    return report, workset, bool(new_elements)


win = SetupWindow()
win.show_dialog()
chosen = win.analysis.src if (win.result and win.analysis) else None
for s in win.sources:
    if s is not chosen:
        s.close()
if chosen is None:
    script.exit()

tg = DB.TransactionGroup(doc, u'Copy Project Setup')
tg.Start()
try:
    report, workset, copied_any = execute(win.analysis, win.result)
    tg.Assimilate()
finally:
    if tg.HasStarted() and not tg.HasEnded():
        tg.RollBack()
    chosen.close()

output.print_md(u'## Copy Project Setup')
output.print_md(u'Client model: **{}**'.format(chosen.label))
if chosen.link is not None and not ps.is_identity(chosen.xf):
    output.print_md(u'> ' + WARN + u'The link is not placed *origin to origin*: '
                    u'the internal origins of both models differ. Everything was '
                    u'copied where the link is.')
if copied_any:
    output.print_md(u'Copied grids and levels are pinned{}.'.format(
        u'; copied elements are on workset **{}**'.format(workset.Name)
        if workset is not None else u''))
output.print_table([[i, st, d] for i, st, d in report],
                   columns=[u'Item', u'Status', u'Detail'])
