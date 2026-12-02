"""可转交摘样的密码学核据。

发行台持有发行配置中的 HMAC 密钥，对摘样原包的绑定字段签名；
转交工具只持有原包，可据原包字节生成裁窗的 Merkle 区间证明；
核收站仅凭预装的核收配置（同一密钥）与裁后件即可验回。

所有签名内容使用确定性 JSON 编码，避免键序与空白歧义。
"""

import hashlib
import hmac
import json

HASH_ALG = 'sha256'
LEAF_DOMAIN = b'radio-excerpt-leaf-v1'
NODE_DOMAIN = b'radio-excerpt-node-v1'
PADDING_DOMAIN = b'radio-excerpt-padding-v1'


def canonical(value):
    """确定性 JSON 字节串，用于签名与摘要。"""
    return json.dumps(
        value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
    ).encode('utf-8')


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def digest_object(value):
    return sha256_hex(canonical(value))


def sign(key, value):
    """以配置密钥对确定性编码后的对象做 HMAC-SHA256。"""
    return hmac.new(key, canonical(value), hashlib.sha256).hexdigest()


def verify_signature(key, value, signature):
    if not isinstance(signature, str):
        return False
    try:
        expected = sign(key, value)
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(expected, signature)


def leaf_hash(byte_value):
    return hashlib.sha256(LEAF_DOMAIN + bytes((byte_value,))).digest()


def node_hash(left, right):
    return hashlib.sha256(NODE_DOMAIN + left + right).digest()


def padding_leaf():
    return hashlib.sha256(PADDING_DOMAIN).digest()


def _build_levels(data):
    """按字节叶构造满二叉 Merkle 树，空缺叶用固定填充叶补齐。

    返回 (root_hex, levels, padded_size)；levels[0] 为叶层，
    levels[k] 为向上第 k 层，每层长度对半，末层只有根。
    """
    n = len(data)
    depth = (n - 1).bit_length() if n else 0
    padded = 1 << depth
    level = [leaf_hash(b) for b in data]
    level.extend([padding_leaf()] * (padded - n))
    levels = [level]
    while len(level) > 1:
        level = [
            node_hash(level[i], level[i + 1])
            for i in range(0, len(level), 2)
        ]
        levels.append(level)
    return levels[-1][0].hex(), levels, padded


class MerkleRange:
    """原签窗字节的 Merkle 承诺与任意连续裁窗证明。"""

    def __init__(self, data):
        if not isinstance(data, bytes):
            raise TypeError('merkle data must be bytes')
        self.data = data
        self.n = len(data)
        self.root, self.levels, self.padded = _build_levels(data)
        self.depth = self.levels and len(self.levels) - 1 or 0

    def proof(self, left, right):
        """生成叶下标区间 [left, right) 的递归区间证明。

        证明节点标签：
          full  —— 该整棵子树都在裁窗内，核验方用裁后字节自行重建；
          hash  —— 该子树在裁窗之外，直接给出节点摘要；
          node  —— 部分相交，递归给出左右子证明。
        """
        if not (isinstance(left, int) and isinstance(right, int)
                and 0 <= left < right <= self.n):
            raise ValueError('invalid merkle range')

        def rec(lo, hi, level):
            if left <= lo and hi <= right:
                return {'k': 'full'}
            if hi <= left or right <= lo:
                return {'k': 'hash', 'h': self.levels[level][lo >> level].hex()}
            mid = (lo + hi) // 2
            return {
                'k': 'node',
                'l': rec(lo, mid, level - 1),
                'r': rec(mid, hi, level - 1),
            }

        return rec(0, self.padded, self.depth)


def _rebuild_full(leaf_hashes):
    level = list(leaf_hashes)
    while len(level) > 1:
        if len(level) % 2:
            raise ValueError('odd full subtree')
        level = [node_hash(level[i], level[i + 1]) for i in range(0, len(level), 2)]
    return level[0]


def verify_range_proof(root_hex, length, left, right, crop, proof):
    """用裁后字节与区间证明重建根并与已签名根比较。

    同时强制证明结构与申报区间 [left, right) 一致，防止把另一位置的
    证明整体拿来申报本区间。任何结构或密码学不一致都返回 False。
    """
    try:
        if not isinstance(root_hex, str) or len(root_hex) != 64:
            return False
        if type(length) is not int or length <= 0:
            return False
        if type(left) is not int or type(right) is not int:
            return False
        if not (0 <= left < right <= length):
            return False
        if not isinstance(crop, bytes) or len(crop) != right - left:
            return False
        if not isinstance(proof, dict):
            return False

        leaf_iter = iter(leaf_hash(b) for b in crop)

        def rec(node, lo, hi, level):
            kind = node.get('k')
            inside = left <= lo and hi <= right
            outside = hi <= left or right <= lo
            if kind == 'full':
                if not inside:
                    raise ValueError('full tag outside claimed range')
                size = hi - lo
                hashes = [next(leaf_iter) for _ in range(size)]
                return _rebuild_full(hashes)
            if kind == 'hash':
                if not outside:
                    raise ValueError('hash tag inside claimed range')
                value = node.get('h')
                if not isinstance(value, str) or len(value) != 64:
                    raise ValueError('bad hash sibling')
                return bytes.fromhex(value)
            if kind == 'node':
                if inside or outside:
                    raise ValueError('node tag at fully covered subtree')
                mid = (lo + hi) // 2
                return node_hash(
                    rec(node.get('l'), lo, mid, level - 1),
                    rec(node.get('r'), mid, hi, level - 1),
                )
            raise ValueError('unknown proof tag')

        root = rec(proof, 0, 1 << ((length - 1).bit_length() if length else 0),
                   (length - 1).bit_length() if length else 0)
        if list(leaf_iter):
            return False
        return hmac.compare_digest(root.hex(), root_hex)
    except (ValueError, TypeError, KeyError, StopIteration):
        return False
