import base64
import json
import socket
import subprocess
import sys
import unittest
from http.client import RemoteDisconnected
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import contextmanager

from app.excerpt.config import keygen
from app.excerpt.crypto import MerkleRange, verify_range_proof
from app.excerpt.protocol import crop_transfer
from app.listening.runtime import post_json, running_service, running_verifier
from app.recordings.storage import transaction
from tests.support import RadioCase

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = REPO_ROOT / 'examples' / 'excerpt_day.json'


class ExcerptCase(RadioCase):
    """带发行配置的真实 HTTP 服务；核收站按需另起配置-only 进程内服务。"""

    def setUp(self):
        self.config_tmp = TemporaryDirectory(prefix='radio-excerpt-config-')
        self.addCleanup(self.config_tmp.cleanup)
        self.issuer_config = Path(self.config_tmp.name) / 'issuer.config.json'
        self.verifier_config = Path(self.config_tmp.name) / 'verifier.config.json'
        keygen(self.issuer_config, self.verifier_config)
        super().setUp()

    def start_service(self):
        self.server = running_service(
            self.data_dir,
            checkpoint=self.controls.checkpoint,
            drop_reply=self.controls.drop_reply,
            issuer_config=self.issuer_config,
        )
        self.port = self.server.__enter__()

    def call_port(self, port, route, expected_status=200, **body):
        status, data = post_json(port, route, body)
        self.assertEqual(status, expected_status, (route, body, status, data))
        return data

    @contextmanager
    def verifier_port(self):
        with running_verifier(self.verifier_config) as port:
            yield port

    def excerpt_day(self, open_request_id='excerpt-listen'):
        fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
        sources = {
            label: self.intake(record['title'], base64.b64decode(record['audio_b64']))
            for label, record in fixture['recordings'].items()
        }
        clips = [
            {'source_id': sources[item['recording']], 'start': item['start'], 'end': item['end']}
            for item in fixture['clips']
        ]
        proof = self.call('/proof', clips=clips)
        published = self.call('/publish', programme=fixture['programme'], proof_id=proof['proof_id'])
        receipt = self.open_show(open_request_id, published['revision_id'])
        return {
            'fixture': fixture, 'sources': sources, 'clips': clips,
            'revision_id': published['revision_id'], 'receipt': receipt,
        }

    def issue(self, request_id, session_id, start, end, expected=200):
        return self.call('/excerpt-issue', expected, request_id=request_id,
                          session_id=session_id, start=start, end=end)

    def check(self, port, excerpt_id, start, end, transfer, expected=200):
        return self.call_port(port, '/excerpt-check', expected,
                              excerpt_id=excerpt_id, start=start, end=end, transfer=transfer)

    def db_excerpts(self, session_id):
        with transaction(self.data_dir / 'public.sqlite3', write=False) as db:
            rows = db.execute(
                'SELECT request_id, excerpt_id, start, end FROM excerpt_issues '
                'WHERE session_id = ? ORDER BY rowid', (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]


class MerkleRangeTests(unittest.TestCase):
    def test_random_ranges_and_tamper_rejection(self):
        import random
        rng = random.Random(20261201)
        for n in list(range(1, 40)) + [63, 64, 65, 100, 255, 256, 257, 1000, 4096]:
            data = bytes(rng.randrange(256) for _ in range(n))
            tree = MerkleRange(data)
            for _ in range(25):
                left = rng.randrange(n)
                right = rng.randrange(left + 1, n + 1)
                proof = tree.proof(left, right)
                self.assertTrue(verify_range_proof(
                    tree.root, n, left, right, data[left:right], proof))
                tampered = bytearray(data[left:right])
                tampered[0] ^= 0xFF
                self.assertFalse(verify_range_proof(
                    tree.root, n, left, right, bytes(tampered), proof))
            if n >= 2:
                other = tree.proof(0, 1)
                self.assertFalse(verify_range_proof(
                    tree.root, n, 1, 2, data[1:2], other))

    def test_sample_two_b_positions_have_distinct_proofs(self):
        data = b'ABxyBCD'
        tree = MerkleRange(data)
        self.assertTrue(verify_range_proof(tree.root, 7, 1, 2, b'B', tree.proof(1, 2)))
        self.assertTrue(verify_range_proof(tree.root, 7, 4, 5, b'B', tree.proof(4, 5)))
        # 同一个 B 字节，不能用位置 1 的证明申报位置 4。
        self.assertFalse(verify_range_proof(tree.root, 7, 4, 5, b'B', tree.proof(1, 2)))


class ExcerptIssueTests(ExcerptCase):
    def test_issue_fields_distinct_numbers_and_idempotent_replay(self):
        case = self.excerpt_day()
        sid = case['receipt']['session_id']
        first = self.issue('ex-one', sid, 0, 6)
        second = self.issue('ex-two', sid, 0, 6)
        self.assertEqual(set(first), {'excerpt_id', 'revision_id', 'start', 'end', 'package'})
        self.assertNotEqual(first['excerpt_id'], second['excerpt_id'])
        self.assertEqual(first['revision_id'], case['revision_id'])
        self.assertEqual((first['start'], first['end']), (0, 6))
        self.assertEqual(first['package']['format'], 'radio-excerpt-package/1')
        self.assertEqual(base64.b64decode(first['package']['audio_b64']), b'ABxyBC')
        # 同号同参复领原响应，包括原包。
        self.assertEqual(self.issue('ex-one', sid, 0, 6), first)
        # 同号换参 / 换听程 -> 409。
        self.assertEqual(self.issue('ex-one', sid, 0, 5, 409), {'error': 'request_mismatch'})
        other = self.excerpt_day('excerpt-listen-2')
        self.assertEqual(
            self.issue('ex-one', other['receipt']['session_id'], 0, 6, 409),
            {'error': 'request_mismatch'},
        )
        # 未知听程首签 -> 404。
        self.assertEqual(self.issue('ex-missing', 'unknown-session', 0, 1, 404),
                         {'error': 'unknown_session'})

    def test_invalid_windows_return_400(self):
        case = self.excerpt_day()
        sid = case['receipt']['session_id']
        for start, end in [(1, 1), (0, 0), (-1, 2), (0, 4097), (1, 4097),
                           (0, 8), (3, 2), (False, 1), (1, True), ('0', 1)]:
            with self.subTest(window=(start, end)):
                self.assertEqual(
                    self.issue('bad-' + str((start, end)), sid, start, end, 400),
                    {'error': 'invalid_range'},
                )
        # 无效申请不落账。
        self.assertEqual(self.db_excerpts(sid), [])

    def test_window_may_be_full_session_and_max_4096(self):
        case = self.excerpt_day()
        sid = case['receipt']['session_id']
        full = self.issue('full', sid, 0, 7)
        self.assertEqual(base64.b64decode(full['package']['audio_b64']), b'ABxyBCD')
        # 4096 长度窗的形状校验通过（本听程总长 7，越界仍 400）；
        # 直接构造一个长听程验证上限本身可签。
        long_id = self.intake('long', b'Z' * 5000)
        clips = [{'source_id': long_id, 'start': 0, 'end': 5000}]
        proof = self.call('/proof', clips=clips)
        pub = self.call('/publish', programme='long-show', proof_id=proof['proof_id'])
        receipt = self.open_show('long-listen', pub['revision_id'])
        ok = self.issue('long-ex', receipt['session_id'], 0, 4096)
        self.assertEqual(len(base64.b64decode(ok['package']['audio_b64'])), 4096)
        self.assertEqual(self.issue('long-ex2', receipt['session_id'], 0, 4097, 400),
                         {'error': 'invalid_range'})


class ExcerptCheckTests(ExcerptCase):
    def _sample_transfers(self, case):
        sid = case['receipt']['session_id']
        first = self.issue('ex-one', sid, 0, 6)
        second = self.issue('ex-two', sid, 0, 6)
        return first, second, {
            'b1': crop_transfer(first['package'], 1, 2),
            'b4': crop_transfer(first['package'], 4, 5),
            'bxy': crop_transfer(first['package'], 1, 4),
        }

    def test_offline_check_returns_bytes_and_ordered_provenance(self):
        case = self.excerpt_day()
        first, second, transfers = self._sample_transfers(case)
        a_id, b_id = case['sources']['A'], case['sources']['B']
        with self.verifier_port() as vport:
            r = self.check(vport, first['excerpt_id'], 1, 2, transfers['b1'])
            self.assertEqual(r, {
                'excerpt_id': first['excerpt_id'],
                'revision_id': case['revision_id'],
                'start': 1, 'end': 2,
                'audio_b64': base64.b64encode(b'B').decode(),
                'provenance': [{'source_id': a_id, 'start': 1, 'end': 2}],
            })
            r = self.check(vport, first['excerpt_id'], 4, 5, transfers['b4'])
            self.assertEqual(base64.b64decode(r['audio_b64']), b'B')
            self.assertEqual(r['provenance'], [{'source_id': a_id, 'start': 1, 'end': 2}])
            r = self.check(vport, first['excerpt_id'], 1, 4, transfers['bxy'])
            self.assertEqual(base64.b64decode(r['audio_b64']), b'Bxy')
            self.assertEqual(r['provenance'], [
                {'source_id': a_id, 'start': 1, 'end': 2},
                {'source_id': b_id, 'start': 0, 'end': 2},
            ])
            # 第二张单的同窗裁件各自可核。
            t2 = crop_transfer(second['package'], 1, 2)
            r2 = self.check(vport, second['excerpt_id'], 1, 2, t2)
            self.assertEqual(r2['excerpt_id'], second['excerpt_id'])
            self.assertEqual(base64.b64decode(r2['audio_b64']), b'B')

    def test_borrowed_position_or_sheet_and_tampering_return_422_without_audio(self):
        case = self.excerpt_day()
        first, second, transfers = self._sample_transfers(case)
        with self.verifier_port() as vport:
            # 把位置 1 的 B 转交件申报为位置 4。
            err = self.check(vport, first['excerpt_id'], 4, 5, transfers['b1'], 422)
            self.assertEqual(err, {'error': 'excerpt_verification_failed'})
            self.assertNotIn('audio_b64', err)
            # 借用第二张摘样的号。
            self.assertEqual(
                self.check(vport, second['excerpt_id'], 1, 2, transfers['b1'], 422),
                {'error': 'excerpt_verification_failed'},
            )
            # 改动字节。
            tampered = json.loads(json.dumps(transfers['b1']))
            tampered['audio_b64'] = base64.b64encode(b'C').decode()
            self.assertEqual(
                self.check(vport, first['excerpt_id'], 1, 2, tampered, 422),
                {'error': 'excerpt_verification_failed'},
            )
            # 改动出处。
            tampered = json.loads(json.dumps(transfers['b1']))
            tampered['provenance'][0]['start'] = 0
            self.assertEqual(
                self.check(vport, first['excerpt_id'], 1, 2, tampered, 422),
                {'error': 'excerpt_verification_failed'},
            )
            # 改动核据签名 / Merkle 证明 / 携带的 clips。
            for mutate in ('sig', 'proof', 'clips_digest', 'clips'):
                bad = json.loads(json.dumps(transfers['b1']))
                env = bad['evidence']['envelope']
                if mutate == 'sig':
                    env['sig'] = '0' * 64
                elif mutate == 'proof':
                    bad['evidence']['proof']['l']['k'] = 'hash'
                elif mutate == 'clips_digest':
                    env['clips_digest'] = '0' * 64
                else:
                    bad['evidence']['clips'][0]['start'] = 99
                self.assertEqual(
                    self.check(vport, first['excerpt_id'], 1, 2, bad, 422),
                    {'error': 'excerpt_verification_failed'},
                    msg=mutate,
                )

    def test_outer_format_and_range_errors_return_400(self):
        case = self.excerpt_day()
        first, _, transfers = self._sample_transfers(case)
        with self.verifier_port() as vport:
            for start, end in [(1, 1), (0, 0), (-1, 2), (0, 4097), (True, 2), ('1', 2)]:
                self.assertEqual(
                    self.check(vport, first['excerpt_id'], start, end, transfers['b1'], 400),
                    {'error': 'invalid_range'},
                    msg=(start, end),
                )
            # 越过该单已核实的原签区间 [0,6)。
            self.assertEqual(
                self.check(vport, first['excerpt_id'], 0, 7, transfers['bxy'], 400),
                {'error': 'invalid_range'},
            )
            self.assertEqual(
                self.check(vport, first['excerpt_id'], 6, 7, transfers['bxy'], 400),
                {'error': 'invalid_range'},
            )

    def test_check_station_works_after_issuer_and_databases_removed(self):
        case = self.excerpt_day()
        first, _, transfers = self._sample_transfers(case)
        # 发行服务停机，两份业务库文件删除；核收站只凭预装配置与裁后件办理。
        self.stop_service()
        for name in ('public.sqlite3', 'sources.sqlite3'):
            (self.data_dir / name).unlink(missing_ok=True)
        with self.verifier_port() as vport:
            result = self.check(vport, first['excerpt_id'], 1, 4, transfers['bxy'])
            self.assertEqual(base64.b64decode(result['audio_b64']), b'Bxy')
            self.assertEqual(len(result['provenance']), 2)


class ExcerptClosureTests(ExcerptCase):
    def test_lost_reply_is_still_listed_and_original_package_replays(self):
        case = self.excerpt_day()
        sid = case['receipt']['session_id']
        first = self.issue('ex-one', sid, 0, 6)
        self.controls.drop_once('/excerpt-issue', 'lost')
        with self.assertRaises((RemoteDisconnected, ConnectionError, OSError)):
            self.call('/excerpt-issue', request_id='lost', session_id=sid, start=1, end=2)

        closed = self.call('/close', session_id=sid)
        rows = {row['request_id']: row for row in self.db_excerpts(sid)}
        self.assertEqual(set(rows), {'ex-one', 'lost'})
        handover_excerpts = closed['handover']['excerpts']
        self.assertEqual(handover_excerpts, [
            {'excerpt_id': first['excerpt_id'], 'start': 0, 'end': 6},
            {'excerpt_id': rows['lost']['excerpt_id'], 'start': 1, 'end': 2},
        ])
        # /lookup 查回同一闭听件。
        archived = self.call('/lookup', kind='open', request_id=case['fixture']['open_request_id'])
        self.assertEqual(archived['handover'], closed['handover'])
        # 答复丢失的那一单仍可凭原号同参复领原包。
        replay_lost = self.issue('lost', sid, 1, 2)
        self.assertEqual(replay_lost['excerpt_id'], rows['lost']['excerpt_id'])
        self.assertEqual(replay_lost['package']['audio_b64'],
                         base64.b64encode(b'B').decode())
        self.assertEqual(self.issue('ex-one', sid, 0, 6), first)

        # 重启（重开进程）后闭听清单与原包复领照常。
        self.restart()
        archived_after = self.call('/lookup', kind='open',
                                   request_id=case['fixture']['open_request_id'])
        self.assertEqual(archived_after['handover']['excerpts'], handover_excerpts)
        self.assertEqual(self.issue('ex-one', sid, 0, 6), first)
        # 闭听后新签 -> 409；原闭听件可照常查回。
        self.assertEqual(self.issue('after-close', sid, 0, 1, 409),
                         {'error': 'session_closed'})
        self.assertEqual(self.call('/close', session_id=sid), closed)

    def test_close_first_racing_first_issue_returns_409_and_is_not_listed(self):
        case = self.excerpt_day('race-listen')
        sid = case['receipt']['session_id']
        reached, release = self.controls.pause_once('before_excerpt_commit', 'race-req')
        future = self.pool.submit(
            post_json, self.port, '/excerpt-issue',
            {'request_id': 'race-req', 'session_id': sid, 'start': 0, 'end': 2},
        )
        self.assertTrue(reached.wait(5))
        closed = self.call('/close', session_id=sid)
        release.set()
        status, data = future.result(timeout=5)
        self.assertEqual((status, data), (409, {'error': 'session_closed'}))
        self.assertNotIn('excerpts', closed['handover'])
        self.assertEqual(self.db_excerpts(sid), [])
        self.assertEqual(self.issue('fresh-after-close', sid, 0, 1, 409),
                         {'error': 'session_closed'})
        archived = self.call('/lookup', kind='open', request_id='race-listen')
        self.assertEqual(archived['handover'], closed['handover'])

    def test_ordinary_session_handover_has_no_excerpts_field(self):
        case = self.excerpt_day('plain-listen')
        closed = self.call('/close', session_id=case['receipt']['session_id'])
        self.assertNotIn('excerpts', closed['handover'])
        archived = self.call('/lookup', kind='open', request_id='plain-listen')
        self.assertNotIn('excerpts', archived['handover'])

    def test_full_window_preserves_repeated_clips_order(self):
        case = self.excerpt_day('repeat-listen')
        sid = case['receipt']['session_id']
        issued = self.issue('repeat', sid, 0, 7)
        transfer = crop_transfer(issued['package'], 0, 7)
        with self.verifier_port() as vport:
            result = self.check(vport, issued['excerpt_id'], 0, 7, transfer)
        self.assertEqual(base64.b64decode(result['audio_b64']), b'ABxyBCD')
        self.assertEqual(result['provenance'], case['clips'])


class ExcerptCliTests(unittest.TestCase):
    def test_keygen_and_crop_cli_roundtrip(self):
        with TemporaryDirectory(prefix='radio-excerpt-cli-') as work:
            work = Path(work)
            issuer_cfg = work / 'issuer.json'
            verifier_cfg = work / 'verifier.json'
            proc = subprocess.run(
                [sys.executable, '-B', '-m', 'app.listening.runtime', 'excerpt-keygen',
                 '--issuer-config', str(issuer_cfg), '--verifier-config', str(verifier_cfg)],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(issuer_cfg.exists() and verifier_cfg.exists())
            key = json.loads(issuer_cfg.read_text())['key_b64']
            self.assertEqual(key, json.loads(verifier_cfg.read_text())['key_b64'])

            fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
            # 直接构造一个原包：用协议层签发，避免起 HTTP 服务。
            from app.excerpt.config import load_config_key
            from app.excerpt.protocol import build_package
            key_bytes = load_config_key(issuer_cfg)
            clips = [
                {'source_id': f'src-{c["recording"]}', 'start': c['start'], 'end': c['end']}
                for c in fixture['clips']
            ]
            audio = b'ABxyBCD'[:6]
            package = build_package(
                key=key_bytes, excerpt_id='cli-excerpt', request_id='cli-req',
                revision_id='cli-rev', start=0, end=6, audio=audio, clips=clips,
            )
            proc = subprocess.run(
                [sys.executable, '-B', '-m', 'app.listening.runtime', 'excerpt-crop',
                 '--start', '1', '--end', '4'],
                cwd=REPO_ROOT, input=json.dumps(package),
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            transfer = json.loads(proc.stdout)
            self.assertEqual(base64.b64decode(transfer['audio_b64']), b'Bxy')
            self.assertEqual(transfer['provenance'], [
                {'source_id': 'src-A', 'start': 1, 'end': 2},
                {'source_id': 'src-B', 'start': 0, 'end': 2},
            ])
            # 无效裁窗命令非零退出且不产出转交件。
            bad = subprocess.run(
                [sys.executable, '-B', '-m', 'app.listening.runtime', 'excerpt-crop',
                 '--start', '9', '--end', '10'],
                cwd=REPO_ROOT, input=json.dumps(package),
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout.strip(), '')

    def test_excerpt_station_cli_verifies_with_config_only(self):
        with TemporaryDirectory(prefix='radio-excerpt-station-') as work:
            work = Path(work)
            issuer_cfg = work / 'issuer.json'
            verifier_cfg = work / 'verifier.json'
            keygen(issuer_cfg, verifier_cfg)
            from app.excerpt.config import load_config_key
            from app.excerpt.protocol import build_package, crop_transfer
            key_bytes = load_config_key(issuer_cfg)
            clips = [
                {'source_id': 'src-A', 'start': 0, 'end': 2},
                {'source_id': 'src-B', 'start': 0, 'end': 2},
                {'source_id': 'src-A', 'start': 1, 'end': 4},
            ]
            package = build_package(
                key=key_bytes, excerpt_id='station-ex', request_id='station-req',
                revision_id='station-rev', start=0, end=6, audio=b'ABxyBC', clips=clips,
            )
            transfer = crop_transfer(package, 1, 4)

            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                port = probe.getsockname()[1]
            proc = subprocess.Popen(
                [sys.executable, '-B', '-m', 'app.listening.runtime', 'excerpt-station',
                 '--port', str(port), '--verifier-config', str(verifier_cfg)],
                cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                line = proc.stdout.readline().strip()
                self.assertIn('Excerpt verifier at 127.0.0.1:' + str(port), line)
                status, result = post_json(port, '/excerpt-check', {
                    'excerpt_id': 'station-ex', 'start': 1, 'end': 4, 'transfer': transfer,
                })
                self.assertEqual(status, 200, result)
                self.assertEqual(base64.b64decode(result['audio_b64']), b'Bxy')
                self.assertEqual(result['provenance'], [
                    {'source_id': 'src-A', 'start': 1, 'end': 2},
                    {'source_id': 'src-B', 'start': 0, 'end': 2},
                ])
                status, result = post_json(port, '/excerpt-check', {
                    'excerpt_id': 'station-ex', 'start': 4, 'end': 5,
                    'transfer': crop_transfer(package, 1, 2),
                })
                self.assertEqual(status, 422)
                self.assertNotIn('audio_b64', result)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
                proc.stdout.close()
                proc.stderr.close()


class ExcerptRoutingTests(RadioCase):
    def test_excerpt_routes_absent_without_issuer_config(self):
        case = self.day()
        opened = self.open_show('listen', case['mixed'])
        status, data = post_json(self.port, '/excerpt-issue', {
            'request_id': 'x', 'session_id': opened['session_id'], 'start': 0, 'end': 1,
        })
        self.assertEqual((status, data), (404, {'error': 'unknown_endpoint'}))
        status, data = post_json(self.port, '/excerpt-check', {
            'excerpt_id': 'x', 'start': 0, 'end': 1, 'transfer': {},
        })
        self.assertEqual((status, data), (404, {'error': 'unknown_endpoint'}))


if __name__ == '__main__':
    unittest.main()
