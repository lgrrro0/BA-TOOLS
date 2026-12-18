# -*- coding: utf-8 -*-
"""Respaces the dimensions made by Auto Dimensions after the view scale changed.

Only dimensions created by Auto Dimensions are touched (they carry a mark);
dimensions made by hand are never moved. A marked dimension that someone
moved by hand is left where it is and listed in the report.

For each marked dimension in the active view:
1. The distance from the element (or from the grid heads) is recomputed
   with the current scale and the dimension is moved there.
2. Values are centered again and the ones that do not fit between the end
   symbols slide along the dimension line to the outside.
3. Grid dimensions are moved to the distances of the new scale.
4. Tags placed by Auto Dimensions are placed again (corner, leader lengths
   on paper), unless someone moved them by hand."""
__title__ = u"Refresh\nDimensions"
__author__ = "Luis Guerrero"

import Autodesk.Revit.DB as DB

from pyrevit import forms, revit, script

import ba_autodim as AD
import ba_autodim_common as C
import ba_autotag as AT
import ba_autoslab as AS
import ba_autogrid as AG
import ba_annotate as AN
import math

doc = revit.doc
view = doc.ActiveView
output = script.get_output()

MOVED_TOL_FT = 1.0 / C.MM_PER_FT   # 1 mm in the model


def main():
    if view.IsTemplate:
        forms.alert(u'The active view is a view template.', title=u'Refresh Dimensions')
        return
    marked = C.marked_dimensions(doc, view)
    tags = AT.marked_tags(doc, view)
    breaks = [fi for fi in C.owned_by_view(doc, view, DB.FamilyInstance)
              if (C.get_mark(fi) or {}).get('tool') == 'AutoBreak']
    if not marked and not tags and not breaks:
        forms.alert(u'There are no dimensions, tags or break lines made by Auto Dimensions in this view.',
                    title=u'Refresh Dimensions')
        return

    settings = C.load_settings()
    scale = view.Scale or 100
    frame = C.ViewFrame(view)
    moved, refit, by_hand, fixed, errors = [], 0, [], 0, []
    corner_steps = 0

    t = DB.Transaction(doc, u'Refresh Dimensions')
    t.Start()
    try:
        work = []
        for dim, mk in marked:
            if mk.get('kind') == 'grid':
                try:
                    d = mk['d']
                    t_now = C.dot(frame.to2d(dim.Curve.Origin), (d[0], d[1]))
                    if abs(t_now - mk['t']) > MOVED_TOL_FT:
                        by_hand.append(dim.Id)
                    elif AG.refresh(doc, view, dim, mk, settings):
                        moved.append(dim.Id)
                except Exception as ex:
                    errors.append((dim.Id, u'grid dimension: %s' % ex))
                continue
            if mk.get('fixed') or 'm' not in mk or mk.get('elem') is None:
                fixed += 1   # slab dimensions (they do not depend on the scale)
                continue
            m = (mk['m'][0], mk['m'][1])
            n = C.perp(m)
            try:
                t_now = C.dot(frame.to2d(dim.Curve.Origin), n)
            except Exception as ex:
                errors.append((dim.Id, u'%s' % ex))
                continue
            if abs(t_now - mk['perp']) > MOVED_TOL_FT:
                by_hand.append(dim.Id)
                continue
            mk['corner_mm'] = 0.0          # corner shifts are worked out again below
            mk['scale'] = scale
            t_new = C.mark_t(mk, scale)
            try:
                C.move_dim_to(doc, frame, dim, mk, t_new)
                if abs(t_new - t_now) > 1e-6:
                    moved.append(dim.Id)
            except Exception as ex:
                errors.append((dim.Id, u'could not move it: %s' % ex))
                continue
            C.reset_texts(dim)
            work.append((dim, mk, m, t_new))

        doc.Regenerate()
        half = C.paper_to_ft(settings['zone_half_mm'], scale)
        moved_texts = []
        for dim, mk, m, t_line in work:
            zones = C.zones_from_view_dims(doc, view, frame, half, skip_ids=(C.eid(dim.Id),))
            try:
                mv = C.fit_texts(dim, frame, m, settings, scale, zones, t_line)
            except Exception:
                mv = []
            if mv:
                refit += len(mv)
                moved_texts.append((dim, m, mv))
        doc.Regenerate()
        widths = {}
        for dim, m, mv in moved_texts:
            try:
                widths.update(C.correct_texts(dim, view, frame, m, settings, scale, mv))
            except Exception:
                pass
        doc.Regenerate()
        by_elem = {}
        for dim, mk, m, t_line in work:
            by_elem.setdefault(mk['elem'], []).append((dim, mk))
        for items in by_elem.values():
            try:
                corner_steps += C.resolve_corners(doc, view, frame, items, settings, scale, widths)
            except Exception:
                pass
        t.Commit()
    except Exception as ex:
        t.RollBack()
        forms.alert(u'Error, nothing was changed:\n%s' % ex, title=u'Refresh Dimensions')
        return

    tag_ok, tag_by_hand, tag_errors = refresh_tags(tags, settings, frame)
    breaks_done = 0
    if breaks:
        tb = DB.Transaction(doc, u'Refresh Dimensions (break lines)')
        tb.Start()
        try:
            breaks_done = AN.refresh_breaks(doc, view, frame, settings)
            tb.Commit()
        except Exception as ex:
            tb.RollBack()
            tag_errors.append((view.Id, u'break lines not updated: %s' % ex))

    output.print_md(u'## Refresh Dimensions · %s (1:%d)' % (view.Name, scale))
    output.print_md(u'Dimensions of Auto Dimensions in the view: **%d**' % len(marked))
    output.print_md(u'Moved to the new scale: **%d** · values moved outside: **%d**' % (len(moved), refit))
    if corner_steps:
        output.print_md(u'Pushed out to clear values at corners: %d steps' % corner_steps)
    if fixed:
        output.print_md(u'Slab dimensions (not scale dependent), left as they are: %d' % fixed)
    if by_hand:
        output.print_md(u'Moved by hand, left where they are: %s' % output.linkify(
            by_hand, title=u'%d dimensions' % len(by_hand)))
    for i, why in errors:
        output.print_md(u'- %s: %s' % (output.linkify(i), why))
    if tags:
        output.print_md(u'Tags placed again: **%d** of %d' % (tag_ok, len(tags)))
    if tag_by_hand:
        output.print_md(u'Tags moved by hand, left where they are: %s' % output.linkify(
            tag_by_hand, title=u'%d tags' % len(tag_by_hand)))
    if breaks:
        output.print_md(u'Break lines updated to the new scale: **%d** of %d' % (breaks_done, len(breaks)))
    for i, why in tag_errors:
        output.print_md(u'- %s: %s' % (output.linkify(i), why))


