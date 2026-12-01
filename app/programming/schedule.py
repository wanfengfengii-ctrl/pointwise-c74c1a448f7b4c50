def initialize_schedule_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS listings (
            programme TEXT PRIMARY KEY,
            revision_id TEXT NOT NULL UNIQUE REFERENCES revisions(revision_id),
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS listing_changes (
            sequence INTEGER PRIMARY KEY,
            programme TEXT NOT NULL,
            revision_id TEXT NOT NULL REFERENCES revisions(revision_id),
            action TEXT NOT NULL CHECK (action IN ('publish', 'replace', 'disable'))
        )
    ''')


def _record_change(db, programme, revision_id, action):
    db.execute('INSERT INTO listing_changes(programme, revision_id, action) VALUES (?, ?, ?)', (
        programme, revision_id, action,
    ))


def set_current_revision(db, programme, revision_id):
    action = 'publish' if get_current_listing(db, programme) is None else 'replace'
    db.execute('''
        INSERT INTO listings VALUES (?, ?, 1)
        ON CONFLICT(programme) DO UPDATE SET revision_id = excluded.revision_id, enabled = 1
    ''', (programme, revision_id))
    _record_change(db, programme, revision_id, action)


def get_current_listing(db, programme):
    return db.execute('SELECT * FROM listings WHERE programme = ?', (programme,)).fetchone()


def find_current_by_revision(db, revision_id):
    return db.execute('SELECT * FROM listings WHERE revision_id = ?', (revision_id,)).fetchone()


def list_current_listings(db):
    return db.execute('SELECT * FROM listings ORDER BY programme').fetchall()


def disable_current_revisions(db, revision_ids):
    for revision_id in revision_ids:
        listing = find_current_by_revision(db, revision_id)
        if listing is None or not listing['enabled']:
            continue
        db.execute('UPDATE listings SET enabled = 0 WHERE revision_id = ?', (revision_id,))
        _record_change(db, listing['programme'], revision_id, 'disable')
