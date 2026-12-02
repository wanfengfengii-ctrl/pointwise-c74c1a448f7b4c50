import argparse
import base64
import json
import sys
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from app.archive.lookup import lookup
from app.archive.provenance import initialize_provenance_schema
from app.archive.receipts import initialize_receipt_schema
from app.archive.shift_log import initialize_shift_schema
from app.editing.proof import initialize_proof_schema, proof
from app.editing.revisions import initialize_revision_schema
from app.excerpt.config import ConfigError, keygen as excerpt_keygen, load_config_key
from app.excerpt.protocol import CropError, crop_transfer, verify_transfer
from app.excerpt.store import initialize_excerpt_schema, issue_excerpt
from app.listening.admission import open_listening
from app.listening.closing import close_listening
from app.listening.delivery import read_range
from app.listening.http import decode_audio, make_handler
from app.listening.sessions import initialize_session_schema
from app.programming.catalogue import catalogue
from app.programming.dependencies import initialize_dependency_schema
from app.programming.publication import publish
from app.programming.schedule import initialize_schedule_schema
from app.recordings.clearance import initialize_clearance_schema
from app.recordings.intake import intake
from app.recordings.storage import initialize_source_schema, source_status, source_transaction, transaction
from app.recordings.withdrawals import initialize_withdrawal_schema, withdraw


def initialize(data_dir):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    public = data_dir / 'public.sqlite3'
    source = data_dir / 'sources.sqlite3'
    with source_transaction(source) as db:
        initialize_source_schema(db)
        initialize_clearance_schema(db)
        initialize_withdrawal_schema(db)
    with transaction(public) as db:
        initialize_proof_schema(db)
        initialize_revision_schema(db)
        initialize_schedule_schema(db)
        initialize_dependency_schema(db)
        initialize_session_schema(db)
        initialize_receipt_schema(db)
        initialize_provenance_schema(db)
        initialize_shift_schema(db)
        initialize_excerpt_schema(db)
    return public, source


class _StationServer(ThreadingHTTPServer):
    daemon_threads = False


def _continue(*args):
    return False


def build_service(data_dir, port=0, *, checkpoint=None, drop_reply=None,
                  issuer_config=None):
    public, source = initialize(data_dir)
    checkpoint = checkpoint if checkpoint is not None else _continue
    drop_reply = drop_reply if drop_reply is not None else _continue
    actions = {
        '/intake': lambda title, audio_b64: intake(source, title, decode_audio(audio_b64)),
        '/proof': lambda clips: proof(public, source, clips),
        '/publish': lambda programme, proof_id: publish(public, source, programme, proof_id),
        '/catalogue': lambda programme=None: catalogue(public, source, programme),
        '/open': lambda request_id, revision_id: open_listening(public, source, request_id, revision_id, checkpoint),
        '/range': lambda session_id, start, end: read_range(public, source, session_id, start, end),
        '/close': lambda session_id: close_listening(public, session_id),
        '/withdraw': lambda request_id, source_id: withdraw(public, source, request_id, source_id, checkpoint),
        '/lookup': lambda request_id, kind=None: lookup(public, source, request_id, kind),
        '/source-status': lambda source_id: source_status(source, source_id),
    }
    if issuer_config is not None:
        signing_key = load_config_key(issuer_config)
        actions['/excerpt-issue'] = lambda request_id, session_id, start, end: issue_excerpt(
            public, source, signing_key, request_id, session_id, start, end, checkpoint,
        )
        actions['/excerpt-check'] = lambda excerpt_id, start, end, transfer: verify_transfer(
            signing_key, excerpt_id, start, end, transfer,
        )
    return _StationServer(('127.0.0.1', port), make_handler(actions, drop_reply))


