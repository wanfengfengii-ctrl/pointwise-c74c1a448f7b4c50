from app.recordings.storage import transaction
from tests.support import RadioCase


class ListeningTests(RadioCase):
    def test_out_of_order_ranges(self):
        day = self.day()
        opened = self.open_show('listen', day['mixed'])
        self.assertEqual(opened['total'], 4)
        self.assertEqual(self.read_show(opened, 2, 4), (b'EF', 4))
        self.assertEqual(self.read_show(opened, 0, 2), (b'BC', 4))
        self.assertEqual(self.read_show(opened, 2, 4), (b'EF', 4))
        self.assertEqual(self.read_show(opened, 1, 3), (b'CE', 4))
        self.assertEqual(self.read_show(opened, 4, 4), (b'', 4))

    def test_invalid_range_preserves_session(self):
        day = self.day()
        opened = self.open_show('listen', day['mixed'])
        for start, end in [(2, 5), (3, 2), (-1, 0), (False, 1)]:
            self.assertEqual(self.call('/range', 400, session_id=opened['session_id'], start=start, end=end), {'error': 'invalid_range'})
        self.assertEqual(self.read_show(opened, 2, 4), (b'EF', 4))
        self.restart()
        self.assertEqual(self.read_show(opened, 2, 4), (b'EF', 4))
        self.assertNotIn('handover', self.call('/lookup', request_id='listen'))

    def test_close_and_reopen_receipt(self):
        day = self.day()
        opened = self.open_show('listen', day['mixed'])
        self.assertEqual(self.call('/close', 404, session_id='unknown'), {'error': 'unknown_session'})
        ended = self.call('/close', session_id=opened['session_id'])
        replacement = self.call('/publish', programme='mixed', proof_id=day['solo_proof'])
        self.assertNotEqual(replacement['revision_id'], opened['revision_id'])
        self.restart()
        archived = self.call('/lookup', kind='open', request_id='listen')
        self.assertEqual(archived['receipt'], opened)
        self.assertEqual(archived['provenance'], day['clips'])
        self.assertEqual(archived['handover'], {
            'session_id': opened['session_id'], 'revision_id': day['mixed'], 'receipt': opened, 'provenance': day['clips'],
        })
        self.assertEqual(self.call('/close', session_id=opened['session_id']), ended)
        self.assertEqual(self.open_show('listen', day['mixed']), opened)
        self.assertEqual(self.call('/range', 409, session_id=opened['session_id'], start=0, end=1), {'error': 'session_closed'})
        with transaction(self.data_dir / 'public.sqlite3', write=False) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM closed_sessions').fetchone()[0], 1)

    def test_concurrent_open_retries_share_a_receipt(self):
        day = self.day()
        reached, release = self.controls.pause_once('after_open_decision', 'shared')
        first = self.background('/open', request_id='shared', revision_id=day['mixed'])
        self.assertTrue(reached.wait(5))
        self.assert_pending('/lookup', request_id='shared', kind='open')
        receipt = self.open_show('shared', day['mixed'])
        release.set()
        self.assertEqual(first.result(timeout=5), (200, {'status': 'opened', 'receipt': receipt}))
        with transaction(self.data_dir / 'public.sqlite3', write=False) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 1)
