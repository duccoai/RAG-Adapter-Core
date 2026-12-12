import pytest

from app.channels.formatting import strip_markdown_emphasis


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("**a**", "a"),
        ("__a__", "a"),
        ("# Tiêu đề", "Tiêu đề"),
        ("Văn bản thường", "Văn bản thường"),
        ("a * b", "a * b"),
        ("*a*", "*a*"),
    ],
)
def test_strip_markdown_emphasis(text, expected):
    assert strip_markdown_emphasis(text) == expected
