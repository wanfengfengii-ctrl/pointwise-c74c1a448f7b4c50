"""摘样原包、裁后转交件与核收验回的纯协议逻辑。

坐标一律以节目修订的试听字节计（从零开始，左闭右开）。原出处 clips 是
排播时按提交顺序保存的 `{source_id, start, end}`（原件录音坐标），
每个剪入在试听轴上按其字节长度依次铺排。
"""

import base64
import binascii

from app.excerpt.crypto import (
    MerkleRange, digest_object, sign, verify_range_proof, verify_signature,
)
from app.recordings.storage import BusinessError, require_identifier

PACKAGE_FORMAT = 'radio-excerpt-package/1'
TRANSFER_FORMAT = 'radio-excerpt-transfer/1'
ENVELOPE_FORMAT = 'radio-excerpt-envelope/1'
ENVELOPE_ALG = 'hmac-sha256'
MAX_EXCERPT_BYTES = 4096

# 进入签名的核据字段；sig 之外的这些字段构成被认证的绑定内容。
SIGNED_FIELDS = (
    'format', 'alg', 'excerpt_id', 'revision_id',
    'start', 'end', 'length', 'root', 'clips_digest',
)


class CropError(ValueError):
    """裁窗命令无法从原包裁出合法子段。"""


def b64encode_bytes(value):
    return base64.b64encode(value).decode('ascii')


def b64decode_text(value):
    if not isinstance(value, str):
        raise ValueError('audio_b64 must be a string')
    return base64.b64decode(value, validate=True)


def map_window_provenance(clips, window_start, window_end):
    """把试听轴窗 [window_start, window_end) 映射回有序原录音区间。

    与每个剪入的试听铺排求交，只列交叠部分在原录音上的区间；
    按试听顺序输出，重复剪入各自保留。
    """
    result = []
    offset = 0
    for clip in clips:
        source_start = clip['start']
        source_end = clip['end']
        clip_length = source_end - source_start
        audition_start = offset
        audition_end = offset + clip_length
        overlap_start = max(window_start, audition_start)
        overlap_end = min(window_end, audition_end)
        if overlap_start < overlap_end:
            result.append({
                'source_id': clip['source_id'],
                'start': source_start + (overlap_start - audition_start),
                'end': source_start + (overlap_end - audition_start),
            })
        offset = audition_end
    return result


def build_package(*, key, excerpt_id, request_id, revision_id, start, end,
                  audio, clips):
    """发行台签发一张摘样的原包（含可离线裁窗的全部材料与核据）。"""
    tree = MerkleRange(audio)
    envelope = {
        'format': ENVELOPE_FORMAT,
        'alg': ENVELOPE_ALG,
        'excerpt_id': excerpt_id,
        'revision_id': revision_id,
        'start': start,
        'end': end,
        'length': end - start,
        'root': tree.root,
        'clips_digest': digest_object(clips),
    }
    envelope['sig'] = sign(
        key, {field: envelope[field] for field in SIGNED_FIELDS},
    )
    return {
        'format': PACKAGE_FORMAT,
        'excerpt_id': excerpt_id,
        'request_id': request_id,
        'revision_id': revision_id,
        'start': start,
        'end': end,
        'audio_b64': b64encode_bytes(audio),
        'provenance': clips,
        'envelope': envelope,
    }


def crop_transfer(package, start, end):
    """转交工具：把原包裁成任一非空连续子段，产出可核验转交件。

    不要求密钥或网络；被裁掉的原试听字节不进入转交件。
    """
    if not isinstance(package, dict) or package.get('format') != PACKAGE_FORMAT:
        raise CropError('not an excerpt package')
    if type(start) is not int or type(end) is not int:
        raise CropError('crop coordinates must be integers')
    source_start = package.get('start')
    source_end = package.get('end')
    if type(source_start) is not int or type(source_end) is not int:
        raise CropError('package window coordinates are invalid')
    if not (0 <= start < end and source_start <= start and end <= source_end):
        raise CropError('crop window is empty or outside the signed excerpt window')
    try:
        window_audio = b64decode_text(package.get('audio_b64'))
    except (ValueError, binascii.Error) as exc:
        raise CropError('package audio is not valid base64') from exc
    if len(window_audio) != source_end - source_start:
        raise CropError('package audio length does not match its window')
    clips = package.get('provenance')
    if not isinstance(clips, list) or not clips:
        raise CropError('package provenance is missing')

    crop_audio = window_audio[start - source_start:end - source_start]
    provenance = map_window_provenance(clips, start, end)
    proof = MerkleRange(window_audio).proof(start - source_start, end - source_start)
    envelope = package.get('envelope')
    if not isinstance(envelope, dict):
        raise CropError('package evidence envelope is missing')
    return {
        'audio_b64': b64encode_bytes(crop_audio),
        'provenance': provenance,
        'evidence': {
            'format': TRANSFER_FORMAT,
            'excerpt_id': package.get('excerpt_id'),
            'revision_id': package.get('revision_id'),
            'start': source_start,
            'end': source_end,
            'crop_start': start,
            'crop_end': end,
            'clips': clips,
            'envelope': envelope,
            'proof': proof,
        },
    }


