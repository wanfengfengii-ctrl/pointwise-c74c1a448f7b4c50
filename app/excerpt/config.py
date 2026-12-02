"""发行配置与核收配置。

本地交付时用 `excerpt-keygen` 生成一对配置文件：两份文件持有同一把
HMAC-SHA256 值班密钥——发行台用它签发原包核据，核收站预装核收配置后
即可离线验回，无需发行服务、原包或业务库。
"""

import base64
import json
import secrets
from pathlib import Path

CONFIG_FORMAT = 'radio-excerpt-config/1'
KEY_BYTES = 32


class ConfigError(ValueError):
    pass


def generate_key():
    return secrets.token_bytes(KEY_BYTES)


def _config_doc(role, key):
    return {
        'format': CONFIG_FORMAT,
        'role': role,
        'key_b64': base64.b64encode(key).decode('ascii'),
        'alg': 'hmac-sha256',
    }


def write_config(path, role, key):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_config_doc(role, key), indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def keygen(issuer_config, verifier_config):
    """生成共享同一密钥的发行/核收配置，返回 (issuer_path, verifier_path)。"""
    key = generate_key()
    issuer_path = write_config(issuer_config, 'issuer', key)
    verifier_path = write_config(verifier_config, 'verifier', key)
    return issuer_path, verifier_path


def load_config_key(path):
    """读取配置中的对称密钥；接受 key_b64 / key_hex / key 三种表示。"""
    try:
        doc = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ConfigError(f'cannot read excerpt config {path}: {exc}') from exc
    if not isinstance(doc, dict) or doc.get('format') != CONFIG_FORMAT:
        raise ConfigError(f'invalid excerpt config format: {path}')
    key = None
    if isinstance(doc.get('key_b64'), str):
        try:
            key = base64.b64decode(doc['key_b64'], validate=True)
        except ValueError as exc:
            raise ConfigError('invalid key_b64 in excerpt config') from exc
    elif isinstance(doc.get('key_hex'), str):
        try:
            key = bytes.fromhex(doc['key_hex'])
        except ValueError as exc:
            raise ConfigError('invalid key_hex in excerpt config') from exc
    elif isinstance(doc.get('key'), str):
        key = doc['key'].encode('utf-8')
    if not isinstance(key, bytes) or not key:
        raise ConfigError('excerpt config is missing a usable key')
    return key