def build_verifier_service(verifier_config, port=0):
    """核收站：配置唯一依赖，不打开任何业务库或数据目录。"""
    verifier_key = load_config_key(verifier_config)
    actions = {
        '/excerpt-check': lambda excerpt_id, start, end, transfer: verify_transfer(
            verifier_key, excerpt_id, start, end, transfer,
        ),
    }
    return _StationServer(('127.0.0.1', port), make_handler(actions, _continue))


@contextmanager
def running_verifier(verifier_config, **options):
    with build_verifier_service(verifier_config, **options) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.025})
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def running_service(data_dir, **options):
    with build_service(data_dir, **options) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.025})
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


def post_json(port, route, body):
    client = HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        client.request('POST', route, json.dumps(body).encode('utf-8'), {'Content-Type': 'application/json'})
        with client.getresponse() as response:
            return response.status, json.load(response)
    finally:
        client.close()


def _demo(fixture_path):
    fixture = json.loads(Path(fixture_path).read_text(encoding='utf-8'))
    with TemporaryDirectory(prefix='radio-demo-') as data_dir:
        with running_service(data_dir) as port:
            def call(route, expected_status=200, **body):
                status, result = post_json(port, route, body)
                if status != expected_status:
                    raise RuntimeError(f'{route} returned {status}: {result}')
                return result

            originals = {key: call('/intake', **record) for key, record in fixture['recordings'].items()}
            clips = [
                {'source_id': originals[clip['recording']]['source_id'], 'start': clip['start'], 'end': clip['end']}
                for clip in fixture['clips']
            ]
            sample = call('/proof', clips=clips)
            mixed = call('/publish', programme=fixture['programme'], proof_id=sample['proof_id'])
            control_proof = call('/proof', clips=[clips[1]])
            control = call('/publish', programme=fixture['independent_programme'], proof_id=control_proof['proof_id'])
            listed = call('/catalogue')['items']
            opened = call('/open', request_id='early', revision_id=mixed['revision_id'])['receipt']
            origin = originals['A']['source_id']
            cleared = call('/withdraw', request_id='remove-A', source_id=origin)['receipt']
            replacement = call('/intake', **fixture['replacement'])
            source_present = call('/source-status', source_id=origin)['payload_present']
            late = call('/open', 409, request_id='late', revision_id=mixed['revision_id'])
            late_lookup = call('/lookup', kind='open', request_id='late')
            available = call('/open', request_id='other', revision_id=control['revision_id'])['receipt']

        with running_service(data_dir) as port:
            replayed = call('/open', request_id='early', revision_id=mixed['revision_id'])['receipt']
            chunks = [call('/range', session_id=replayed['session_id'], start=lo, end=hi) for lo, hi in [(2, 4), (0, 2)]]
            closed = call('/close', session_id=replayed['session_id'])['handover']
            archived = call('/lookup', kind='open', request_id='early')
            archived_clearance = call('/lookup', kind='withdraw', request_id='remove-A')

    actual = {
        'proof': decode_audio(sample['audio_b64']).decode('ascii'),
        'ranges': [decode_audio(chunk['audio_b64']).decode('ascii') for chunk in chunks],
        'totals': [chunk['total'] for chunk in chunks],
        'source_present': source_present,
    }
    expected = {'proof': 'BCEF', 'ranges': ['EF', 'BC'], 'totals': [4, 4], 'source_present': False}
    downstream = {
        'listed_before': sorted(item['programme'] for item in listed),
        'same_open_receipt': replayed == opened == archived['receipt'],
        'same_withdraw_receipt': cleared == archived_clearance['receipt'] and cleared['cleared'],
        'same_provenance': sample['provenance'] == clips == archived['provenance'] == closed['provenance'],
        'new_source_id': replacement['source_id'] != origin,
        'late_rejected': bool(late.get('error')) and late_lookup['status'] == 'rejected' and 'receipt' not in late_lookup,
        'other_available': available['revision_id'] == control['revision_id'] and available['total'] == 2,
    }
    downstream_expected = {'listed_before': sorted([fixture['programme'], fixture['independent_programme']])} | dict.fromkeys([
        'same_open_receipt', 'same_withdraw_receipt', 'same_provenance', 'new_source_id', 'late_rejected', 'other_available',
    ], True)
    if actual != expected or downstream != downstream_expected:
        raise RuntimeError(f'day sample mismatch: {actual!r}, {downstream!r}')
    print('POINTWISE_SCENARIO ' + json.dumps({
        'case_id': 'v8',
        'input': {'recordings': fixture['recordings'], 'clips': fixture['clips'], 'replacement': fixture['replacement'], 'ranges': [[2, 4], [0, 2]]},
        'expected': expected, 'actual': actual,
        'downstream_expected': downstream_expected, 'downstream_actual': downstream,
        'code_paths': ['app/editing/assembly.py', 'app/listening/admission.py', 'app/listening/entitlement.py', 'app/recordings/withdrawals.py', 'app/archive/lookup.py'],
        'oracle': 'ABCD[1:3] is BC and DEFG[1:3] is EF. Compare the returned ranges with those literal bytes and match original receipt and provenance against the archived results.',
    }, ensure_ascii=False, sort_keys=True))


