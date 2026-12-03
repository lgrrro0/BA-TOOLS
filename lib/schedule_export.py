# -*- coding: utf-8 -*-
"""Schedules -> CSV / XLSX: helpers for the Export Schedules button.

Each schedule is exported with Revit's own schedule export (the same as
File > Export > Reports > Schedule), so hidden fields, sorting, grouping,
totals and unit formatting come out exactly as in the schedule view. That
temporary text file is then rewritten as:

    <folder>/<project>/<schedule>.csv    UTF-8 with BOM (Excel opens accents fine)
    <folder>/<project>/<schedule>.xlsx   one sheet, bold header, frozen first row

The Revit-dependent part is kept in export_schedule(); the file writers work
on plain lists of rows so they can be tested outside Revit.
"""
import codecs
import io
import os
import shutil
import tempfile

_INVALID_FILE_CHARS = '<>:"/\\|?*'
_INVALID_SHEET_CHARS = '[]:*?/\\'


# ---------------------- names -----------------------------------------------

def safe_filename(name, existing=None):
    """Name usable as a Windows file/folder name; adds ' (2)', ' (3)'... if it
    is already in `existing` (a set, compared case-insensitively, updated)."""
    clean = u''.join(u'_' if (c in _INVALID_FILE_CHARS or ord(c) < 32) else c for c in name)
    clean = clean.strip().rstrip(u'.') or u'Schedule'
    if existing is None:
        return clean
    candidate, n = clean, 2
    while candidate.lower() in existing:
        candidate = u'%s (%d)' % (clean, n)
        n += 1
    existing.add(candidate.lower())
    return candidate


def safe_sheet_name(name):
    """Excel sheet names: max 31 characters, none of []:*?/\\ ."""
    clean = u''.join(u'_' if c in _INVALID_SHEET_CHARS else c for c in name).strip(u"' ")
    return (clean or u'Schedule')[:31]


# ---------------------- reading Revit's export ------------------------------

def _decode(raw):
    """Revit writes the export as UTF-16 or ANSI depending on version: detect it."""
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        return raw.decode('utf-16')
    if raw.startswith(codecs.BOM_UTF8):
        return raw[3:].decode('utf-8')
    if len(raw) > 1 and raw[1:2] == b'\x00':
        return raw.decode('utf-16-le')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('cp1252')


def read_delimited(path, delimiter=u'\t'):
    """Rows (lists of unicode) from a text file exported by Revit."""
    with io.open(path, 'rb') as f:
        text = _decode(f.read())
    text = text.replace(u'\r\n', u'\n').replace(u'\r', u'\n')
    rows = []
    for line in _split_records(text):
        rows.append(_split_fields(line, delimiter))
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()
    return rows


