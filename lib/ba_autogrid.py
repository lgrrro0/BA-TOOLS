# -*- coding: utf-8 -*-
"""Grid dimensions for Auto Dimensions (the old Grid Dimensions button).

Grids visible in the view are grouped by direction (parallel grids, any
angle). At each end of a group the grid heads are located and two dimension
lines are placed inward from them: the overall (first to last grid) and,
further in, the chain through every grid. Distances are in mm on paper
(Settings), so they follow the view scale; Refresh Dimensions moves them
when the scale changes. Only grids that reach each dimension line are
dimensioned. Curved and multi-segment grids, and dimensions that already
exist in the view, are skipped. Each dimension carries a mark
{'tool': 'AutoDim', 'kind': 'grid', ...} with what Refresh needs.
"""
import Autodesk.Revit.DB as DB

import ba_autodim_common as C
import grid_dims as gd


def _offsets(settings, scale):
    return (('overall', C.paper_to_ft(settings['grid_overall_mm'], scale)),
            ('chain', C.paper_to_ft(settings['grid_chain_mm'], scale)))


def create(doc, view, settings):
    """Inside an open transaction. Returns (created [(desc, dim)], skipped
    [(desc, reason)])."""
    scale = view.Scale or 100
    O, u, v, w = view.Origin, view.RightDirection, view.UpDirection, view.ViewDirection
    existing = gd._existing_sets(doc, view)
    grps, skipped_grids = gd.groups(doc, view)
    created, skipped = [], []
    for g, why in skipped_grids:
        skipped.append((g.Name, why))

    def to3d(x, y, depth):
        return O + u.Multiply(x) + v.Multiply(y) + w.Multiply(depth)

    for d, rows in grps:
        if len(rows) < 2:
            continue
        n = (-d[1], d[0])
        ends = [(gd._head_position([r[3] for r in rows], -1), -1),
                (gd._head_position([r[2] for r in rows], 1), 1)]
        for t_head, sign in ends:
            for kind, off in _offsets(settings, scale):
                t = t_head + sign * off
                on_line = gd._crossing(rows, t)
                if kind == 'overall':
                    if len(on_line) < 3:
                        continue   # with 2 grids the chain already is the overall
                    on_line = [on_line[0], on_line[-1]]
                grids = [r[0] for r in on_line]
                label = u'%s to %s' % (grids[0].Name, grids[-1].Name) if grids else u'-'
                desc = u'grids %s, %s' % (label, kind)
                if len(grids) < 2:
                    continue
                key = frozenset(C.eid(g.Id) for g in grids)
                if key in existing:
                    skipped.append((desc, u'already dimensioned'))
                    continue
                depth = sum(r[4] for r in on_line) / len(on_line)
                s0, s1 = on_line[0][1], on_line[-1][1]
                a = (n[0] * s0 + d[0] * t, n[1] * s0 + d[1] * t)
                b = (n[0] * s1 + d[0] * t, n[1] * s1 + d[1] * t)
                line = DB.Line.CreateBound(to3d(a[0], a[1], depth), to3d(b[0], b[1], depth))
                refs = DB.ReferenceArray()
                for g in grids:
                    refs.Append(DB.Reference(g))
                try:
                    dim = doc.Create.NewDimension(view, line, refs)
                except Exception as ex:
                    skipped.append((desc, u'Revit error: %s' % ex))
                    continue
                existing.add(key)
                C.set_mark(dim, {'tool': 'AutoDim', 'v': 2, 'kind': 'grid', 'gkind': kind,
                                 'd': [d[0], d[1]], 'thead': t_head, 'sign': sign, 't': t,
                                 'scale': scale})
                created.append((desc, dim))
    return created, skipped


def refresh(doc, view, dim, mk, settings):
    """Moves a grid dimension to the distance of the current scale. Returns
    True when it moved."""
    scale = view.Scale or 100
    off = dict(_offsets(settings, scale))[mk['gkind']]
    t_new = mk['thead'] + mk['sign'] * off
    delta = t_new - mk['t']
    if abs(delta) < 1e-6:
        return False
    d = mk['d']
    vec = view.RightDirection.Multiply(d[0] * delta) + view.UpDirection.Multiply(d[1] * delta)
    DB.ElementTransformUtils.MoveElement(doc, dim.Id, vec)
    mk['t'] = t_new
    mk['scale'] = scale
    C.set_mark(dim, mk)
    return True
