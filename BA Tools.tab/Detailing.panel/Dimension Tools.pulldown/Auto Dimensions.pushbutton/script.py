# -*- coding: utf-8 -*-
"""Dimensions, tags and annotations for the active plan view, in one run.

v9
Dimension: grids (overall and chain in from the heads, made first), structural
  columns, walls, beams and structural slabs, against the grids of the view.
  Thickened slabs are dimensioned from their core and their free ends, and
  are never tagged. Distances follow the view scale; values that do not fit slide outside.
Tag: columns, walls, beams, slabs and foundations. Horizontal, with a leader
  from a free corner (slabs: centered inside, aside with a leader when the tag
  does not fit). The tag type of each category is set in Tag types... and
  remembered for you. When some elements are already tagged you choose once:
  skip, move or replace.
Annotate: Auto Step Tags on slab level changes, high and low point spot
  elevations on sloped slabs, and break lines where the crop cuts slabs,
  walls, beams or foundations.
Every visible element of the ticked types is processed. The report lists
what was created, what was skipped and why, and every overlap between what
was created and the rest of the view, with a magnifier to select and zoom.

Use Refresh Dimensions after changing the view scale."""
__title__ = u"Auto\nDimension"
__author__ = "Luis Guerrero"

import os
import json

import clr
from System import Int64
clr.AddReference('PresentationCore')
clr.AddReference('PresentationFramework')
clr.AddReference('WindowsBase')

from System.Windows import Thickness, GridLength, VerticalAlignment, FontWeights
from System.Windows.Controls import CheckBox, ComboBox, TextBlock, TextBox, RowDefinition, Grid as WGrid
import Autodesk.Revit.DB as DB

from pyrevit import forms, revit, script

import ba_autodim as AD
import ba_autodim_common as C
import ba_autotag as AT
import ba_autoslab as AS
import ba_autothick as TH
import ba_autogrid as AG
import ba_overlaps as OV
import ba_annotate as AN
import math

doc = revit.doc
uidoc = revit.uidoc
view = doc.ActiveView
output = script.get_output()
cfg = script.get_config()
HERE = os.path.dirname(__file__)


# ====================================================================== options

TAG_TYPES = [
    (u'Structural Columns', [DB.BuiltInCategory.OST_StructuralColumns], 'Column'),
    (u'Walls', [DB.BuiltInCategory.OST_Walls], 'Wall'),
    (u'Beams (Structural Framing)', [DB.BuiltInCategory.OST_StructuralFraming], 'Framing'),
    (u'Slabs (structural floors)', [DB.BuiltInCategory.OST_Floors], 'Slab'),
    (u'Foundations', [DB.BuiltInCategory.OST_StructuralFoundation], 'Foundation'),
]
ANNOTATE = [
    (u'Step tags (slab level changes)', 'steps'),
    (u'Spot elevations (sloped slabs)', 'spots'),
    (u'Break lines (crop edges)', 'breaks'),
]


def _remembered(key, labels, default):
    try:
        return [l for l in cfg.get_option(key, default) if l in labels]
    except Exception:
        return list(default)


# ====================================================================== tag type memory (per user)

def saved_tag_types():
    try:
        return json.loads(cfg.get_option('tag_types', '{}') or '{}')
    except Exception:
        return {}


def save_tag_types(data):
    try:
        cfg.tag_types = json.dumps(data)
        script.save_config()
    except Exception:
        pass


def category_id(bic):
    return C.eid(DB.ElementId(bic))


# ====================================================================== windows

