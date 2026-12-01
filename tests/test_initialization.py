from app.listening.runtime import initialize
from tests.support import RadioCase


class InitializationTests(RadioCase):
    def test_repeat_initialization_preserves_user_data(self):
        day = self.day()
        opened = self.open_show('before-replacement', day['mixed'])
        replacement = self.call('/publish', programme='mixed', proof_id=day['solo_proof'])
        self.assertNotEqual(replacement['revision_id'], day['mixed'])
        withdrawn = self.call('/withdraw', request_id='withdraw-a', source_id=day['a'])
        replacement_source = self.intake('A', b'AXYD')
        before_listings = self.call('/catalogue')
        before_receipt = self.call('/lookup', request_id='before-replacement', kind='open')
        before_source = self.call('/source-status', source_id=replacement_source)
        self.stop_service()
        initialize(self.data_dir)
        initialize(self.data_dir)
        self.start_service()
        self.assertEqual(self.call('/catalogue'), before_listings)
        self.assertEqual(self.call('/catalogue', programme='mixed')['item']['revision_id'], replacement['revision_id'])
        self.assertEqual(self.call('/lookup', request_id='before-replacement', kind='open'), before_receipt)
        self.assertEqual(self.call('/lookup', request_id='withdraw-a', kind='withdraw'), withdrawn)
        self.assertEqual(self.call('/source-status', source_id=replacement_source), before_source)
        self.assertFalse(self.payload_present(day['a']))
        self.assertTrue(self.payload_present(replacement_source))
        self.assertEqual(self.read_show(opened, 0, 4), (b'BCEF', 4))
        sample = self.call('/proof', clips=[{'source_id': replacement_source, 'start': 1, 'end': 3}])
        self.assertEqual((sample['audio_b64'], sample['total']), ('WFk=', 2))
