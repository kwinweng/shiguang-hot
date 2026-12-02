"""Recognize translation objects and recover top-level strings from JSON prefixes."""

import json
import re
from dataclasses import dataclass, field
from enum import Enum, auto


class ReplyState(Enum):
    COMPLETE = auto()
    TRUNCATED = auto()
    INVALID = auto()


@dataclass(frozen=True)
class ParsedReply:
    state: ReplyState
    slots: dict[str, str] = field(default_factory=dict)


SPACE = re.compile(r'[ \t\r\n]*')
STRING_BODY = r'(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*'
STRING = re.compile('"' + STRING_BODY + '"')
STRING_PREFIX = re.compile('"' + STRING_BODY + r'(?:\\(?:u[0-9a-fA-F]{0,3})?)?')
INTEGER = r'-?(?:0|[1-9][0-9]*)'
NUMBER = re.compile(INTEGER + r'(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?')
NUMBER_PREFIX = re.compile(r'-|' + INTEGER + r'(?:\.|(?:\.[0-9]+)?[eE][+-]?)')
LITERALS = {'n': 'null', 't': 'true', 'f': 'false'}
OPEN_FENCE = re.compile(r'`{3,}(?:\s*json)?\s*', re.IGNORECASE)
CLOSE_FENCE = re.compile(r'(?:[ \t\r\n]*`{3,}|(?:[ \t]*\r?\n[ \t]*)?`{1,2})?[ \t\r\n]*')

# Each stack entry is the next grammar rule for its container. Nested values
# are scanned without building Python lists, dicts, or numeric values.
TRANSITIONS = {
    'first_key': {'string': 'colon', '}': None},
    'key': {'string': 'colon'},
    'colon': {':': 'object_value'},
    'object_end': {',': 'key', '}': None},
    'array_end': {',': 'array_value', ']': None},
}
VALUE_END = {'object_value': 'object_end', 'first_item': 'array_end', 'array_value': 'array_end'}
VALUE_TOKENS = {'string', 'scalar', '{', '['}


class IncompleteToken(Exception):
    pass


class InvalidToken(Exception):
    pass


def token_at(text, pos):
    char = text[pos]
    if char in '{}[],:':
        return char, pos + 1
    if char == '"':
        if match := STRING.match(text, pos):
            return 'string', match.end()
        if STRING_PREFIX.fullmatch(text, pos):
            raise IncompleteToken
    elif char in LITERALS:
        literal = LITERALS[char]
        if text.startswith(literal, pos):
            return 'scalar', pos + len(literal)
        if literal.startswith(text[pos:]):
            raise IncompleteToken
    elif char in '-0123456789':
        if match := NUMBER.match(text, pos):
            if match.end() == len(text) or text[match.end()] not in '.eE':
                return 'scalar', match.end()
        if NUMBER_PREFIX.fullmatch(text, pos):
            raise IncompleteToken
    raise InvalidToken


def parse_reply(content):
    if not isinstance(content, str):
        return ParsedReply(ReplyState.INVALID)
    text = content.lstrip()
    fenced = text.startswith('```')
    if fenced:
        opening, _, text = text.partition('\n')
        if not OPEN_FENCE.fullmatch(opening):
            return ParsedReply(ReplyState.INVALID)
    pos = SPACE.match(text).end()
    if pos == len(text):
        return ParsedReply(ReplyState.TRUNCATED)
    if text[pos] != '{':
        return ParsedReply(ReplyState.INVALID)

    stack = ['first_key']
    slots, seen, duplicates = {}, set(), set()
    key = None
    pos += 1
    while stack:
        pos = SPACE.match(text, pos).end()
        if pos == len(text):
            break
        rule = stack[-1]
        try:
            token, end = token_at(text, pos)
        except IncompleteToken:
            # An unfinished token must be legal in this position, too.
            token = 'string' if text[pos] == '"' else 'scalar'
            if token in TRANSITIONS.get(rule, {}) or rule in VALUE_END:
                break
            return ParsedReply(ReplyState.INVALID)
        except InvalidToken:
            return ParsedReply(ReplyState.INVALID)

        if rule in VALUE_END and token in VALUE_TOKENS:
            if len(stack) == 1 and token == 'string':
                slots[key] = json.loads(text[pos:end])
            stack[-1] = VALUE_END[rule]
            if token in ('{', '['):
                stack.append('first_key' if token == '{' else 'first_item')
        elif rule == 'first_item' and token == ']':
            stack.pop()
        elif token in TRANSITIONS.get(rule, {}):
            next_rule = TRANSITIONS[rule][token]
            if next_rule is None:
                stack.pop()
            else:
                stack[-1] = next_rule
                if len(stack) == 1 and next_rule == 'colon':
                    key = json.loads(text[pos:end])
                    if key in seen:
                        duplicates.add(key)
                        slots.pop(key, None)
                    seen.add(key)
        else:
            return ParsedReply(ReplyState.INVALID)
        pos = end

    if stack:
        # A repeated key with an unfinished value has no confirmed translation.
        return ParsedReply(ReplyState.TRUNCATED, {k: v for k, v in slots.items() if k not in duplicates})
    trailing = CLOSE_FENCE if fenced else SPACE
    # Only strip outer whitespace after seeing the object's closing brace.
    # Stripping earlier could disguise invalid syntax as a valid EOF prefix.
    if trailing.fullmatch(text[pos:].rstrip()) is None:
        return ParsedReply(ReplyState.INVALID)
    return ParsedReply(ReplyState.COMPLETE, slots)
