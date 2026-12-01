from app.recordings.clearance import has_source_hold
from app.recordings.storage import BusinessError, get_source, read_payload


def _cut(db, clip):
    audio = read_payload(db, clip.source_id)
    if audio is None:
        raise BusinessError(409, 'source_unavailable')
    if not 0 <= clip.start < clip.end <= len(audio):
        raise BusinessError(400, 'invalid_clip_range')
    return audio[clip.start:clip.end]


def read_slice(db, clip):
    source = get_source(db, clip.source_id)
    if source is None:
        raise BusinessError(404, 'unknown_source')
    if source['state'] != 'available':
        raise BusinessError(409, 'source_unavailable')
    return _cut(db, clip)


def read_held_slice(db, request_id, clip):
    if not has_source_hold(db, request_id, clip.source_id):
        raise RuntimeError('fixed preview is missing its source hold')
    return _cut(db, clip)
