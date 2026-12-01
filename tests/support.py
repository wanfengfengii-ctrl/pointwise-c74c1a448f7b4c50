import base64
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock

from app.listening.runtime import post_json, running_service
from app.recordings.storage import source_transaction


class Controls:
    def __init__(self):
        self.lock = Lock()
        self.gates = {}
        self.events = []
        self.deferred = set()
        self.drops = set()

    def pause_once(self, step, request_id):
        gate = Event(), Event()
        with self.lock:
            self.gates[step, request_id] = gate
            self.events.append(gate[1])
        return gate

    def defer_once(self, step, request_id):
        with self.lock:
            self.deferred.add((step, request_id))

    def drop_once(self, route, request_id):
        with self.lock:
            self.drops.add((route, request_id))

    def checkpoint(self, step, request_id):
        key = step, request_id
        with self.lock:
            gate = self.gates.pop(key, None)
        if gate is not None:
            reached, release = gate
            reached.set()
            if not release.wait(10):
                raise RuntimeError(f'timed out at {step}')
        with self.lock:
            if key in self.deferred:
                self.deferred.remove(key)
                return True
        return False

    def drop_reply(self, route, body, status, data):
        key = route, body.get('request_id')
        with self.lock:
            if status == 200 and key in self.drops:
                self.drops.remove(key)
                return True
        return False

    def release_all(self):
        with self.lock:
            for event in self.events:
                event.set()


class RadioCase(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix='radio-test-')
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.controls = Controls()
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.addCleanup(self.pool.shutdown)
        self.server = None
        self.addCleanup(self.stop_service)
        self.addCleanup(self.controls.release_all)
        self.start_service()

    def start_service(self):
        self.server = running_service(self.data_dir, checkpoint=self.controls.checkpoint, drop_reply=self.controls.drop_reply)
        self.port = self.server.__enter__()

    def stop_service(self):
        if self.server is not None:
            service, self.server = self.server, None
            service.__exit__(None, None, None)

    def restart(self):
        self.stop_service()
        self.start_service()

    def call(self, route, expected_status=200, **body):
        status, data = post_json(self.port, route, body)
        self.assertEqual(status, expected_status, (route, data))
        return data

    def background(self, route, **body):
        return self.pool.submit(post_json, self.port, route, body)

    def intake(self, title, audio):
        result = self.call('/intake', title=title, audio_b64=base64.b64encode(audio).decode('ascii'))
        self.assertEqual(result['length'], len(audio))
        return result['source_id']

    def day(self):
        b = self.intake('B', b'DEFG')
        a = self.intake('A', b'ABCD')
        clips = [{'source_id': source_id, 'start': 1, 'end': 3} for source_id in (a, b)]
        sample = self.call('/proof', clips=clips)
        mixed = self.call('/publish', programme='mixed', proof_id=sample['proof_id'])
        solo_proof = self.call('/proof', clips=clips[1:])
        solo = self.call('/publish', programme='solo', proof_id=solo_proof['proof_id'])
        return {
            'a': a, 'b': b, 'clips': clips, 'proof': sample, 'mixed': mixed['revision_id'],
            'solo': solo['revision_id'], 'solo_proof': solo_proof['proof_id'],
        }

    def open_show(self, request_id, revision_id):
        return self.call('/open', request_id=request_id, revision_id=revision_id)['receipt']

    def read_show(self, receipt, start, end):
        result = self.call('/range', session_id=receipt['session_id'], start=start, end=end)
        self.assertEqual((result['start'], result['end']), (start, end))
        self.assertEqual(result['session_id'], receipt['session_id'])
        return base64.b64decode(result['audio_b64'], validate=True), result['total']

    def payload_present(self, source_id):
        with source_transaction(self.data_dir / 'sources.sqlite3', write=False) as db:
            return db.execute('SELECT 1 FROM source_payloads WHERE source_id = ?', (source_id,)).fetchone() is not None

    def assert_pending(self, route, **body):
        result = self.call(route, 202, **body)
        self.assertEqual(result, {'status': 'pending', 'request_id': body['request_id']})