def _short_category(elem):
    cid = AT.element_category_id(elem)
    for label, cats, short in AD.ELEMENT_TYPES:
        if any(C.eid(DB.ElementId(b)) == cid for b in cats):
            return short
    return 'Column'


def refresh_tags(tags, settings, frame):
    """Separate transaction, after the dimensions are in their new place."""
    if not tags:
        return 0, [], []
    work, by_hand, errors, elements = [], [], [], []
    exact_cos = math.cos(math.radians(settings['exact_deg']))
    for tag, mk in tags:
        if AT.head_moved(tag, mk, frame):
            by_hand.append(tag.Id)
            continue
        try:
            elem = list(tag.GetTaggedLocalElements())[0]
        except Exception:
            errors.append((tag.Id, u'tagged element not found'))
            continue
        if mk.get('inside') or isinstance(elem, DB.Floor):
            ei = AS.build_slab(doc, view, frame, elem, exact_cos, AS.crop_polygon(view, frame))
        else:
            ei = AD.build_element(elem, _short_category(elem), view, frame)
            elements.append(ei)
        if ei.skip:
            errors.append((tag.Id, ei.skip))
            continue
        work.append((tag, ei))
    ok = 0
    if not work:
        return ok, by_hand, errors
    handler = C.DimFailureSwallower()
    t = C.start_transaction(doc, u'Refresh Dimensions (tags)', handler)
    try:
        tagger = AT.Tagger(doc, view, frame, settings, elements)
        tagger.prepare([C.eid(tag.Id) for tag, _ in work])
        for tag, ei in work:
            if getattr(ei, 'is_slab', False):
                status, text = AS.tag_inside(tagger, ei, tag)
            else:
                status, text = tagger.place(ei, tag, AT.dim_items_for(doc, view, ei.id))
            if status == 'ok':
                ok += 1
            if text:
                errors.append((tag.Id, text))
        t.Commit()
    except Exception as ex:
        t.RollBack()
        errors.append((view.Id, u'tags not moved: %s' % ex))
        ok = 0
    return ok, by_hand, errors


if __name__ == '__main__':
    main()