def _verification_failed():
    return BusinessError(422, 'excerpt_verification_failed')


def verify_transfer(key, excerpt_id, start, end, transfer):
    """核收站用预装配置验回摘样。成功返回响应字段 dict；失败抛 BusinessError。

    外层格式/区间问题为 400；错位、串单、字节/出处/核据验不过为 422，
    且 422 响应不携带任何试听字节（由 HTTP 层只回 error 保证）。
    """
    require_identifier(excerpt_id, 'invalid_excerpt_id')
    if type(start) is not int or type(end) is not int:
        raise BusinessError(400, 'invalid_range')
    if not (0 <= start < end) or end - start > MAX_EXCERPT_BYTES:
        raise BusinessError(400, 'invalid_range')
    if not isinstance(transfer, dict):
        raise _verification_failed()

    try:
        evidence = transfer.get('evidence')
        if not isinstance(evidence, dict):
            raise _verification_failed()
        envelope = evidence.get('envelope')
        if not isinstance(envelope, dict):
            raise _verification_failed()

        signed = {field: envelope.get(field) for field in SIGNED_FIELDS}
        signature = envelope.get('sig')
        if not verify_signature(key, signed, signature):
            raise _verification_failed()
        if (envelope.get('format') != ENVELOPE_FORMAT
                or envelope.get('alg') != ENVELOPE_ALG):
            raise _verification_failed()

        env_excerpt_id = envelope.get('excerpt_id')
        revision_id = envelope.get('revision_id')
        signed_start = envelope.get('start')
        signed_end = envelope.get('end')
        signed_length = envelope.get('length')
        root = envelope.get('root')
        clips_digest = envelope.get('clips_digest')
        if (not isinstance(env_excerpt_id, str) or not isinstance(revision_id, str)
                or type(signed_start) is not int or type(signed_end) is not int
                or type(signed_length) is not int or not isinstance(root, str)
                or not isinstance(clips_digest, str)):
            raise _verification_failed()
        if not (0 <= signed_start < signed_end) or signed_length != signed_end - signed_start \
                or signed_length > MAX_EXCERPT_BYTES:
            raise _verification_failed()

        # 串单：申报的摘样号必须与签名核据绑定的摘样号一致。
        if env_excerpt_id != excerpt_id or evidence.get('excerpt_id') != excerpt_id:
            raise _verification_failed()
        if evidence.get('revision_id') != revision_id:
            raise _verification_failed()
        if evidence.get('start') != signed_start or evidence.get('end') != signed_end:
            raise _verification_failed()

        # 区间超出“已核实的原签区间”属于外层区间无效 -> 400。
        if start < signed_start or end > signed_end:
            raise BusinessError(400, 'invalid_range')

        audio_value = transfer.get('audio_b64')
        if not isinstance(audio_value, str):
            raise _verification_failed()
        try:
            crop_audio = b64decode_text(audio_value)
        except (ValueError, binascii.Error) as exc:
            raise _verification_failed() from exc
        if len(crop_audio) != end - start:
            raise _verification_failed()

        clips = evidence.get('clips')
        if not isinstance(clips, list) or not clips:
            raise _verification_failed()
        if digest_object(clips) != clips_digest:
            raise _verification_failed()

        claimed_provenance = transfer.get('provenance')
        if not isinstance(claimed_provenance, list):
            raise _verification_failed()

        relative_left = start - signed_start
        relative_right = end - signed_start
        if not verify_range_proof(
            root, signed_length, relative_left, relative_right,
            crop_audio, evidence.get('proof'),
        ):
            raise _verification_failed()

        expected_provenance = map_window_provenance(clips, start, end)
        if claimed_provenance != expected_provenance:
            raise _verification_failed()

        return {
            'excerpt_id': excerpt_id,
            'revision_id': revision_id,
            'start': start,
            'end': end,
            'audio_b64': b64encode_bytes(crop_audio),
            'provenance': expected_provenance,
        }
    except BusinessError:
        raise
    except Exception as exc:  # 任何核据结构/编码异常都按验不过处理
        raise _verification_failed() from exc
