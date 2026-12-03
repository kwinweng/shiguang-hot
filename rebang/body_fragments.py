"""Ordered source positions shared by extraction output, translation and release."""
import copy
import hashlib
import json
import re
from dataclasses import dataclass

from rebang.bloggers.common import blocks_text

GATE_SPACE = r'\t-\r\x1c-\x20\x85\xa0  -     　﻿'
URL = re.compile(rf'https?://[^{GATE_SPACE}《》「」“”‘’，。、；：！？（）【】<>]+')
_WORD = r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][A-Za-zÀ-ÖØ-öø-ÿ]+)*"
_LATIN_PAIR = re.compile(rf'{_WORD}[{GATE_SPACE}]+{_WORD}')
_HAN = re.compile(r'[㐀-鿿]')
_NOTATION = re.compile(r'(?:[A-Z]{2,8}[ \t]+\d{1,8}|[\d.,%+−-]+|[Ͱ-Ͽ]+)\Z')


def inline_prose(text):
    plain = URL.sub('', text)
    return bool(_HAN.search(plain) and _LATIN_PAIR.search(plain))


def text_ready(text, chinese_text):
    plain = URL.sub('', text).strip()
    return not plain or bool(_NOTATION.fullmatch(plain)) or (not inline_prose(plain) and chinese_text(plain))


_MODEL = re.compile(r'\b[A-Z]{2,8}[ \t]+\d{2,8}\b')
_BOUNDARY = re.compile(r'((?<=[.!?])[^\S\r\n]+|(?<=[。！？])(?=\S)|\r?\n)')


def _parts(text):
    # Even offsets are prose/notation; odd offsets keep the original separators.
    return _BOUNDARY.split(text)


def valid_translation(text, source, chinese_text):
    return (isinstance(text, str) and '\n' not in text and '\r' not in text
            and not inline_prose(text) and chinese_text(text)
            and _MODEL.findall(source) == _MODEL.findall(text))


def _block_fields(blocks):
    for index, block in enumerate(blocks):
        kind = block.get('type')
        if kind in ('p', 'h', 'pre', 'quote') and isinstance(block.get('text'), str):
            yield (index, 'text'), block['text']
        elif kind in ('ul', 'ol'):
            for offset, text in enumerate(block.get('items') or []):
                yield (index, 'items', offset), text
        elif kind == 'img' and isinstance(block.get('alt'), str):
            yield (index, 'alt'), block['alt']


@dataclass(frozen=True)
class BodyFragments:
    body: str
    blocks: list
    mirrored: bool
    fields: tuple
    source: str

    @classmethod
    def from_item(cls, item):
        body = item.get('body') or ''
        blocks = item.get('blocks') or []
        mirrored = bool(body and blocks and body == blocks_text(blocks))
        fields = list(_block_fields(blocks))
        if body and not mirrored:
            fields.insert(0, ((), body))
        payload = json.dumps([body, blocks, item.get('image'), item.get('image_local')],
                             sort_keys=True, ensure_ascii=True)
        source = hashlib.sha256(payload.encode('ascii')).hexdigest()
        return cls(body, blocks, mirrored, tuple(fields), source)

    @property
    def needs_fragment_check(self):
        return (bool(self.body and self.blocks and not self.mirrored)
                or any('\n' in text or inline_prose(text) or _MODEL.search(text)
                       or (not _HAN.search(text) and len([part for part in _parts(text)[::2] if part.strip()]) > 1)
                       for _, text in self.fields))

    def pending(self, chinese_text):
        # Tuple order plus the source identifies the block/field/line for each answer.
        return [part for _, text in self.fields for part in _parts(text)[::2] if not text_ready(part, chinese_text)]

    def render(self, proof, chinese_text):
        if not isinstance(proof, dict) or proof.get('source') != self.source:
            return None
        values = proof.get('values')
        pending = self.pending(chinese_text)
        if (not isinstance(values, list) or len(values) != len(pending)
                or not all(valid_translation(value, source, chinese_text) for source, value in zip(pending, values))):
            return None
        answers = iter(values)
        body, blocks = self.body, copy.deepcopy(self.blocks)
        for path, text in self.fields:
            localized = ''.join(part if index % 2 or text_ready(part, chinese_text) else next(answers)
                                for index, part in enumerate(_parts(text)))
            if not path:
                body = localized
                continue
            parent = blocks
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = localized
        return {'body': blocks_text(blocks) if self.mirrored else body, 'blocks': blocks}
