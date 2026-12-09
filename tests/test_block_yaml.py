import pytest

from repoutils.block_yaml import Node, YamlError, _opens_quote, parse, scalar


def test_dependabot_config() -> None:
    text = """\
# A comment.
version: 2
updates:
  # "/" covers .github/workflows.
  - package-ecosystem: github-actions
    directories:
      - /
      - "/.github/actions/*"
    schedule:
      interval: weekly
      time: "02:00"
    ignore:
      - dependency-name: 'sjktools/repoutils*'
        update-types: ["version-update:semver-major", 'it''s']
    labels: [dependencies, "type:maintenance",]
  - package-ecosystem: uv
    directory: /  # a comment after a value
    groups:
      dev: {patterns: "*", applies-to: version-updates}
    labels:
    - dependencies
    commit-message:
      prefix: |
        multi
          line
    empty:
"""
    expected: Node = {
        "version": "2",
        "updates": [
            {
                "package-ecosystem": "github-actions",
                "directories": ["/", "/.github/actions/*"],
                "schedule": {"interval": "weekly", "time": "02:00"},
                "ignore": [
                    {
                        "dependency-name": "sjktools/repoutils*",
                        "update-types": ["version-update:semver-major", "it's"],
                    }
                ],
                "labels": ["dependencies", "type:maintenance"],
            },
            {
                "package-ecosystem": "uv",
                "directory": "/",
                "groups": {"dev": {"patterns": "*", "applies-to": "version-updates"}},
                "labels": ["dependencies"],
                "commit-message": {"prefix": "multi\nline"},
                "empty": None,
            },
        ],
    }
    assert parse(text) == expected


def test_nested_sequences_and_empty_items() -> None:
    assert parse("---\n- - a\n  - b\n-\n- c: d\n  e: f\n-\n  - g\n") == [
        ["a", "b"],
        None,
        {"c": "d", "e": "f"},
        ["g"],
    ]


def test_scalars() -> None:
    assert parse("") is None
    assert parse("# only a comment\n") is None
    assert parse("plain") == "plain"
    assert parse('a: "x\\ty"\n"quoted key": 1\n') == {"a": "x\ty", "quoted key": "1"}
    assert parse("url: https://example.com/a\n") == {"url": "https://example.com/a"}
    assert parse("e: {}\nl: []\n") == {"e": {}, "l": []}
    assert parse('l: ["a\\"b, c", d]\n') == {"l": ['a"b, c', "d"]}
    assert scalar("'a''b'") == "a'b"


def test_double_quoted_escapes() -> None:
    assert scalar(r'"\x72epo\u0075tils\U0001F600\N\_\L\P\e\0\a\b\v\f\r\n\/\ \"\\"') == (
        'repoutils\U0001f600\x85\xa0\u2028\u2029\x1b\0\a\b\v\f\r\n/ "\\'
    )
    assert scalar('"tab\\\tx"') == "tab\tx"


@pytest.mark.parametrize("text", [r'"\q"', r'"\x7"', r'"\xzz"', r'"\U00110000"', '"a\\"'])
def test_invalid_escapes(text: str) -> None:
    with pytest.raises(YamlError):
        scalar(text, 3)


def test_quotes_inside_plain_scalars() -> None:
    # A quote opens a quoted scalar only where a scalar starts.
    assert parse("labels: [team's maintenance, 'it''s, quoted']\n") == {
        "labels": ["team's maintenance", "it's, quoted"]
    }
    assert parse("- team's maintenance # a comment\n- 'a # b' # c\n- \"x\\\" # y\" # z\n") == [
        "team's maintenance",
        "a # b",
        'x" # y',
    ]
    assert parse("a: b 'c' # d\n") == {"a": "b 'c'"}
    assert parse("labels: [team- 's maintenance, team? 's, a:'b', ordinary]\n") == {
        "labels": ["team- 's maintenance", "team? 's", "a:'b'", "ordinary"]
    }
    assert parse("- - 'x # y' # z\n") == [["x # y"]]
    # Outside a flow collection, [, { and , are part of a plain scalar too.
    assert parse("labels:\n  - build[ 's maintenance # a comment\n  - a, 'b # c\n  - x{ \"y # z\n") == {
        "labels": ["build[ 's maintenance", "a, 'b", 'x{ "y']
    }
    # A quote inside a quoted scalar, or after an unclosed one, opens nothing.
    assert not _opens_quote("'a ' b'", 3)
    assert not _opens_quote("'a, 'b", 4)
    assert not _opens_quote("a, 'b", 3)
    assert _opens_quote("a, 'b", 3, in_flow=True)
    assert _opens_quote("[a, 'b'", 4)
    assert not _opens_quote("[a], 'b", 5)


def test_quoted_flow_keys_need_no_space() -> None:
    assert parse('schedule: {"interval":"weekly", \'day\':"mon,day"}\n') == {
        "schedule": {"interval": "weekly", "day": "mon,day"}
    }
    assert parse('"key":value\n') == {"key": "value"}


def test_document_end() -> None:
    assert parse("---\na: 1\n...\n# a comment\n") == {"a": "1"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("a: &anchor x\n", "line 1: can't read '&anchor x'"),
        ("a: *alias\n", "line 1: can't read '*alias'"),
        ("a: !tag x\n", "line 1: can't read '!tag x'"),
        ('a: "open\n', "line 1: can't read '\"open' as one string"),
        ("a: 'open\n", "line 1: can't read \"'open\" as one string"),
        ("a: [b,\n  c]\n", "line 1: can't read a flow collection that isn't all on one line"),
        ("a: [[b]]\n", "line 1: can't read a nested flow collection"),
        ("a: [b, , c]\n", "line 1: empty entry in a flow collection"),
        ("a: ['b]\n", "line 1: unterminated string"),
        ("a: {b}\n", "line 1: can't read 'b' as a key and value"),
        ("a: 1\nplain\n", "line 2: can't read 'plain' as a key and value"),
        ("a: 1\na: 2\n", "line 2: 'a' is given twice"),
        ("a: {b: 1, b: 2}\n", "line 1: 'b' is given twice"),
        ("a: 1\n...\nb: 2\n", "line 3: can't read more than one document"),
        ("a: 1\n...\n---\n", "line 3: can't read more than one document"),
        ("a: 'x' y\n", "line 1: can't read \"'x' y\" as one string"),
        ("a: 1\n  b: 2\n", "line 2: unexpected indent"),
        ("a:\n  - b\n    - c\n", "line 3: unexpected indent"),
        ("  a: 1\nb: 2\n", "line 2: can't read 'b: 2' here"),
        ("a: 1\n- b\n", "line 2: can't read '- b' here"),
        ("a:\n\t- b\n", "line 2: a tab in the indent"),
        ("a: 1\n---\nb: 2\n", "line 2: can't read more than one document"),
        ("a:\n  b\n  c\n", "line 3: unexpected indent"),
        ("a:\n  [b\n", "line 2: can't read a flow collection that isn't all on one line"),
    ],
)
def test_errors(text: str, message: str) -> None:
    with pytest.raises(YamlError) as error:
        parse(text)
    assert str(error.value).startswith(message)
