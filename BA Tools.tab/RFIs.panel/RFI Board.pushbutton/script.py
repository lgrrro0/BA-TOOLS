# -*- coding: utf-8 -*-
"""The team's view of the Procore RFIs stored in the model: discard the ones that do
not affect us, set status, priority and notes, and review the RFIs that
changed in Procore since the last import.

Every change is saved to the model right away and reaches the team when you
synchronize. An RFI being edited by somebody else cannot be changed until they
synchronize; the other RFIs can."""
__title__ = "RFI\nBoard"
__author__ = "Luis Guerrero"

import os

import clr
clr.AddReference('System.Data')
from System import Array, Object, Int32, String
from System.Data import DataTable

from pyrevit import forms, revit

import rfi_store as rs

doc = revit.doc

ACTIVE, ALL = 'Active (hide Not applicable)', 'All'
NO_CONTRACTOR = '(no contractor)'
NO_CHANGE, NONE = '(no change)', '(none)'
UPDATED = 'Updated'
COLS = [('Number', Int32), ('Updated', String), ('Subject', String), ('Internal', String),
        ('Priority', String), ('Rank', Int32), ('Procore', String),
        ('Due', String), ('Ball', String), ('Contractor', String)]


class Board(forms.WPFWindow):
    def __init__(self, rfis):
        forms.WPFWindow.__init__(self, os.path.join(os.path.dirname(__file__), 'RfiBoard.xaml'))
        self.rfis = rfis
        self.user = rs.username(doc)
        self._ready = False
        self.view_cb.ItemsSource = [ACTIVE, ALL] + rs.STATUSES
        self.view_cb.SelectedIndex = 0
        self.procore_cb.ItemsSource = [ALL] + self.values_of('status')
        self.procore_cb.SelectedIndex = 0
        self.contractor_cb.ItemsSource = [ALL] + self.values_of('contractor') + [NO_CONTRACTOR]
        self.contractor_cb.SelectedIndex = 0
        self.status_cb.ItemsSource = [NO_CHANGE] + rs.STATUSES
        self.priority_cb.ItemsSource = [NO_CHANGE] + rs.PRIORITIES + [NONE]
        self._ready = True
        self.refresh()

    def values_of(self, key):
        # Procore mixes spellings ("Llc"/"LLC"): one entry per name, compared without case
        names = {}
        for r in self.rfis.values():
            v = r.procore.get(key, '')
            if v:
                names.setdefault(v.lower(), v)
        return sorted(names.values())

    def passes(self, r):
        p, i = r.procore, r.internal
        view = self.view_cb.SelectedItem
        if view == ACTIVE:
            if i['status'] == rs.NOT_APPLICABLE:
                return False
        elif view != ALL and i['status'] != view:
            return False
        if self.procore_cb.SelectedItem != ALL and p.get('status', '') != self.procore_cb.SelectedItem:
            return False
        contractor = self.contractor_cb.SelectedItem
        if contractor == NO_CONTRACTOR:
            if p.get('contractor'):
                return False
        elif contractor != ALL and p.get('contractor', '').lower() != contractor.lower():
            return False
        if self.updated_chk.IsChecked and not r.data.get('updated'):
            return False
        text = self.search_tb.Text.strip().lower()
        if text:
            hay = u' '.join([str(r.number), p.get('subject', ''), p.get('contractor', ''),
                             p.get('location', ''), i.get('notes', '')]).lower()
            if text not in hay:
                return False
        return True

    def refresh(self, select=()):
        """Rebuild the list with the current filters; select = RFI numbers to reselect."""
        rows = [r for r in self.rfis.values() if self.passes(r)]
        # RFIs updated in Procore first, then by priority, newest first
        rows.sort(key=lambda r: (not r.data.get('updated'),
                                 rs.PRIORITY_RANK.get(r.internal.get('priority', ''), 3), -r.number))
        table = DataTable()
        for name, typ in COLS:
            table.Columns.Add(name, clr.GetClrType(typ))
        for r in rows:
            p, i = r.procore, r.internal
            prio = i.get('priority', '')
            table.Rows.Add(Array[Object]([
                r.number, UPDATED if r.data.get('updated') else '', p.get('subject', ''), i['status'],
                prio, rs.PRIORITY_RANK.get(prio, 3), p.get('status', ''),
                p.get('due', ''), p.get('ball_in_court', ''), p.get('contractor', '')]))
        self._ready = False
        self.grid.ItemsSource = table.DefaultView
        for item in self.grid.Items:
            if item.Row['Number'] in select:
                self.grid.SelectedItems.Add(item)
        self._ready = True
        pending = sum(1 for r in self.rfis.values() if r.data.get('updated'))
        self.count_tb.Text = '%d of %d RFIs' % (len(rows), len(self.rfis))
        if pending:
            self.count_tb.Text += ' - %d updated in Procore' % pending
        self.show_selection()

    def selected(self):
        return [self.rfis[item.Row['Number']] for item in self.grid.SelectedItems]

    def show_selection(self):
        sel = self.selected()
        one = len(sel) == 1
        for b in (self.apply_b, self.na_b, self.reviewed_b):
            b.IsEnabled = bool(sel)
        self.notes_tb.IsEnabled = one
        if one:
            r = sel[0]
            self.sel_tb.Text = u'RFI %d - %s' % (r.number, r.procore.get('subject', ''))
            self.status_cb.SelectedItem = r.internal['status']
            self.priority_cb.SelectedItem = r.internal.get('priority') or NONE
            self.notes_tb.Text = r.internal.get('notes', '')
            self.detail_tb.Text = self.detail(r)
        else:
            self.sel_tb.Text = ('%d RFIs selected' % len(sel)) if sel else 'Select one or more RFIs'
            self.status_cb.SelectedItem = NO_CHANGE
            self.priority_cb.SelectedItem = NO_CHANGE
            self.notes_tb.Text = self.detail_tb.Text = ''

    def detail(self, r):
        p = r.procore
        lines = [u'Procore: %s - revision %s' % (p.get('status', ''), p.get('revision', '') or '0'),
                 u'Initiated %s - due %s%s' % (p.get('initiated', '') or '-', p.get('due', '') or '-',
                                              (u' - closed ' + p['closed']) if p.get('closed') else '')]
        for label, key in (('Ball in court', 'ball_in_court'), ('Responsible contractor', 'contractor'),
                           ('Assigned', 'assigned'), ('RFI manager', 'manager'),
                           ('Received from', 'received_from'), ('Location', 'location'),
                           ('Cost impact', 'cost_impact'), ('Schedule impact', 'schedule_impact'),
                           ('Posted to drawing', 'posted')):
            if p.get(key):
                lines.append(u'%s: %s' % (label, p[key]))
        if r.data.get('changes'):
            lines += ['', 'CHANGED IN PROCORE SINCE LAST REVIEW'] + [u'  ' + c for c in r.data['changes']]
        lines += ['', 'HISTORY']
        for h in reversed(r.data.get('history', [])):
            lines.append(u'%s  %s\n  %s' % (h['date'], h['user'], h['text']))
        return u'\n'.join(lines)

    def write(self, values):
        """Apply {internal key: value} to the selected RFIs and mark them as reviewed."""
        sel = self.selected()
        if not sel:
            return
        numbers = [r.number for r in sel]
        skipped = []
        todo = []
        for r in sel:
            reason = rs.blocked(doc, r.id)
            if reason:
                skipped.append('RFI %d: %s' % (r.number, reason))
            else:
                todo.append(r)
        if todo:
            try:
                with revit.Transaction('Update RFIs'):
                    for r in todo:
                        rs.edit(doc, r, values, self.user)
            except Exception as ex:
                # the records in memory may no longer match the model
                self.rfis = rs.load_all(doc)[0]
                forms.alert('The RFIs could not be saved:\n\n%s' % ex)
        self.refresh(numbers)
        if skipped:
            forms.alert('These RFIs were not changed:\n\n' + '\n'.join(skipped))

    def apply_click(self, sender, args):
        values = {}
        status, priority = self.status_cb.SelectedItem, self.priority_cb.SelectedItem
        if status and status != NO_CHANGE:
            values['status'] = status
        if priority and priority != NO_CHANGE:
            values['priority'] = '' if priority == NONE else priority
        if len(self.selected()) == 1:
            values['notes'] = self.notes_tb.Text.strip()
        self.write(values)

    def not_applicable_click(self, sender, args):
        self.write({'status': rs.NOT_APPLICABLE})

    def reviewed_click(self, sender, args):
        self.write({})

    def filter_changed(self, sender, args):
        if getattr(self, '_ready', False):
            self.refresh([r.number for r in self.selected()])

    def selection_changed(self, sender, args):
        if getattr(self, '_ready', False):
            self.show_selection()

    def close_click(self, sender, args):
        self.Close()


rfis, _ = rs.load_all(doc)
if not rfis:
    forms.alert('This model has no RFIs yet. Use "Import RFIs" to load the Procore export.',
                exitscript=True)
Board(rfis).show_dialog()
