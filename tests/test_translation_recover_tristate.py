import io
import json

import pytest

from rebang.translate.request_state import RequestStore
from tools import translate_deepseek as runner


@pytest.fixture
def translate_reply(tmp_path, monkeypatch):
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    rows = [{'src': text} for text in ('First', 'Second', 'Third')]
    keys = [runner.row_request_key(row) for row in rows]
    client = runner.DeepSeek('https://example.test/translate', runner.MODEL, 'synthetic', 'none', 1)

    def translate(content, finish):
        calls = []

        def exchange(request, timeout):
            calls.append(json.loads(json.loads(request.data)['messages'][1]['content']))
            if len(calls) > 1:
                pytest.fail('The baseline must not replay a partially settled batch')
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': finish, 'message': {'content': content}}],
                'usage': {'total_tokens': 10},
            }).encode())

        monkeypatch.setattr(runner.OPENER, 'open', exchange)
        result, usages, error = runner.translate_batch(store, rows, client.call)
        assert calls == [{'1': 'First', '2': 'Second', '3': 'Third'}]
        assert usages == [{'total_tokens': 10}]
        assert [row for row, _ in result] == rows
        assert [store.private_result(key) for key in keys] == [text for _, text in result]
        return [text for _, text in result], [store.state(key).status for key in keys], error

    return translate


@pytest.mark.parametrize(('depth', 'finish'), [(500, 'length'), (1500, None)])
def test_deep_array_cutoff_preserves_every_completed_slot(translate_reply, depth, finish):
    first, third = '原译一', '原译三，含逗号、括号 } 和引号 "'
    prefix = json.dumps({'3': third, '1': first}, ensure_ascii=False)[:-1]
    content = prefix + ',"2":' + '[' * depth + '"cut off'

    translations, statuses, error = translate_reply(content, finish)

    assert translations == [first, None, third]
    assert statuses == ['completed', 'unknown', 'completed']
    assert error == 'missing item'


@pytest.mark.parametrize('tail', [
    '', ',"2', ',"2":[-12.3e+', ',"2":{"nested":nu', r',"2":"\u123',
    ',"2":' + '[' * 1500 + '0' + ']' * 1500,
])
def test_returns_completed_translations_from_valid_json_prefix(translate_reply, tail):
    translations, statuses, error = translate_reply('{"1":"甲","3":"丙"' + tail, 'length')

    assert translations == ['甲', None, '丙']
    assert statuses == ['completed', 'unknown', 'completed']
    assert error == 'missing item'


@pytest.mark.parametrize('tail', [
    ',"2":[}', ',"2":[1,]', ',"2":null "3":"丙"', r',"2":"\u123G',
    ',"2":[NaN,', ',"2":[-12.3e+ ', '} {}',
])
def test_malformed_json_does_not_publish_a_partial_reply(translate_reply, tail):
    translations, statuses, error = translate_reply('{"1":"甲"' + tail, 'length')

    assert translations == [None, None, None]
    assert statuses == ['unknown'] * 3
    assert error


def test_duplicate_decoded_key_cannot_be_recovered_from_truncation(translate_reply):
    translations, statuses, error = translate_reply(r'{"1":"甲","3":"丙","1":[', 'length')

    assert translations == [None, None, '丙']
    assert statuses == ['unknown', 'unknown', 'completed']
    assert error == 'missing item'


@pytest.mark.parametrize('number', ['1' * 4301, '-' + '1' * 4301])
def test_deep_cutoff_with_large_integer_preserves_other_slots(translate_reply, number):
    content = '{"1":"甲","3":"丙","2":' + '[' * 500 + number

    assert translate_reply(content, None) == (
        ['甲', None, '丙'], ['completed', 'unknown', 'completed'], 'missing item',
    )


@pytest.mark.parametrize('closing', ['```', '\n```', '\r\n```', '\n``', '`'])
@pytest.mark.parametrize('deep', [False, True])
def test_recovery_allows_a_closing_fence_only_after_a_complete_object(translate_reply, closing, deep):
    content = '```json\n{"1":"甲```","2":"乙","3":"丙"'
    if deep:
        content += ',"unused":' + '[' * 1500 + '0' + ']' * 1500
    content += '}' + closing

    assert translate_reply(content, 'length') == (
        ['甲```', '乙', '丙'], ['completed'] * 3, None,
    )


def test_missing_finish_recovers_deep_fenced_reply(translate_reply):
    content = '```json\n{"1":"甲","2":"乙","3":"丙","unused":' + '[' * 1500 + '0' + ']' * 1500 + '}\n```'

    assert translate_reply(content, None) == (['甲', '乙', '丙'], ['completed'] * 3, None)