class SettingsWindow(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, os.path.join(HERE, 'Settings.xaml'))
        self.boxes = {}
        values = C.load_settings()
        for i, (key, label, default, unit) in enumerate(C.SETTINGS_SPEC):
            rd = RowDefinition()
            rd.Height = GridLength.Auto
            self.rows_grid.RowDefinitions.Add(rd)
            lab = TextBlock()
            lab.Text = label
            lab.Margin = Thickness(0, 3, 8, 3)
            lab.VerticalAlignment = VerticalAlignment.Center
            box = TextBox()
            box.Text = self._fmt(values[key])
            box.Margin = Thickness(0, 3, 0, 3)
            un = TextBlock()
            un.Text = unit
            un.Foreground = lab.Foreground
            un.Opacity = 0.6
            un.Margin = Thickness(8, 3, 0, 3)
            un.VerticalAlignment = VerticalAlignment.Center
            for col, ctl in enumerate((lab, box, un)):
                WGrid.SetRow(ctl, i)
                WGrid.SetColumn(ctl, col)
                self.rows_grid.Children.Add(ctl)
            self.boxes[key] = box

    @staticmethod
    def _fmt(v):
        return (u'%.4f' % v).rstrip('0').rstrip('.')

    def defaults_click(self, sender, args):
        for key, box in self.boxes.items():
            box.Text = self._fmt(C.DEFAULTS[key])

    def save_click(self, sender, args):
        values = {}
        for key, box in self.boxes.items():
            try:
                v = float(box.Text.replace(',', '.'))
                if v < 0:
                    raise ValueError()
                values[key] = v
            except Exception:
                self.error_tb.Text = u'Not a valid positive number: %s' % box.Text
                return
        try:
            C.save_settings(values)
        except Exception as ex:
            self.error_tb.Text = u'Could not save the settings: %s' % ex
            return
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()


NONE_LABEL = u'(none)'


class TagTypesWindow(forms.WPFWindow):
    """Default tag type per element category, remembered per user."""

    def __init__(self, highlight=()):
        forms.WPFWindow.__init__(self, os.path.join(HERE, 'TagTypes.xaml'))
        self.saved = None
        current = saved_tag_types()
        self.combos = {}
        missing = []
        for i, (label, bics, short) in enumerate(TAG_TYPES):
            cid = category_id(bics[0])
            options = AT.tag_types_for(doc, cid)
            rd = RowDefinition()
            rd.Height = GridLength.Auto
            self.rows_grid.RowDefinitions.Add(rd)
            lab = TextBlock()
            lab.Text = label
            lab.Margin = Thickness(0, 4, 8, 4)
            lab.VerticalAlignment = VerticalAlignment.Center
            if cid in highlight:
                lab.FontWeight = FontWeights.Bold
            combo = ComboBox()
            combo.Margin = Thickness(0, 3, 0, 3)
            combo.Items.Add(NONE_LABEL if options else u'(no tag family loaded)')
            sel = 0
            for k, (name, sym) in enumerate(options):
                combo.Items.Add(name)
                if sym.UniqueId == current.get(str(cid)):
                    sel = k + 1
            combo.SelectedIndex = sel
            combo.IsEnabled = bool(options)
            if cid in highlight and sel == 0:
                missing.append(label)
            for col, ctl in enumerate((lab, combo)):
                WGrid.SetRow(ctl, i)
                WGrid.SetColumn(ctl, col)
                self.rows_grid.Children.Add(ctl)
            self.combos[cid] = (combo, options)
        if missing:
            self.note_tb.Text = u'Choose a tag type for: %s.' % u', '.join(missing)

    def clear_click(self, sender, args):
        for combo, options in self.combos.values():
            combo.SelectedIndex = 0

    def save_click(self, sender, args):
        data = {}
        for cid, (combo, options) in self.combos.items():
            k = combo.SelectedIndex
            if k > 0:
                data[str(cid)] = options[k - 1][1].UniqueId
        save_tag_types(data)
        self.saved = data
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()


class MainWindow(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, os.path.join(HERE, 'AutoDimensions.xaml'))
        self.chosen = None
        self.groups = []
        dim_labels = [l for l, _, _ in AD.ELEMENT_TYPES]
        tag_labels = [l for l, _, _ in TAG_TYPES]
        ann_labels = [l for l, _ in ANNOTATE]
        for panel, key, labels, default in (
                (self.dim_sp, 'dim_types', dim_labels, dim_labels),
                (self.tag_sp, 'tag_types_on', tag_labels, []),
                (self.ann_sp, 'annotate_on', ann_labels, [])):
            last = _remembered(key, labels, default)
            checks = []
            for l in labels:
                cb = CheckBox()
                cb.Content = l
                cb.IsChecked = l in last
                cb.Margin = Thickness(0, 2, 0, 2)
                panel.Children.Add(cb)
                checks.append(cb)
            self.groups.append((key, checks))
        self.info_tb.Text = (u'View: %s, scale 1:%d. Every visible element of the ticked types is '
                             u'processed; grids are taken from the view.' % (view.Name, view.Scale))

    def settings_click(self, sender, args):
        SettingsWindow().ShowDialog()

    def tag_types_click(self, sender, args):
        TagTypesWindow().ShowDialog()

    def ok_click(self, sender, args):
        chosen = {}
        for key, checks in self.groups:
            chosen[key] = [cb.Content for cb in checks if cb.IsChecked]
            try:
                setattr(cfg, key, list(chosen[key]))
            except Exception:
                pass
        try:
            script.save_config()
        except Exception:
            pass
        self.chosen = chosen if any(chosen.values()) else None
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()


