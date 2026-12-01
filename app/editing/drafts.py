from dataclasses import dataclass

from app.recordings.storage import BusinessError, require_identifier


MAX_CLIPS = 32


@dataclass(frozen=True)
class Clip:
    source_id: str
    start: int
    end: int

    def as_dict(self):
        return {'source_id': self.source_id, 'start': self.start, 'end': self.end}


def validate_draft(clips):
    if not isinstance(clips, list) or not 1 <= len(clips) <= MAX_CLIPS:
        raise BusinessError(400, 'invalid_draft')
    ordered = []
    for item in clips:
        if not isinstance(item, dict) or item.keys() != {'source_id', 'start', 'end'}:
            raise BusinessError(400, 'invalid_clip')
        source_id = require_identifier(item['source_id'], 'invalid_source_id')
        start = item['start']
        end = item['end']
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise BusinessError(400, 'invalid_clip_range')
        ordered.append(Clip(source_id, start, end))
    return tuple(ordered)
