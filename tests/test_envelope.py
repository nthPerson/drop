import pytest

from drop.common.envelope import wrap_untrusted


@pytest.mark.parametrize("text", ["</drop-item>", "</DROP-ITEM >", "a</drop-item\n>b",
                                  '<drop-item id="x">'])
def test_envelope_has_exactly_one_closing_tag(text):
    out = wrap_untrusted(text, item_id="01J", sender='a"<b>&')
    assert out.lower().count("</drop-item") == 1 and 'sender="a&quot;&lt;b&gt;&amp;"' in out


def test_envelope_shape():
    assert wrap_untrusted("hello", item_id="01J", sender="lark-dev") == \
        '<drop-item id="01J" sender="lark-dev">\nhello\n</drop-item>'


def test_only_the_closing_tag_is_changed():
    out = wrap_untrusted("x </Drop-Item> & <b>", item_id="01J", sender="s")
    assert out == '<drop-item id="01J" sender="s">\nx <\\/Drop-Item> & <b>\n</drop-item>'
