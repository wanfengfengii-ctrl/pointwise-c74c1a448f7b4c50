import json


def initialize_receipt_schema(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS receipts (
            kind TEXT NOT NULL CHECK (kind IN ('open', 'withdraw')),
            request_id TEXT NOT NULL,
            result TEXT NOT NULL,
            PRIMARY KEY (kind, request_id)
        )
    ''')


def store_first_receipt(db, kind, request_id, receipt):
    db.execute('INSERT INTO receipts VALUES (?, ?, ?)', (kind, request_id, json.dumps(receipt)))


def get_first_receipt(db, kind, request_id):
    row = db.execute('SELECT result FROM receipts WHERE kind = ? AND request_id = ?', (kind, request_id)).fetchone()
    return json.loads(row['result']) if row is not None else None
