# -*- coding: utf-8 -*-
"""RFI tracker storage.

Procore is the official source of the RFIs. This module keeps a copy of the Procore
RFI log inside the Revit model (one DataStorage element per RFI, so two users editing
different RFIs never collide in a workshared model) plus the team's internal layer:
status, priority, owner, notes and history. Importing a new Procore export refreshes
only the Procore layer and flags the RFIs that changed there.
"""
import csv, io, json, sys, datetime
import clr
from System import Guid, String, Int32
import Autodesk.Revit.DB as DB
from Autodesk.Revit.DB import ExtensibleStorage as ES

# The schema is permanent once it reaches a model: every field of the record lives in
# the Json string so the record can grow without ever needing a new schema.
SCHEMA_GUID = Guid('7c1f3a52-9d4e-4b8a-a6f1-0e5b2d9c4a10')
SCHEMA_NAME = 'BaRfiRecord'

UNREVIEWED = 'Unreviewed'
NOT_APPLICABLE = 'Not applicable'
STATUSES = [UNREVIEWED, NOT_APPLICABLE, 'Waiting for answer', 'Waiting for information',
            'Answered - to incorporate', 'Resolved']
PRIORITIES = ['High', 'Medium', 'Low']
PRIORITY_RANK = {'High': 0, 'Medium': 1, 'Low': 2, '': 3}

# Procore CSV column -> record key
COLUMNS = [
    ('Number', 'number'), ('Revision', 'revision'), ('Subject', 'subject'), ('Status', 'status'),
    ('Responsible Contractor Id', 'contractor'), ('Received From Id', 'received_from'),
    ('Initiated At', 'initiated'), ('RFI Manager', 'manager'), ('Assigned Id', 'assigned'),
    ('Ball In Court', 'ball_in_court'), ('Due Date', 'due'), ('Closed Date', 'closed'),
    ('Location Id', 'location'), ('Schedule Impact', 'schedule_impact'), ('Cost Impact', 'cost_impact'),
    ('RFI Stage', 'stage'), ('Created By', 'created_by'), ('Posted to Drawing?', 'posted'),
    ('Date Posted', 'date_posted'),
]
REQUIRED = ['Number', 'Subject', 'Status']
DATE_KEYS = ['initiated', 'due', 'closed', 'date_posted']
# A change in any of these flags the RFI as "updated in Procore" for the team to review
TRACKED = [('status', 'Status'), ('revision', 'Revision'), ('subject', 'Subject'),
           ('ball_in_court', 'Ball in court'), ('due', 'Due date'), ('closed', 'Closed date'),
           ('posted', 'Posted to drawing')]
TRACKED_KEYS = set(k for k, _ in TRACKED)
# Label of every Procore field in the change reports
LABELS = dict((key, col) for col, key in COLUMNS)
LABELS.update(TRACKED)
MAX_HISTORY = 60


class Rfi(object):
    def __init__(self, element_id, data):
        self.id = element_id
        self.data = data

    @property
    def number(self):
        return self.data['procore']['number']

    @property
    def procore(self):
        return self.data['procore']

    @property
    def internal(self):
        return self.data['internal']


def now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M')


def username(doc):
    return doc.Application.Username or 'unknown'


def _iso(text):
    for fmt in ('%m/%d/%Y', '%m/%d/%y'):
        try:
            return datetime.datetime.strptime(text, fmt).strftime('%Y-%m-%d')
        except ValueError:
            pass
    return text


def _read_rows(path):
    if sys.version_info[0] >= 3:
        with io.open(path, 'r', encoding='utf-8-sig', newline='') as f:
            return list(csv.reader(f))
    with open(path, 'rb') as f:
        data = f.read()
    if data.startswith('\xef\xbb\xbf'):
        data = data[3:]
    return [[c.decode('utf-8') for c in row] for row in csv.reader(data.splitlines(True))]


def parse_csv(path):
    """Procore RFI export -> list of dicts keyed like the 'procore' layer of a record.
    Columns missing from the export (it follows the columns shown in Procore) are skipped."""
    rows = _read_rows(path)
    if not rows:
        raise ValueError('The file is empty.')
    header = [h.strip() for h in rows[0]]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise ValueError('This does not look like a Procore RFI export. Missing columns: %s'
                         % ', '.join(missing))
    index = [(header.index(col), key) for col, key in COLUMNS if col in header]
    # Procore exports every revision of an RFI as its own row: keep the latest one
    out, pos = [], {}
    for row in rows[1:]:
        if not any(c.strip() for c in row):
            continue
        p = dict((key, row[i].strip() if i < len(row) else '') for i, key in index)
        try:
            p['number'] = int(p['number'])
        except ValueError:
            raise ValueError('RFI number is not a whole number: "%s"' % p['number'])
        for k in DATE_KEYS:
            if p.get(k):
                p[k] = _iso(p[k])
        n = p['number']
        if n not in pos:
            pos[n] = len(out)
            out.append(p)
            continue
        new_rev, old_rev = _revision(p), _revision(out[pos[n]])
        if new_rev == old_rev:
            raise ValueError('RFI %d revision %d appears more than once in the file.' % (n, new_rev))
        if new_rev > old_rev:
            out[pos[n]] = p
    return out


def _revision(p):
    try:
        return int(p.get('revision') or 0)
    except ValueError:
        raise ValueError('RFI %d revision is not a whole number: "%s"' % (p['number'], p['revision']))


