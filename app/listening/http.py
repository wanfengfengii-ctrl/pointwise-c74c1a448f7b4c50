import base64
import binascii
import inspect
import json
from http.server import BaseHTTPRequestHandler

from app.recordings.storage import BusinessError


MAX_JSON_BYTES = 1024 * 1024


def decode_audio(value):
    if not isinstance(value, str):
        raise BusinessError(400, 'invalid_audio')
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise BusinessError(400, 'invalid_audio') from exc


def _encode_bytes(value):
    if isinstance(value, bytes):
        return base64.b64encode(value).decode('ascii')
    raise TypeError(f'unsupported response type {type(value).__name__}')


class RequestHandler(BaseHTTPRequestHandler):
    def _body(self):
        if self.headers.get_content_type() != 'application/json':
            raise BusinessError(400, 'invalid_content_type')
        try:
            length = int(self.headers.get('Content-Length', ''))
        except ValueError as exc:
            raise BusinessError(400, 'invalid_content_length') from exc
        if not 0 < length <= MAX_JSON_BYTES:
            raise BusinessError(400, 'invalid_content_length')
        try:
            body = json.loads(self.rfile.read(length).decode('utf-8'))
        except (ValueError, RecursionError) as exc:
            raise BusinessError(400, 'invalid_json') from exc
        if not isinstance(body, dict):
            raise BusinessError(400, 'invalid_request')
        return body

    def _send(self, status, data):
        encoded = json.dumps(data, default=_encode_bytes, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self):
        action = self.actions.get(self.path)
        if action is None:
            self._send(404, {'error': 'unknown_endpoint'})
            return
        try:
            body = self._body()
            try:
                inspect.signature(action).bind(**body)
            except TypeError as exc:
                raise BusinessError(400, 'invalid_request') from exc
            result = action(**body)
        except BusinessError as exc:
            self._send(exc.status, {'error': exc.code})
            return
        status, data = result if isinstance(result, tuple) else (200, result)
        if self.drop_reply(self.path, body, status, data):
            self.close_connection = True
            return
        self._send(status, data)

    def log_message(self, format, *args):
        pass


def make_handler(actions, drop_reply):
    class StationHandler(RequestHandler):
        pass

    StationHandler.actions = dict(actions)
    StationHandler.drop_reply = staticmethod(drop_reply)
    return StationHandler