# ====================================================================== helpers

def element_blockers(elements, m, t_line, half):
    """s intervals of element footprints crossing the band of a dimension line."""
    n = C.perp(m)
    out = []
    for ei in elements:
        if not ei.hull:
            continue
        t0, t1 = ei.span(n)
        if t1 < t_line - half or t0 > t_line + half:
            continue
        out.append(ei.span(m))
    return out


def fit_created(builder, entries, elements, settings):
    """Values: centered, or slid out when they do not fit (estimate), then
    corrected with their real width, then the dimensions of each element are
    pushed out where a value still touches another dimension of the element."""
    half = C.paper_to_ft(settings['zone_half_mm'], builder.scale)
    moved = []
    for dim, m, t, mark, aux, ei, label in entries:
        try:
            mv = C.fit_texts(dim, builder.frame, m, settings, builder.scale, builder.zones, t,
                             element_blockers(elements, m, t, half))
        except Exception:
            mv = []
        if mv:
            moved.append((dim, m, mv))
    doc.Regenerate()
    widths = {}
    for dim, m, mv in moved:
        try:
            widths.update(C.correct_texts(dim, view, builder.frame, m, settings, builder.scale, mv))
        except Exception:
            pass
    doc.Regenerate()
    by_elem = {}
    for dim, m, t, mark, aux, ei, label in entries:
        if ei is not None:
            by_elem.setdefault(ei.id, []).append((dim, mark))
    steps = 0
    for items in by_elem.values():
        try:
            steps += C.resolve_corners(doc, view, builder.frame, items, settings, builder.scale, widths)
        except Exception:
            pass
    return len(moved), steps


def drop_rejected(entries):
    """After commit: entries whose dimension Revit deleted, and their aux lines."""
    rejected, aux = [], []
    for e in entries:
        dim = e[0]
        ok = False
        try:
            ok = dim.IsValidObject
        except Exception:
            ok = False
        if not ok:
            rejected.append(e)
            aux += e[4]
    return rejected, aux


def delete_ids(ids):
    if not ids:
        return
    t = DB.Transaction(doc, u'Remove unused helper lines')
    t.Start()
    for i in ids:
        try:
            el = doc.GetElement(DB.ElementId(Int64(i)))
            if el is not None:
                doc.Delete(el.Id)
        except Exception:
            pass
    t.Commit()


# ====================================================================== main

def collect_visible(bics):
    out = []
    for bic in bics:
        out += list(DB.FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType())
    return out


