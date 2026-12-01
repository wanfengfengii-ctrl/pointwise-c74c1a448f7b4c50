from uuid import uuid4

from app.recordings.storage import BusinessError, insert_source, require_identifier, source_transaction


MAX_RECORDING_BYTES = 65536


def validate_recording(title, audio):
    require_identifier(title, 'invalid_title')
    if not isinstance(audio, bytes) or not 1 <= len(audio) <= MAX_RECORDING_BYTES:
        raise BusinessError(400, 'invalid_audio')


def intake(source, title, audio):
    validate_recording(title, audio)
    source_id = uuid4().hex
    with source_transaction(source) as db:
        insert_source(db, source_id, title, audio)
    return {'source_id': source_id, 'title': title, 'length': len(audio)}
