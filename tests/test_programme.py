from app.recordings.storage import transaction
from tests.support import RadioCase


class ProgrammeTests(RadioCase):
    def test_ordered_preview_and_publish(self):
        day = self.day()
        self.assertEqual(day['proof']['audio_b64'], 'QkNFRg==')
        self.assertEqual(day['proof']['total'], 4)
        self.assertEqual(day['proof']['provenance'], day['clips'])
        expected = [
            {'programme': 'mixed', 'revision_id': day['mixed'], 'total': 4},
            {'programme': 'solo', 'revision_id': day['solo'], 'total': 2},
        ]
        self.assertEqual(self.call('/catalogue')['items'], expected)
        self.assertEqual(self.call('/catalogue', programme='mixed')['item'], expected[0])
        repeated = [day['clips'][0], day['clips'][1], day['clips'][0]]
        proof = self.call('/proof', clips=repeated)
        self.assertEqual((proof['audio_b64'], proof['total'], proof['provenance']), ('QkNFRkJD', 6, repeated))

    def test_invalid_intake_does_not_leave_an_instance(self):
        first_id = self.intake('same', b'ABCD')
        for title, audio in [('same', ''), ('same', '?'), ('', 'QQ=='), ('same', False)]:
            with self.subTest(title=title, audio=audio):
                self.call('/intake', 400, title=title, audio_b64=audio)
        self.call('/intake', 400, title='same')
        with transaction(self.data_dir / 'sources.sqlite3', write=False) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sources').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM source_payloads').fetchone()[0], 1)
        self.assertTrue(self.payload_present(first_id))

    def test_invalid_slice_leaves_catalogue(self):
        day = self.day()
        before = self.call('/catalogue')
        for invalid in [[], [day['clips'][0] | {'end': 5}], [day['clips'][0] | {'start': 3}], [day['clips'][0] | {'start': True}]]:
            with self.subTest(invalid=invalid):
                self.assertEqual(set(self.call('/proof', 400, clips=invalid)), {'error'})
        missing = [day['clips'][0] | {'source_id': 'missing'}, day['clips'][1]]
        self.assertEqual(self.call('/proof', 404, clips=missing), {'error': 'unknown_source'})
        with transaction(self.data_dir / 'public.sqlite3', write=False) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM proofs').fetchone()[0], 2)
        self.assertEqual(self.call('/catalogue'), before)
        self.assertEqual(self.call('/catalogue', 404, programme='missing'), {'error': 'unknown_programme'})

    def test_failed_replacement_preserves_current_then_valid_replacement_switches(self):
        day = self.day()
        initial = self.call('/catalogue', programme='mixed')
        self.assertEqual(self.call('/publish', 404, programme='mixed', proof_id='unknown'), {'error': 'unknown_proof'})
        self.restart()
        self.assertEqual(self.call('/catalogue', programme='mixed'), initial)
        replacement = self.call('/publish', programme='mixed', proof_id=day['solo_proof'])
        self.assertNotEqual(replacement['revision_id'], day['mixed'])
        self.assertEqual(replacement['provenance'], day['clips'][1:])
        self.assertEqual(self.call('/catalogue', programme='mixed')['item']['revision_id'], replacement['revision_id'])
        self.assertEqual(self.call('/open', 409, request_id='old', revision_id=day['mixed']), {'error': 'revision_unavailable'})
        received = self.open_show('new', replacement['revision_id'])
        self.assertEqual(self.read_show(received, 0, 2), (b'EF', 2))