def main():
    if not isinstance(view, DB.ViewPlan) or view.IsTemplate:
        forms.alert(u'Open a plan view.', title=u'Auto Dimensions')
        return

    win = MainWindow()
    win.ShowDialog()
    if not win.chosen:
        return
    dim_chosen = win.chosen.get('dim_types', [])
    tag_chosen = win.chosen.get('tag_types_on', [])
    ann_keys = [k for l, k in ANNOTATE if l in win.chosen.get('annotate_on', [])]
    settings = C.load_settings()
    do_grids = u'Grids' in dim_chosen
    dim_slabs = u'Slabs (structural floors)' in dim_chosen
    tag_slabs = u'Slabs (structural floors)' in tag_chosen
    need_slabs = dim_slabs or tag_slabs or 'steps' in ann_keys or 'spots' in ann_keys

    # every element of the chosen types visible in the active view (hidden
    # elements and those outside the crop are left out by the collector)
    dim_map = AD.category_map(dim_chosen)
    tag_map = {}
    for label, bics, short in TAG_TYPES:
        if label in tag_chosen:
            for bic in bics:
                tag_map[category_id(bic)] = short
    bics = set()
    for label, cats, short in AD.ELEMENT_TYPES:
        if label in dim_chosen:
            bics.update(cats)
    for label, cats, short in TAG_TYPES:
        if label in tag_chosen:
            bics.update(cats)
    if need_slabs:
        bics.add(DB.BuiltInCategory.OST_Floors)
    visible = collect_visible(list(bics))

    frame = C.ViewFrame(view)
    exact_cos = math.cos(math.radians(settings['exact_deg']))
    seen, elements, tag_only, slabs, rows = set(), [], [], [], []
    crop = AS.crop_polygon(view, frame)
    for el in visible:
        if el is None or AD.is_nested(el) or C.eid(el.Id) in seen:
            continue
        seen.add(C.eid(el.Id))
        key = AD.category_key(el)
        if key == category_id(DB.BuiltInCategory.OST_Floors):
            if not isinstance(el, DB.Floor) or not AS.is_structural(el):
                continue
            si = AS.build_slab(doc, view, frame, el, exact_cos, crop)
            if si.skip:
                if dim_slabs or tag_slabs:
                    rows.append((si, u'-', [('skip', si.skip)]))
            else:
                slabs.append(si)
            continue
        cat = dim_map.get(key) or tag_map.get(key)
        if cat is None:
            continue
        ei = AD.build_element(el, cat, view, frame)
        if ei.skip:
            rows.append((ei, u'-', [('skip', ei.skip)]))
            continue
        if key in dim_map:
            elements.append(ei)
        else:
            tag_only.append(ei)

    dim_elements = [ei for ei in elements]
    need_dims = bool(dim_elements) or do_grids or (dim_slabs and slabs)
    grids, grid_skipped = AD.collect_grids(doc, view, frame)
    tag_targets = [ei for ei in elements + tag_only if tag_map.get(AD.category_key(ei.elem))]
    if tag_slabs:
        tag_targets += slabs
    no_grids = need_dims and not grids
    if no_grids:
        if not tag_targets and not ann_keys:
            forms.alert(u'There are no grids visible in this view.', title=u'Auto Dimensions')
            return
        dim_elements, do_grids, dim_slabs, need_dims = [], False, False, False
    if not need_dims and not tag_targets and not ann_keys:
        forms.alert(u'Nothing to do in this view for the ticked options.', title=u'Auto Dimensions')
        return
    tag_plan = choose_tags(tag_targets) if tag_targets else None
    if tag_plan is False:
        return   # cancelled

    planner = AD.Planner(grids, settings)
    builder = AD.Builder(doc, view, frame, settings, elements + tag_only)
    handler = C.DimFailureSwallower()
    pending = []

    before = snapshot()
    grid_created, grid_skipped_dims = [], []
    rejected, slab_builder, step_results = [], None, []
    tag_results, spot_results, break_results = {}, [], []
    tg = DB.TransactionGroup(doc, u'Auto Dimensions')
    tg.Start()
    try:
        if do_grids:
            # grids first: the dimensions of the elements then keep clear of them
            t = C.start_transaction(doc, u'Auto Dimensions (grids)', handler)
            grid_created, grid_skipped_dims = AG.create(doc, view, settings)
            t.Commit()
        builder.zones = C.zones_from_view_dims(
            doc, view, frame, C.paper_to_ft(settings['zone_half_mm'], view.Scale or 100))
        first_batch, second_batch = [], []
        if dim_elements:
            t = C.start_transaction(doc, u'Auto Dimensions', handler)
            thick = [ei for ei in dim_elements if ei.cat == 'Thickened']
            if thick:
                TH.mark_segments(grids)
                TH.prepare(doc, view, frame, thick, settings)
            for ei in dim_elements:
                try:
                    if ei.cat == 'Thickened':
                        res, case = TH.dimension(builder, grids, ei, thick)
                    else:
                        res, case = AD.dimension_element(builder, planner, ei, pending)
                except Exception as ex:
                    res, case = [('error', u'unexpected error: %s' % ex)], u'-'
                rows.append((ei, case, res))
            t.Commit()
            first_batch = list(builder.created)
            if thick:
                t = C.start_transaction(doc, u'Auto Dimensions (check)', handler)
                TH.drop_wrong(doc, first_batch)
                t.Commit()
            # values in a separate transaction: moving values and dimensions in
            # the same transaction that created them made Revit reject every
            # dimension ("references no longer parallel") during the tests
            alive = [e for e in first_batch if e[0].IsValidObject]
            t = C.start_transaction(doc, u'Auto Dimensions (values)', handler)
            fit_created(builder, alive, elements, settings)
            t.Commit()

        # ends without a face: ask the modeler
        if pending:
            items = [u'%s · %s end · from %s' % (p[0].label, p[2], p[3].names) for p in pending]
            ticked = forms.SelectFromList.show(
                items, multiselect=True, button_name=u'Dimension ticked ends',
                title=u'These ends have no face (joined to another element). '
                      u'Dimension them to their visible end?',
                width=700, height=420) or []
            todo = [p for p, label in zip(pending, items) if label in ticked]
            if todo:
                start = len(builder.created)
                t2 = C.start_transaction(doc, u'Auto Dimensions (ends)', handler)
                for ei, m, which, datum, side, key, s_end in todo:
                    status, text = builder.end(ei, m, which, datum, side, key, ('aux', s_end))
                    for row in rows:
                        if row[0] is ei:
                            row[2].append((status, u'%s end, to the visible end (detail line)%s' % (
                                which, (u', ' + text) if text else u'')))
                t2.Commit()
                second_batch = builder.created[start:]
                t3 = C.start_transaction(doc, u'Auto Dimensions (end values)', handler)
                fit_created(builder, [e for e in second_batch if e[0].IsValidObject], elements, settings)
                t3.Commit()

        rejected, aux = drop_rejected(first_batch + second_batch)
        delete_ids(aux)

        if slabs and (dim_slabs or 'steps' in ann_keys):
            slab_builder, step_results = run_slabs(frame, settings, grids, slabs, rows, handler,
                                                   dim_slabs, 'steps' in ann_keys)

        if 'spots' in ann_keys and slabs:
            t5 = C.start_transaction(doc, u'Auto Dimensions (spot elevations)', handler)
            spot_results = AN.place_spots(doc, view, frame, settings, slabs, crop)
            t5.Commit()

        if 'breaks' in ann_keys:
            t6 = C.start_transaction(doc, u'Auto Dimensions (break lines)', handler)
            break_results = AN.place_breaks(doc, view, frame, settings, crop)
            t6.Commit()

        if tag_plan:
            for ei in tag_targets:
                if not any(r[0] is ei for r in rows):
                    rows.append((ei, u'-', []))
            t4 = C.start_transaction(doc, u'Auto Dimensions (tags)', handler)
            tag_results = run_tags(frame, settings, elements + tag_only,
                                   [ei for ei in tag_targets if getattr(ei, 'is_slab', False)],
                                   [ei for ei in tag_targets if not getattr(ei, 'is_slab', False)],
                                   tag_plan)
            t4.Commit()
        tg.Assimilate()
    except Exception as ex:
        tg.RollBack()
        forms.alert(u'Error, nothing was changed:\n%s' % ex, title=u'Auto Dimensions')
        return

    created_ids = snapshot() - before
    moved_tags = []
    if tag_plan and tag_plan.get('action') == 'move':
        for ei in tag_targets:
            moved_tags += [C.eid(t.Id) for t in tag_plan['existing'].get(ei.id, [])]
    if no_grids:
        output.print_md(u'**No grids visible in this view: nothing was dimensioned.**')
    report(rows, grid_skipped if need_dims else [], rejected, handler, builder,
           tag_results if tag_plan else None, slab_builder, step_results, grid_created,
           grid_skipped_dims, spot_results, break_results)
    try:
        overlaps = OV.find(doc, view, frame, settings, created_ids | set(moved_tags))
        OV.print_report(output, doc, overlaps)
    except Exception as ex:
        output.print_md(u'Overlap check failed: %s' % ex)


