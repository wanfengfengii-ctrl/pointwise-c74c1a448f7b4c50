def initialize_dependency_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS revision_sources (
            revision_id TEXT NOT NULL REFERENCES revisions(revision_id),
            source_id TEXT NOT NULL,
            PRIMARY KEY (revision_id, source_id)
        )
    ''')
    db.execute('CREATE INDEX IF NOT EXISTS revisions_by_source ON revision_sources(source_id, revision_id)')


def record_revision_sources(db, revision_id, provenance):
    source_ids = sorted({clip['source_id'] for clip in provenance})
    db.executemany('INSERT INTO revision_sources VALUES (?, ?)', ((revision_id, key) for key in source_ids))


def list_revision_sources(db, revision_id):
    rows = db.execute('SELECT source_id FROM revision_sources WHERE revision_id = ? ORDER BY source_id', (revision_id,))
    return [row['source_id'] for row in rows]


def find_revisions_by_source(db, source_id):
    rows = db.execute('SELECT revision_id FROM revision_sources WHERE source_id = ? ORDER BY revision_id', (source_id,))
    return [row['revision_id'] for row in rows]