@pytest.mark.parametrize('tail', ['\n```', '}```more', '}```\n```', '} ``'])
def test_invalid_recovery_fence_does_not_publish_a_partial_reply(translate_reply, tail):
    translations, statuses, error = translate_reply('```json\n{"1":"甲"' + tail, 'length')

    assert translations == [None] * 3
    assert statuses == ['unknown'] * 3
    assert error


@pytest.mark.parametrize('depth', [1, 1500])
@pytest.mark.parametrize('finish', [None, 'length'])
def test_complete_reply_with_missing_slot_is_atomic_at_any_depth(translate_reply, depth, finish):
    content = '{"1":"甲","3":"丙","unused":' + '[' * depth + '0' + ']' * depth + '}'

    assert translate_reply(content, finish) == ([None] * 3, ['unknown'] * 3, 'missing item')


@pytest.mark.parametrize('finish', [None, 'stop', 'length'])
def test_whitespace_around_fence_preserves_complete_reply(translate_reply, finish):
    content = ' \t\r\n```json \t\r\n\t{"1":"甲","2":"乙","3":"丙"}\r\n``` \t\r\n'

    assert translate_reply(content, finish) == (['甲', '乙', '丙'], ['completed'] * 3, None)


@pytest.mark.parametrize(('before', 'after'), [('　', ''), ('', '　'), (' ', ' ')])
@pytest.mark.parametrize('fenced', [False, True])
def test_unicode_whitespace_outside_reply_preserves_translations(translate_reply, before, after, fenced):
    body = '{"1":"甲","2":"乙","3":"丙"}'
    if fenced:
        body = '```json\n' + body + '\n```'

    assert translate_reply(before + body + after, None) == (['甲', '乙', '丙'], ['completed'] * 3, None)


@pytest.mark.parametrize('tail', ['　"2":"乙","3":"丙"}\n```', ' '])
def test_unicode_whitespace_inside_reply_is_not_a_json_separator(translate_reply, tail):
    translations, statuses, error = translate_reply('```json\n{"1":"甲",' + tail, 'length')

    assert translations == [None] * 3
    assert statuses == ['unknown'] * 3
    assert error


@pytest.mark.parametrize('ticks', ['```', '````'])
@pytest.mark.parametrize('info', [' json', '\tjson', 'json ', 'json　', ' JSON　', '\t'])
def test_complete_fence_accepts_padding_and_longer_delimiters(translate_reply, ticks, info):
    content = ticks + info + '\r\n{"1":"甲","2":"乙","3":"丙"}\r\n' + ticks

    assert translate_reply(content, 'stop') == (['甲', '乙', '丙'], ['completed'] * 3, None)


@pytest.mark.parametrize('opening', ['```xml', '``` json nonsense', '``'])
def test_bad_fence_header_does_not_enable_partial_settlement(translate_reply, opening):
    translations, statuses, error = translate_reply(opening + '\n{"1":"甲","2":[', 'length')

    assert translations == [None] * 3
    assert statuses == ['unknown'] * 3
    assert error


def test_whitespace_around_opening_fence_preserves_truncated_reply(translate_reply):
    content = ' \t\r\n```json \t\r\n\t{"1":"甲","3":"丙", "2": [\r\n\t '

    assert translate_reply(content, None) == (
        ['甲', None, '丙'], ['completed', 'unknown', 'completed'], 'missing item',
    )


def test_truncated_reply_drops_blank_and_wrong_type_slots(translate_reply):
    content = '{"1":" \\t\\n","2":false,"3":"丙", "unused":['

    assert translate_reply(content, 'length') == (
        [None, None, '丙'], ['unknown', 'unknown', 'completed'], 'missing item',
    )


@pytest.mark.parametrize('partial', [
    ['甲', None], ['甲', None, '丙', '多余'], ['甲', 42, None], ['甲', ' \t\n', None], None,
])
def test_invalid_partial_batch_settles_every_claim_as_unknown(tmp_path, partial):
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    rows = [{'src': text} for text in ('First', 'Second', 'Third')]

    def send(_):
        raise runner.PartialCallError(partial, {'total_tokens': 10})

    result, usages, error = runner.translate_batch(store, rows, send)

    assert result == [(row, None) for row in rows]
    assert [store.state(runner.row_request_key(row)).status for row in rows] == ['unknown'] * 3
    assert usages == [{'total_tokens': 10}]
    assert error == 'invalid translation batch'


def test_recovery_does_not_use_truncated_stop_reply(translate_reply):
    translations, statuses, error = translate_reply('{"1":"甲","2":[', 'stop')

    assert translations == [None, None, None]
    assert statuses == ['unknown'] * 3
    assert error