def snapshot():
    """Ids of the dimensions, tags and annotation instances of the view."""
    out = set()
    for cls in (DB.Dimension, DB.IndependentTag, DB.FamilyInstance):
        for e in C.owned_by_view(doc, view, cls):
            out.add(C.eid(e.Id))
    return out


# ====================================================================== slabs

def run_slabs(frame, settings, grids, slabs, rows, handler, do_dims=True, do_steps=True):
    """Slab edges, depressions and step tags, then their values. Inside the
    transaction group of main()."""
    half = C.paper_to_ft(settings['zone_half_mm'], view.Scale or 100)
    zones = C.zones_from_view_dims(doc, view, frame, half)
    keys = set(mk.get('key') for d, mk in C.marked_dimensions(doc, view) if mk.get('key'))
    sb = AS.SlabBuilder(doc, view, frame, settings, grids, zones, keys)
    t = C.start_transaction(doc, u'Auto Dimensions (slabs)', handler)
    results, depressions = {}, set()
    if do_dims:
        results, depressions = AS.dimension_slabs(sb, slabs)
    else:
        AS.link_shared(slabs, sb.exact_cos)
    steps = sb.step_tags(slabs, AS.existing_step_pairs(doc, view)) if do_steps else []
    t.Commit()
    if sb.steps:
        t = C.start_transaction(doc, u'Auto Dimensions (step check)', handler)
        steps = AS.drop_flat_steps(doc, sb, steps)
        t.Commit()
    if do_dims:
        t = C.start_transaction(doc, u'Auto Dimensions (slab values)', handler)
        doc.Regenerate()
        for dim, m, u, mark, si in sb.created:
            if dim.IsValidObject:
                try:
                    C.fit_texts(dim, frame, m, settings, sb.scale, sb.zones, u)
                except Exception:
                    pass
        t.Commit()
        for si in slabs:
            res = results.get(si.id, [])
            lost = sum(1 for d, m, u, mk, s in sb.created if s is si and not d.IsValidObject)
            if lost:
                res.append(('error', u'%d dimensions rejected by Revit' % lost))
            rows.append((si, u'depression' if si.id in depressions else u'slab', res))
    return sb, steps