def get_schema():
    s = ES.Schema.Lookup(SCHEMA_GUID)
    if s is None:
        sb = ES.SchemaBuilder(SCHEMA_GUID)
        sb.SetSchemaName(SCHEMA_NAME)
        sb.SetReadAccessLevel(ES.AccessLevel.Public)
        sb.SetWriteAccessLevel(ES.AccessLevel.Public)
        sb.AddSimpleField('Number', clr.GetClrType(Int32))
        sb.AddSimpleField('Json', clr.GetClrType(String))
        s = sb.Finish()
    return s


def load_all(doc):
    """({number: Rfi}, [duplicate Rfi]). Two users importing before synchronizing can
    create the same RFI twice: the oldest element wins, the others are returned apart."""
    s = ES.Schema.Lookup(SCHEMA_GUID)
    rfis, dups = {}, []
    if s is None:
        return rfis, dups
    found = []
    for e in DB.FilteredElementCollector(doc).OfClass(ES.DataStorage):
        ent = e.GetEntity(s)
        if ent.IsValid():
            found.append(Rfi(e.Id, json.loads(ent.Get[String]('Json'))))
    found.sort(key=lambda r: r.id.Value)
    for r in found:
        if r.number in rfis:
            dups.append(r)
        else:
            rfis[r.number] = r
    return rfis, dups


def save(doc, rfi):
    """Needs an open transaction."""
    ent = ES.Entity(get_schema())
    ent.Set[Int32]('Number', rfi.number)
    # ensure_ascii=False: IronPython 2.7's json fails to escape characters 128-255
    ent.Set[String]('Json', json.dumps(rfi.data, ensure_ascii=False))
    doc.GetElement(rfi.id).SetEntity(ent)


def create(doc, data):
    """Needs an open transaction."""
    ds = ES.DataStorage.Create(doc)
    try:
        ds.Name = 'RFI %04d' % data['procore']['number']
    except Exception:
        pass
    rfi = Rfi(ds.Id, data)
    save(doc, rfi)
    return rfi


def blocked(doc, element_id):
    """Why the element cannot be edited right now in a workshared model, or None."""
    if not doc.IsWorkshared:
        return None
    owner = clr.Reference[String]()
    if DB.WorksharingUtils.GetCheckoutStatus(doc, element_id, owner) == DB.CheckoutStatus.OwnedByOtherUser:
        return 'being edited by %s' % owner.Value
    upd = DB.WorksharingUtils.GetModelUpdatesStatus(doc, element_id)
    if upd in (DB.ModelUpdatesStatus.UpdatedInCentral, DB.ModelUpdatesStatus.DeletedInCentral):
        return 'changed in the central model (Reload Latest first)'
    return None


def _log(rfi, user, text):
    h = rfi.data.setdefault('history', [])
    h.append({'date': now(), 'user': user, 'text': text})
    del h[:-MAX_HISTORY]


def plan_import(doc, existing, rows):
    """Compare a parsed export with the RFIs of the model. Nothing is written.
    Returns {'new': [procore], 'changed': [(rfi, procore, [changes], flag)],
             'unchanged': n, 'blocked': [(number, reason)]}.
    Every changed Procore field is listed; flag is True when one of them is TRACKED."""
    plan = {'new': [], 'changed': [], 'unchanged': 0, 'blocked': []}
    for p in rows:
        rfi = existing.get(p['number'])
        if rfi is None:
            plan['new'].append(p)
            continue
        old = rfi.procore
        if all(old.get(k, '') == v for k, v in p.items()):
            plan['unchanged'] += 1
            continue
        reason = blocked(doc, rfi.id)
        if reason:
            plan['blocked'].append((p['number'], reason))
            continue
        keys = [k for _, k in COLUMNS if k in p and old.get(k, '') != p[k]]
        changes = ['%s: %s -> %s' % (LABELS[k], old.get(k, '') or '-', p[k] or '-') for k in keys]
        plan['changed'].append((rfi, p, changes, any(k in TRACKED_KEYS for k in keys)))
    return plan


def apply_import(doc, plan, user):
    """Writes a plan from plan_import. Needs an open transaction.
    The internal layer of the existing RFIs is never touched."""
    for p in plan['new']:
        data = {'procore': p,
                'internal': {'status': UNREVIEWED, 'priority': '', 'owner': '', 'notes': ''},
                'updated': False, 'changes': [], 'history': []}
        rfi = Rfi(None, data)
        _log(rfi, user, 'Imported from Procore')
        create(doc, data)
    for rfi, p, changes, flag in plan['changed']:
        rfi.procore.update(p)
        if flag:
            rfi.data['updated'] = True
            rfi.data['changes'] = changes
        if changes:
            _log(rfi, user, 'Procore update - ' + '; '.join(changes))
        save(doc, rfi)


def edit(doc, rfi, values, user):
    """Change fields of the internal layer ({key: value}) and mark the RFI as reviewed.
    Needs an open transaction. Returns True when something was written."""
    changed = []
    for k, v in values.items():
        old = rfi.internal.get(k, '')
        if old != v:
            rfi.internal[k] = v
            changed.append('Notes edited' if k == 'notes'
                           else '%s: %s -> %s' % (k.capitalize(), old or '-', v or '-'))
    if not changed and not rfi.data.get('updated'):
        return False
    if rfi.data.get('updated'):
        changed.append('Procore update reviewed')
    rfi.data['updated'] = False
    rfi.data['changes'] = []
    _log(rfi, user, '; '.join(changed))
    save(doc, rfi)
    return True