def _run_excerpt_crop(args):
    try:
        package = json.loads(sys.stdin.read())
        transfer = crop_transfer(package, args.start, args.end)
    except (CropError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        print(f'excerpt-crop: {exc}', file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError) as exc:
        print(f'excerpt-crop: malformed package: {exc}', file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(transfer, ensure_ascii=False, separators=(',', ':')))
    sys.stdout.write('\n')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='Community radio listening service')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('init', 'serve'):
        command = commands.add_parser(name)
        command.add_argument('--data-dir', type=Path, required=True)
        if name == 'serve':
            command.add_argument('--port', type=int, default=8080)
            command.add_argument('--issuer-config', type=Path, default=None,
                                  help='发行配置（含摘样签名密钥）；提供后挂载 /excerpt-issue')
    demo = commands.add_parser('demo')
    demo.add_argument('--fixture', type=Path, default=Path('examples/day.json'))

    keygen = commands.add_parser('excerpt-keygen',
                                 help='生成共享密钥的发行配置与核收配置')
    keygen.add_argument('--issuer-config', type=Path, required=True)
    keygen.add_argument('--verifier-config', type=Path, required=True)

    crop = commands.add_parser('excerpt-crop',
                               help='把 /excerpt-issue 的 package 裁成转交件')
    crop.add_argument('--start', type=int, required=True)
    crop.add_argument('--end', type=int, required=True)

    station = commands.add_parser('excerpt-station',
                                  help='仅凭核收配置运行 /excerpt-check 核收站')
    station.add_argument('--port', type=int, default=8090)
    station.add_argument('--verifier-config', type=Path, required=True)

    args = parser.parse_args(argv)
    if args.command == 'init':
        initialize(args.data_dir)
        return 0
    if args.command == 'demo':
        _demo(args.fixture)
        return 0
    if args.command == 'excerpt-keygen':
        try:
            issuer_path, verifier_path = excerpt_keygen(
                args.issuer_config, args.verifier_config,
            )
        except OSError as exc:
            print(f'excerpt-keygen: {exc}', file=sys.stderr)
            return 1
        print(f'issuer config: {issuer_path}')
        print(f'verifier config: {verifier_path}')
        return 0
    if args.command == 'excerpt-crop':
        return _run_excerpt_crop(args)
    if args.command == 'excerpt-station':
        try:
            server = build_verifier_service(args.verifier_config, args.port)
        except ConfigError as exc:
            print(f'excerpt-station: {exc}', file=sys.stderr)
            return 1
        print(f'Excerpt verifier at 127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    # serve
    try:
        server_cm = build_service(args.data_dir, args.port, issuer_config=args.issuer_config)
    except ConfigError as exc:
        print(f'serve: {exc}', file=sys.stderr)
        return 1
    with server_cm as server:
        print(f'Listening at 127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
