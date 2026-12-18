# -*- coding: utf-8 -*-
"""Checks the legibility of every annotation of a view, made by the BA tools
or not.

Annotation over annotation: texts and symbols (dimension values, tags, text
notes, spot elevations and slopes, annotation symbols, grid heads, section
heads and elevation marks) against each other and against lines (dimension
lines, leaders, detail lines, break lines, grid lines, section lines and
callout boundaries).
Annotation over model: an image of the view without annotations is exported
(the view is not changed) and the model ink under each text or symbol is
measured; above the limit in Auto Dimensions > Settings it is reported.

Runs on the active plan view. Grid lines are not checked, only grid heads.
Each row of the report has a magnifier that selects the
elements and zooms to them. Optionally the problems are painted red in the
views; Clear red takes the color off (do it before saving the model)."""
__title__ = u"Annotation\nAudit"
__author__ = "Luis Guerrero"

import os

import clr
clr.AddReference('PresentationCore')
clr.AddReference('PresentationFramework')
clr.AddReference('WindowsBase')
from System import Int64

import Autodesk.Revit.DB as DB

from pyrevit import forms, revit, script

import ba_autodim_common as C
import ba_autoslab as AS
import ba_audit as AU

doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()
HERE = os.path.dirname(__file__)

PLAN_TYPES = (DB.ViewType.FloorPlan, DB.ViewType.CeilingPlan, DB.ViewType.EngineeringPlan,
              DB.ViewType.AreaPlan)


class AuditWindow(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, os.path.join(HERE, 'AnnotationAudit.xaml'))
        self.result = None
        v = doc.ActiveView
        self.view_tb.Text = u'Active view: %s (1:%d)' % (v.Name, v.Scale)

    def _views(self):
        v = doc.ActiveView
        return [(u'', v)] if v.ViewType in PLAN_TYPES else []

    def clear_click(self, sender, args):
        views = self._views()
        t = DB.Transaction(doc, u'Annotation Audit (clear red)')
        t.Start()
        n = 0
        for sn, v in views:
            n += AU.clear_red(doc, v)
        t.Commit()
        self.info_tb.Text = u'Red taken off %d elements in %d views.' % (n, len(views))

    def ok_click(self, sender, args):
        self.result = {'views': self._views(), 'ann': bool(self.ann_cb.IsChecked),
                       'model': bool(self.model_cb.IsChecked), 'red': bool(self.red_cb.IsChecked)}
        self.Close()

    def cancel_click(self, sender, args):
        self.Close()


def _name(i):
    try:
        e = doc.GetElement(DB.ElementId(Int64(i)))
        if isinstance(e, DB.Grid):
            return u'grid %s' % e.Name
        if e.Category is not None:
            return u'%s %d' % (e.Category.Name, i)
        return u'%s %d' % (e.GetType().Name, i)
    except Exception:
        return str(i)


def _ids(*ids):
    return [DB.ElementId(Int64(i)) for i in ids]


def main():
    win = AuditWindow()
    win.ShowDialog()
    r = win.result
    if not r:
        return
    if not r['views']:
        forms.alert(u'Open a plan view.', title=u'Annotation Audit')
        return
    if not r['ann'] and not r['model']:
        return
    settings = C.load_settings()
    output.print_md(u'## Annotation Audit')
    seen_pairs = set()
    total_ann = total_model = 0
    with forms.ProgressBar(title=u'Annotation Audit ({value} of {max_value})') as pb:
        for k, (sheet, view) in enumerate(r['views']):
            pb.update_progress(k, len(r['views']))
            frame = C.ViewFrame(view)
            crop = AS.crop_polygon(view, frame)
            items = AU.collect_all(doc, view, frame, settings, crop)
            title = u'%s%s (1:%d)' % ((sheet + u' · ') if sheet else u'', view.Name, view.Scale)
            output.print_md(u'### %s' % title)
            red = set()
            if r['ann']:
                cell = C.paper_to_ft(15.0, view.Scale or 100)
                rows = [x for x in AU.find_overlaps(items, cell)
                        if (min(x[0], x[2]), max(x[0], x[2])) not in seen_pairs]
                for x in rows:
                    seen_pairs.add((min(x[0], x[2]), max(x[0], x[2])))
                total_ann += len(rows)
                if rows:
                    table = [[output.linkify(_ids(ia, ib)), u'%s of %s' % (AU.LABEL[ka], _name(ia)),
                              u'%s of %s' % (AU.LABEL[kb], _name(ib))] for ia, ka, ib, kb in rows]
                    output.print_table(table, columns=[u'Zoom', u'Annotation', u'Over'],
                                       title=u'Annotation over annotation: %d' % len(rows))
                    for ia, ka, ib, kb in rows:
                        red.add(ia)
                        if kb in AU.TEXT:
                            red.add(ib)
                else:
                    output.print_md(u'Annotation over annotation: none.')
            if r['model']:
                rows, note = AU.contrast_check(doc, view, frame, settings, items, crop)
                total_model += len(rows)
                if note:
                    output.print_md(u'Annotation over model: %s' % note)
                if rows:
                    table = [[output.linkify(_ids(i)), u'%s of %s' % (AU.LABEL[kd], _name(i)), u'%d%%' % pct]
                             for i, kd, pct in rows]
                    output.print_table(table, columns=[u'Zoom', u'Annotation', u'Model ink under it'],
                                       title=u'Annotation over model: %d' % len(rows))
                    red.update(i for i, kd, pct in rows)
                elif not note:
                    output.print_md(u'Annotation over model: none.')
            if r['red'] and red:
                t = DB.Transaction(doc, u'Annotation Audit (red)')
                t.Start()
                try:
                    AU.paint_red(doc, view, sorted(red))
                    t.Commit()
                except Exception as ex:
                    t.RollBack()
                    output.print_md(u'Could not paint red: %s' % ex)
    output.print_md(u'**Total:** %d annotation over annotation, %d annotation over model, in %d views.'
                    % (total_ann, total_model, len(r['views'])))
    if r['red']:
        output.print_md(u'The problems are painted red. Use Annotation Audit > Clear red before saving.')


if __name__ == '__main__':
    main()
