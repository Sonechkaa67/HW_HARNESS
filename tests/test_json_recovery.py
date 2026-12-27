"""The local syntax repair must never invent data or weaken validation."""

import json

import pytest

from core.ledger import decode


@pytest.mark.parametrize("editor", [False, True])
@pytest.mark.parametrize("before,after", [("]", "}"), ("}", "]")])
def test_one_closer_only_even_with_fences_and_escaped_strings(editor, before, after):
    # The parser, not a string search, identifies the offending character.
    key = "changes" if editor else "events"
    row = dict(title='Отметка "}]": \\ [текст]', refs=[1, 2])
    expected = {key: [row]}
    plain = json.dumps(expected, ensure_ascii=False)
    framed = "  ```json\n" + plain + "\n```  "
    start = framed.rindex("2]")
    pos = framed.index(after, start)
    raw = framed[:pos] + before + framed[pos + 1 :]
    log = []
    assert decode(raw, editor=editor, repairs=log) == expected
    assert log == [{"position": pos, "before": before, "after": after}]
    assert raw[pos] == before
    assert json.loads(json.dumps(log)) == log


@pytest.mark.parametrize(
    "bad",
    [
        '{"brief":[{"title":"В обрыве',
        '{"events":[{"refs":[1]}]',
        '{"events":[{"refs":[1}]]}',
        '{"events":[{"title":"никто","title":"все"]]}',
        '{"events":[],"events":[]}',
        '{"events":[NaN]}',
        '{"events":[Infinity]}',
        '{"events":[1e999}',
        '{"events":[1,]}',
        '{"events":[[1:2}]}',
        '{"events":[{"title":"текст"]]} + пояснение',
        r'{"events":[{"title":"\ud800"]]}',
        r'{"events":[{"title":"\u0000"]]}',
        '{"events":{]}',
        '{"changes":[1]}',
        None,
    ],
)
def test_invalid_or_multiple_errors_are_not_recovered(bad):
    log = []
    with pytest.raises(ValueError):
        decode(bad, repairs=log)
    assert log == []


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        "[{}]",
        "{}",
        '{"events":[]}',
        '{"changes":[],"events":[]}',
        '{"changes":[],"comment":"готово"}',
        '{"changes":{}}',
        '{"changes":true}',
        '{"changes":null}',
        '{"changes":[],"changes":[]}',
        '{"changes":[],"unknown":[1}}',
    ],
)
def test_editor_requires_exact_envelope(bad):
    log = []
    with pytest.raises(ValueError):
        decode(bad, editor=True, repairs=log)
    assert log == []


def test_existing_payloads_and_noop_need_no_repair():
    log = []
    assert decode('{"changes":[]}', editor=True, repairs=log) == {"changes": []}
    assert decode('[{"title":"}]}"}]', repairs=log) == {"events": [{"title": "}]}"}]}
    assert log == []