# ====================================================================== tags

def choose_tags(elements):
    """Tag type per element category (Tag types window, remembered per user)
    and what to do with elements that are already tagged. Returns a dict,
    None (nothing to tag) or False (cancelled)."""
    needed = []
    for ei in elements:
        cid = AT.element_category_id(ei.elem)
        if cid is not None and cid not in needed:
            needed.append(cid)

    def resolve():
        saved = saved_tag_types()
        types, missing = {}, []
        for cid in needed:
            sym = None
            for label, s in AT.tag_types_for(doc, cid):
                if s.UniqueId == saved.get(str(cid)):
                    sym = s
            types[cid] = sym
            if sym is None and AT.tag_types_for(doc, cid):
                missing.append(cid)
        return types, missing

    types, missing = resolve()
    if missing:
        w = TagTypesWindow(highlight=missing)
        w.ShowDialog()
        if w.saved is None:
            return False
        types, missing = resolve()

    existing = AT.tags_by_element(doc, view)
    tagged = [ei for ei in elements if existing.get(ei.id)]
    action = 'new'
    if tagged:
        choice = forms.CommandSwitchWindow.show(
            [u'Skip them', u'Move their tag', u'Replace their tag'],
            message=u'%d of the elements to tag already have a tag in this view.' % len(tagged))
        if not choice:
            return False
        action = {u'Skip them': 'skip', u'Move their tag': 'move', u'Replace their tag': 'replace'}[choice]
    return {'types': types, 'existing': existing, 'action': action}


def run_tags(frame, settings, obstacle_elements, slabs, elements, plan):
    """Inside an open transaction. Returns {element id: (status, text)}."""
    existing, action = plan['existing'], plan['action']
    out = {}
    skip_ids = []
    everything = list(elements) + list(slabs)
    if action in ('move', 'replace'):
        for ei in everything:
            skip_ids += [C.eid(t.Id) for t in existing.get(ei.id, [])]
    tagger = AT.Tagger(doc, view, frame, settings, obstacle_elements)
    tagger.prepare(skip_ids)
    for ei in everything:
        old = existing.get(ei.id, [])
        dims = AT.dim_items_for(doc, view, ei.id)
        slab = getattr(ei, 'is_slab', False)
        try:
            if old and action == 'skip':
                out[ei.id] = ('skip', u'already tagged, skipped')
                continue
            if old and action == 'move':
                out[ei.id] = AS.tag_inside(tagger, ei, old[0]) if slab else tagger.place(ei, old[0], dims)
                continue
            if old and action == 'replace':
                for t in old:
                    doc.Delete(t.Id)
            type_ = plan['types'].get(AT.element_category_id(ei.elem))
            if type_ is None:
                out[ei.id] = ('skip', u'no tag type chosen for this category (Tag types...)')
                continue
            if slab:
                tag = DB.IndependentTag.Create(doc, type_.Id, view.Id, DB.Reference(ei.elem), False,
                                               DB.TagOrientation.Horizontal, frame.to3d(ei.center))
                out[ei.id] = AS.tag_inside(tagger, ei, tag)
            else:
                tag, res = tagger.create(ei, type_.Id, dims)
                out[ei.id] = res
        except Exception as ex:
            out[ei.id] = ('error', u'tag: %s' % ex)
    return out


