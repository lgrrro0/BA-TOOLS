# -*- coding: utf-8 -*-
"""Exports schedules of the open projects to CSV and/or Excel (XLSX), in bulk.

1. Choose the projects (only asked when more than one project is open)
2. Choose the schedules (all are checked by default)
3. Choose the formats: CSV, XLSX or both
4. Choose the destination folder

Result: <folder>/<project>/<schedule>.csv and <schedule>.xlsx. Values come
from Revit's own schedule export, so hidden fields, sorting, grouping, totals
and units match the schedule view. Existing files with the same name are
overwritten."""
__title__ = "Export\nSchedules"
__author__ = "Luis Guerrero"

import os

from pyrevit import revit, forms, script

import schedule_export as se

FORMATS = [(u'CSV', 'csv'), (u'Excel (XLSX)', 'xlsx')]

output = script.get_output()
config = script.get_config()


class Choice(object):
    """List item with a display name and the object behind it."""

    def __init__(self, name, value):
        self.name = name
        self.value = value


def project_title(doc):
    t = doc.Title
    return t[:-4] if t.lower().endswith('.rvt') else t


# 1. Projects -------------------------------------------------------------------
active = revit.doc
docs = [d for d in __revit__.Application.Documents if not d.IsFamilyDocument and not d.IsLinked]
if not docs:
    forms.alert('Open a project first.', exitscript=True)
if len(docs) > 1:
    items = [forms.TemplateListItem(Choice(project_title(d), d), checked=d.Equals(active), name_attr='name')
             for d in docs]
    picked = forms.SelectFromList.show(items, title='Projects to export', multiselect=True,
                                       button_name='Next', width=500)
    if not picked:
        script.exit()
    docs = [c.value for c in picked]

# 2. Schedules ------------------------------------------------------------------
multi = len(docs) > 1
items = []
for d in docs:
    for s in se.list_schedules(d):
        label = u'%s  ·  %s' % (project_title(d), s.Name) if multi else s.Name
        items.append(forms.TemplateListItem(Choice(label, (d, s)), checked=True, name_attr='name'))
if not items:
    forms.alert('The selected project(s) have no schedules to export.', exitscript=True)
picked = forms.SelectFromList.show(items, title='Schedules to export (%d)' % len(items), multiselect=True,
                                   button_name='Next', width=650, height=600)
if not picked:
    script.exit()
jobs = [c.value for c in picked]

# 3. Formats (remembers the last choice) ----------------------------------------
try:
    last = config.get_option('formats', ['csv', 'xlsx']) or ['csv', 'xlsx']
except Exception:
    last = ['csv', 'xlsx']
picked = forms.SelectFromList.show(
    [forms.TemplateListItem(Choice(label, key), checked=(key in last), name_attr='name') for label, key in FORMATS],
    title='Export formats', multiselect=True, button_name='Next', width=350, height=250)
if not picked:
    script.exit()
formats = [c.value for c in picked]
try:
    config.formats = formats
    script.save_config()
except Exception:
    pass  # remembering the choice is optional

# 4. Folder ---------------------------------------------------------------------
folder = forms.pick_folder(title='Folder to save the schedules')
if not folder:
    script.exit()

# 5. Export ---------------------------------------------------------------------
project_dirs, used_names = {}, {}
taken_dirs = set()
results, errors = [], []
with forms.ProgressBar(title='Exporting schedules ({value} of {max_value})', cancellable=True) as pb:
    for i, (doc, sched) in enumerate(jobs):
        if pb.cancelled:
            break
        key = doc.PathName or project_title(doc)
        if key not in project_dirs:
            sub = se.safe_filename(project_title(doc), taken_dirs)
            project_dirs[key] = os.path.join(folder, sub)
            used_names[key] = set()
            if not os.path.isdir(project_dirs[key]):
                os.makedirs(project_dirs[key])
        base = se.safe_filename(sched.Name, used_names[key])
        try:
            n, paths = se.export_schedule(sched, project_dirs[key], base, formats)
            results.append((project_title(doc), sched.Name, n, u', '.join(os.path.basename(p) for p in paths)))
        except Exception as ex:
            errors.append((project_title(doc), sched.Name, str(ex)))
        pb.update_progress(i + 1, len(jobs))

# 6. Report ---------------------------------------------------------------------
cancelled = len(results) + len(errors) < len(jobs)
output.print_md(u'## Export schedules')
output.print_md(u'Exported **%d** of %d schedules · formats: %s%s' % (
    len(results), len(jobs), u', '.join(f.upper() for f in formats),
    u' · **cancelled**' if cancelled else u''))
if errors:
    output.print_md(u'### Errors')
    output.print_md(u'A file open in Excel cannot be overwritten: close it and export again.')
    output.print_table(errors, columns=['Project', 'Schedule', 'Error'])
if results:
    output.print_table(results, columns=['Project', 'Schedule', 'Rows', 'Files'])
output.print_md(u'Folder: `%s`' % folder)
if results:
    os.startfile(folder if len(project_dirs) != 1 else list(project_dirs.values())[0])