def _split_records(text):
    """Splits on newlines that are not inside double quotes."""
    out, cur, quoted = [], [], False
    for ch in text:
        if ch == u'"':
            quoted = not quoted
        if ch == u'\n' and not quoted:
            out.append(u''.join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        out.append(u''.join(cur))
    return out


def _split_fields(line, delimiter):
    """Plain string parsing (the csv module is byte-based in IronPython 2)."""
    fields, cur, quoted, i = [], [], False, 0
    while i < len(line):
        ch = line[i]
        if quoted:
            if ch == u'"':
                if line[i + 1:i + 2] == u'"':
                    cur.append(u'"')
                    i += 1
                else:
                    quoted = False
            else:
                cur.append(ch)
        elif ch == u'"':
            quoted = True
        elif ch == delimiter:
            fields.append(u''.join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    fields.append(u''.join(cur))
    return fields


# ---------------------- writers ---------------------------------------------

def write_csv(rows, path):
    """Comma separated, every cell quoted, UTF-8 with BOM, CRLF line ends."""
    lines = []
    for r in rows:
        lines.append(u','.join(u'"%s"' % (c or u'').replace(u'"', u'""') for c in r))
    # one write with a single BOM: IronPython's utf-8-sig writes a BOM on every write()
    with io.open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(u'﻿' + u'\r\n'.join(lines) + u'\r\n')


def _as_number(text):
    """'12' -> 12, '-3.5' -> -3.5; None for text, units, codes with leading
    zeros ('007') or thousands separators, so those stay as written."""
    t = (text or u'').strip()
    if not t or t != text.strip() or u',' in t:
        return None
    body = t[1:] if t[:1] == u'-' else t
    if not body or not all(c.isdigit() or c == u'.' for c in body) or body.count(u'.') > 1:
        return None
    if body[:1] == u'.' or body[-1:] == u'.':
        return None
    if len(body) > 1 and body[0] == u'0' and body[1] != u'.':
        return None
    if len(body.replace(u'.', u'')) > 15:
        return None   # beyond Excel's precision: keep the text (long IDs)
    try:
        return float(t)
    except ValueError:
        return None


def write_xlsx(rows, path, sheet_name, header_rows=1):
    """One sheet with the rows; plain numbers become numeric cells, the first
    header_rows rows are bold and frozen, columns sized to their content."""
    import xlsxwriter

    wb = xlsxwriter.Workbook(path, {'strings_to_numbers': False, 'strings_to_formulas': False,
                                    'strings_to_urls': False})
    try:
        ws = wb.add_worksheet(safe_sheet_name(sheet_name))
        bold = wb.add_format({'bold': True, 'bg_color': '#D9E1F2', 'border': 1})
        widths = {}
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                val = val or u''
                if r < header_rows:
                    ws.write_string(r, c, val, bold)
                else:
                    num = _as_number(val)
                    if num is None:
                        ws.write_string(r, c, val)
                    else:
                        ws.write_number(r, c, num)
                longest = max(len(p) for p in val.split(u'\n')) if val else 0
                widths[c] = max(widths.get(c, 0), longest)
        for c, w in widths.items():
            ws.set_column(c, c, min(max(w + 2, 8), 60))
        if rows and header_rows:
            ws.freeze_panes(header_rows, 0)
    finally:
        wb.close()


# ---------------------- Revit ------------------------------------------------

def list_schedules(doc):
    """Exportable schedules of a document, sorted by name: no templates, no
    revision schedules inside title blocks, no internal keynote schedules."""
    import Autodesk.Revit.DB as DB

    out = []
    for s in DB.FilteredElementCollector(doc).OfClass(DB.ViewSchedule):
        try:
            if s.IsTemplate or s.IsTitleblockRevisionSchedule or s.IsInternalKeynoteSchedule:
                continue
        except Exception:
            continue
        out.append(s)
    return sorted(out, key=lambda s: s.Name.lower())


def schedule_rows(schedule):
    """Rows of the schedule as Revit's own export writes them: one header row
    (grouped headers merged into it), group headers/footers/totals and blank
    lines kept, title row left out."""
    import Autodesk.Revit.DB as DB

    tmp = tempfile.mkdtemp(prefix='ba_sched_')
    try:
        opts = DB.ViewScheduleExportOptions()
        opts.FieldDelimiter = '\t'
        opts.TextQualifier = DB.ExportTextQualifier.DoubleQuote
        opts.ColumnHeaders = DB.ExportColumnHeaders.OneRow
        opts.HeadersFootersBlanks = True
        opts.Title = False
        schedule.Export(tmp, 'schedule.txt', opts)
        return read_delimited(os.path.join(tmp, 'schedule.txt'))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def export_schedule(schedule, folder, base_name, formats):
    """Writes <base_name>.csv and/or .xlsx in folder. Returns (rows written
    without the header, [paths])."""
    rows = schedule_rows(schedule)
    try:
        header_rows = 1 if schedule.Definition.ShowHeaders else 0
    except Exception:
        header_rows = 1
    paths = []
    if 'csv' in formats:
        p = os.path.join(folder, base_name + u'.csv')
        write_csv(rows, p)
        paths.append(p)
    if 'xlsx' in formats:
        p = os.path.join(folder, base_name + u'.xlsx')
        write_xlsx(rows, p, schedule.Name, header_rows)
        paths.append(p)
    return max(len(rows) - header_rows, 0), paths