def report(rows, grid_skipped, rejected, handler, builder, tag_results=None,
           slab_builder=None, step_results=(), grid_created=(), grid_skipped_dims=(),
           spot_results=(), break_results=()):
    created = len(builder.created) - len(rejected)
    rejected_by_elem = {}
    for e in rejected:
        if e[5] is not None:
            rejected_by_elem.setdefault(e[5].id, []).append(e[6])

    output.print_md(u'## Auto Dimensions · %s (1:%d)' % (view.Name, builder.scale))
    if slab_builder is not None:
        created += sum(1 for e in slab_builder.created if e[0].IsValidObject)
    created += len(grid_created)
    if grid_created or grid_skipped_dims:
        output.print_md(u'Grid dimensions created: **%d**' % len(grid_created))
        errs = [(desc, why) for desc, why in grid_skipped_dims if why.startswith(u'Revit')]
        for desc, why in errs:
            output.print_md(u'- %s: %s' % (desc, why))
    output.print_md(u'Dimensions created: **%d**' % created)
    if step_results:
        ok = sum(1 for r in step_results if r[0] == 'ok')
        output.print_md(u'Auto Step Tags placed: **%d**' % ok)
        for st, text in step_results:
            if st != 'ok':
                output.print_md(u'- %s' % text)

    if tag_results is not None:
        ok = sum(1 for r in tag_results.values() if r[0] == 'ok')
        output.print_md(u'Tags placed: **%d**' % ok)
    if spot_results:
        ok = sum(1 for r in spot_results if r[1] == 'ok')
        output.print_md(u'Spot elevations placed: **%d**' % ok)
        for si, st, text in spot_results:
            if st != 'ok':
                output.print_md(u'- %s %s: %s' % (output.linkify(si.elem.Id), si.label, text))
    if break_results:
        made = [t for st, t in break_results if st == 'ok']
        output.print_md(u'Break lines: %s' % (u'; '.join(made) if made else u'none placed'))
        for st, text in break_results:
            if st != 'ok':
                output.print_md(u'- %s' % text)
    if builder.style_warning:
        output.print_md(u'Warning: the line style "BA AutoDim Helper" could not be created, '
                        u'helper detail lines use the default style.')

    table, problems = [], []
    for ei, case, res in rows:
        bad = [r for r in res if r[0] in ('skip', 'error', 'ask')]
        for label in rejected_by_elem.get(ei.id, []):
            bad.append(('error', u'%s: Revit rejected it' % label))
        ok = sum(1 for r in res if r[0] == 'ok') - len(rejected_by_elem.get(ei.id, []))
        tr = (tag_results or {}).get(ei.id)
        if tr is not None and (tr[0] != 'ok' or tr[1]):
            bad.append((tr[0], tr[1]))
        notes = u'; '.join(r[1] for r in bad)
        table.append([output.linkify(ei.elem.Id), ei.cat, case, str(max(0, ok)), notes])
        if bad:
            problems.append(ei.elem.Id)
    if table:
        output.print_table(table, columns=[u'Element', u'Type', u'Grids', u'Created', u'Skipped / notes'])
    if problems:
        output.print_md(u'Select the elements with notes: %s' % output.linkify(problems, title=u'%d elements' % len(problems)))

    if grid_skipped:
        output.print_md(u'Grids not used: ' + u', '.join(u'%s (%s)' % (g.Name, why) for g, why in grid_skipped))
    if handler.errors:
        output.print_md(u'### Revit messages')
        for msg in sorted(set(handler.errors)):
            output.print_md(u'- %s' % msg)


if __name__ == '__main__':
    main()
