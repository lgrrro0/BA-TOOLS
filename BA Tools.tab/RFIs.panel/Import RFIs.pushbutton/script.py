# -*- coding: utf-8 -*-
"""Loads the RFI log exported from Procore (RFIs tool > Export > CSV) into the model.

New RFIs are added as Unreviewed. RFIs already in the model get their Procore data
refreshed with every change in the export (the team's status, priority and notes are
never touched); a summary lists each updated RFI and what changed, and the ones with
key changes (status, revision, subject, dates...) are flagged for review in the RFI Board.

Synchronize with central right after importing so the team gets the RFIs."""
__title__ = "Import\nRFIs"
__author__ = "Luis Guerrero"

import os

from pyrevit import forms, script, revit

import rfi_store as rs

doc = revit.doc
cfg = script.get_config()
output = script.get_output()

if doc.IsFamilyDocument or doc.IsReadOnly:
    forms.alert('Open the (editable) project model to import the RFIs.', exitscript=True)

path = forms.pick_file(file_ext='csv', init_dir=cfg.get_option('last_dir', ''),
                       title='Procore RFI export (CSV)')
if not path:
    script.exit()
cfg.last_dir = os.path.dirname(path)
script.save_config()

try:
    rows = rs.parse_csv(path)
except Exception as ex:
    forms.alert('The file could not be read:\n\n%s' % ex, exitscript=True)

existing, dups = rs.load_all(doc)
plan = rs.plan_import(doc, existing, rows)
updated = sorted(plan['changed'], key=lambda c: c[0].number)
MAX_LISTED = 20  # updated RFIs listed in the summary dialog; all of them go to the output window


def fields(changes):
    return ', '.join(c.split(':')[0] for c in changes)

if not plan['new'] and not plan['changed']:
    msg = 'The model is already up to date with this export (%d RFIs).' % plan['unchanged']
    if plan['blocked']:
        msg += '\n\n%d RFIs changed in Procore but cannot be updated now (see below).' % len(plan['blocked'])
    forms.alert(msg)
else:
    msg = ('%d RFIs in the export.\n\n'
           'New: %d\nUpdated in Procore: %d\nUnchanged: %d'
           % (len(rows), len(plan['new']), len(plan['changed']), plan['unchanged']))
    if plan['blocked']:
        msg += '\nSkipped (not editable now): %d' % len(plan['blocked'])
    if not forms.alert(msg + '\n\nImport?', yes=True, no=True):
        script.exit()
    with revit.Transaction('Import RFIs from Procore'):
        rs.apply_import(doc, plan, rs.username(doc))

    output.print_md('## Import RFIs · %s' % os.path.basename(path))
    output.print_md('**%d** new · **%d** updated in Procore · **%d** unchanged'
                    % (len(plan['new']), len(plan['changed']), plan['unchanged']))
    if updated:
        output.print_md('### Updated with the Procore data')
        output.print_table([(r.number, r.procore['subject'], '<br>'.join(ch), 'Yes' if flag else '')
                            for r, _, ch, flag in updated],
                           columns=['RFI', 'Subject', 'Changes', 'Flagged for review'])
    output.print_md('**Synchronize with central** so the team gets these RFIs.')

    done = 'Import finished.\n\nNew RFIs: %d' % len(plan['new'])
    if updated:
        done += '\nUpdated RFIs: %d\n\n' % len(updated)
        done += '\n'.join('RFI %d - %s' % (r.number, fields(ch)) for r, _, ch, _ in updated[:MAX_LISTED])
        if len(updated) > MAX_LISTED:
            done += '\n... and %d more' % (len(updated) - MAX_LISTED)
        done += '\n\nThe output window lists every change.'
    forms.alert(done + '\n\nSynchronize with central so the team gets the changes.')

if plan['blocked']:
    output.print_md('### Skipped - import again later')
    output.print_table([(n, reason) for n, reason in plan['blocked']], columns=['RFI', 'Reason'])
if dups:
    output.print_md('### Duplicated RFIs in the model')
    output.print_md('These RFIs were imported twice (two users importing before synchronizing). '
                    'The oldest copy is the one in use: %s'
                    % ', '.join(str(n) for n in sorted(set(d.number for d in dups))))
