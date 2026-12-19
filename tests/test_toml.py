"""TOML input support: loads/fmt="toml", .toml extension inference, CLI check.

Parsing strategy (see core._parse_toml): tomllib on 3.11+, tomli elsewhere,
and a built-in mini-parser as the last resort. Tests below exercise the
mini-parser directly by forcing _toml_lib() to return None via monkeypatch —
so both code paths get coverage regardless of what's installed on this box.
"""

import json

import pytest

from configkit import Config, ConfigError, ValidationError, field, load, loads
from configkit import core


SCHEMA = {
    "host": str,
    "port": field(int, minimum=1, maximum=65535),
    "debug": field(bool, default=False),
    "tags": field(default=[], items={"type": str}),
    "db": {
        "type": dict,
        "default": {},
        "schema": {
            "user": field(default=""),
            "pool_size": field(int, minimum=1, maximum=128, default=5),
        },
    },
}

TOML_DOC = """\
# a comment
host = "toml.internal"   # trailing comment
port = 7070
debug = true
tags = ["a", "b"]

[db]
user = "app"
pool_size = 15
"""


def test_toml_loads_valid():
    cfg = loads(TOML_DOC, SCHEMA, fmt="toml")
    assert isinstance(cfg, Config)
    assert cfg.host == "toml.internal"
    assert cfg.port == 7070
    assert cfg.debug is True
    assert cfg.tags == ["a", "b"]
    assert cfg.db.user == "app"
    assert cfg.db.pool_size == 15


def test_toml_extension_inference(tmp_path):
    p = tmp_path / "cfg.toml"
    p.write_text(TOML_DOC)
    cfg = load(str(p), SCHEMA)  # no fmt given: inferred from .toml
    assert cfg.host == "toml.internal"
    assert cfg.db.pool_size == 15


def test_toml_validation_errors_report_paths():
    bad = TOML_DOC.replace("port = 7070", "port = 99999")
    with pytest.raises(ValidationError) as exc:
        loads(bad, SCHEMA, fmt="toml")
    assert "port" in str(exc.value.path)


def test_toml_non_dict_top_level_rejected():
    # A bare string is not a mapping: the parser path must reject it with a
    # ConfigError rather than feeding validation something shapeless.
    with pytest.raises(ConfigError):
        core._mini_parse_toml('"just a string"')  # no key=value line -> error
    # And a valid table doc that parses to a mapping is accepted:
    assert isinstance(core._mini_parse_toml("x = 1"), dict)


def test_toml_malformed_raises_config_error():
    with pytest.raises(ConfigError):
        loads("host = ", SCHEMA, fmt="toml")
    with pytest.raises(ConfigError):
        loads("no_equals_sign_here", SCHEMA, fmt="toml")


# --- mini parser direct (force _toml_lib to None) ----------------------------


@pytest.fixture
def no_toml_lib(monkeypatch):
    monkeypatch.setattr(core, "_toml_lib", lambda: None)
    yield


def test_mini_parser_scalars_and_types(no_toml_lib):
    doc = core._mini_parse_toml(
        'name = "quoted"\n'
        "literal = 'raw'\n"
        "i = 42\n"
        "f = 1.5\n"
        "t = true\n"
        "fl = false\n"
        "arr = [1, 2, 3]\n"
        'strarr = ["x", "y"]\n'
    )
    assert doc == {
        "name": "quoted",
        "literal": "raw",
        "i": 42,
        "f": 1.5,
        "t": True,
        "fl": False,
        "arr": [1, 2, 3],
        "strarr": ["x", "y"],
    }


def test_mini_parser_tables_and_dotted_keys(no_toml_lib):
    text = (
        "a.b.c = 1\n"
        "[server]\n"
        "host = \"h\"\n"
        "port = 80\n"
        "[server.tls]\n"
        "enabled = true\n"
    )
    doc = core._mini_parse_toml(text)
    assert doc == {
        "a": {"b": {"c": 1}},
        "server": {"host": "h", "port": 80, "tls": {"enabled": True}},
    }


def test_mini_parser_comments_and_escapes(no_toml_lib):
    text = (
        '# full line comment\n'
        'msg = "line1\\nline2 # not a comment"  # real comment\n'
    )
    doc = core._mini_parse_toml(text)
    assert doc == {"msg": "line1\nline2 # not a comment"}


def test_mini_parser_table_header_collision_raises(no_toml_lib):
    with pytest.raises(ConfigError):
        core._mini_parse_toml("x = 1\n[x]\n")


def test_mini_parser_dotted_key_into_non_table_raises(no_toml_lib):
    # A dotted key whose path passes through an EXISTING scalar is invalid:
    # a.c = 1 defines a.c as a value, so a.c.d = 2 collides with it. (The
    # subtler case — a.b = 1 then a.c.d = 2 — is actually legal per the TOML
    # spec and tomllib/tomli both accept it; the mini-parser matches.) The
    # error names the offending line.
    with pytest.raises(ConfigError) as exc:
        core._mini_parse_toml("a.c = 1\na.c.d = 2\n")
    assert "line 2" in str(exc.value)


def test_mini_parser_unsupported_value_raises(no_toml_lib):
    with pytest.raises(ConfigError):
        core._mini_parse_toml("when = 1979-05-27T07:32:00Z\n")


def test_loads_toml_via_miniparser_end_to_end(no_toml_lib):
    cfg = loads(TOML_DOC, SCHEMA, fmt="toml")
    assert cfg.port == 7070
    assert cfg.db.pool_size == 15


# --- mini parser: quote-aware arrays and [[array-of-tables]] -----------------


def test_mini_parser_array_split_respects_quotes(no_toml_lib):
    # A comma inside a quoted item must NOT split the array: the old
    # depth-only scan cut ["x,y", "z"] into two broken items.
    doc = core._mini_parse_toml('a = ["x,y", "z"]\nb = ["p,q,r"]\n')
    assert doc == {"a": ["x,y", "z"], "b": ["p,q,r"]}


def test_mini_parser_array_of_tables(no_toml_lib):
    # [[items]] headers append a new dict per occurrence; keys after a header
    # land in the most recently opened table.
    doc = core._mini_parse_toml(
        '[[items]]\nname = "a"\n[[items]]\nname = "b"\n'
    )
    assert doc == {"items": [{"name": "a"}, {"name": "b"}]}


def test_mini_parser_array_of_tables_dotted_path(no_toml_lib):
    # Implicit super-tables are created along the path (TOML allows
    # [[db.hosts]] before any [db] header).
    doc = core._mini_parse_toml(
        '[[db.hosts]]\nhost = "h1"\n[[db.hosts]]\nhost = "h2"\n'
    )
    assert doc == {"db": {"hosts": [{"host": "h1"}, {"host": "h2"}]}}


def test_mini_parser_array_of_tables_nested(no_toml_lib):
    # An [[a.b]] header inside an open [[a]] descends into a's last dict.
    doc = core._mini_parse_toml('[[a]]\nx = 1\n[[a.b]]\ny = 2\n')
    assert doc == {"a": [{"x": 1, "b": [{"y": 2}]}]}


def test_mini_parser_normal_table_closes_open_aot(no_toml_lib):
    # After [other] opens, its keys belong to that table — not to the last
    # AOT dict still open above it.
    doc = core._mini_parse_toml('[[items]]\nname = "a"\n[other]\nk = 1\n')
    assert doc == {"items": [{"name": "a"}], "other": {"k": 1}}


def test_mini_parser_aot_header_collides_with_value(no_toml_lib):
    with pytest.raises(ConfigError) as exc:
        core._mini_parse_toml('items = 5\n[[items]]\nname = "x"\n')
    assert "line 2" in str(exc.value)


def test_mini_parser_aot_through_scalar_raises(no_toml_lib):
    with pytest.raises(ConfigError, match="non-table"):
        core._mini_parse_toml('a = 5\n[[a.b]]\nx = 1\n')


# --- mini parser: string escapes ----------------------------------------------


def test_toml_unquote_basic_string_escapes():
    # Basic (double-quoted) strings honour the escapes a config file uses:
    # \n, \t, \" and \\ are decoded; anything else stays verbatim.
    assert core._toml_unquote('"a\\nb"') == "a\nb"
    assert core._toml_unquote('"a\\tb"') == "a\tb"
    assert core._toml_unquote('"say \\"hi\\""') == 'say "hi"'
    assert core._toml_unquote('"c:\\\\new"') == "c:\\new"
    assert core._toml_unquote('"\\q"') == "\\q"


def test_toml_unquote_literal_string_no_escapes():
    # Literal (single-quoted) strings take everything verbatim: a backslash
    # is just a backslash, no escape decoding.
    assert core._toml_unquote("'a\\nb'") == "a\\nb"
    assert core._toml_unquote("'c:\\\\new'") == "c:\\\\new"


def test_toml_unquote_unterminated_raises():
    with pytest.raises(ConfigError, match="invalid TOML string"):
        core._toml_unquote('"unterminated')


def test_mini_parser_comment_strip_respects_escaped_quotes(no_toml_lib):
    # The line-level comment stripper tracks quote state, so a '#' inside a
    # string after an escaped quote is not mistaken for a comment start.
    doc = core._mini_parse_toml('s = "a\\"#b" # real comment\n')
    assert doc == {"s": 'a"#b'}


# --- CLI ---------------------------------------------------------------------


def test_cli_check_toml_file(tmp_path):
    from configkit.__main__ import main

    p = tmp_path / "cfg.toml"
    p.write_text(TOML_DOC)
    schema_p = tmp_path / "schema.json"
    schema_p.write_text(
        json.dumps(
            {
                "host": "str",
                "port": {"type": "int", "minimum": 1, "maximum": 65535},
                "debug": {"type": "bool"},
                "tags": {"type": "list"},
                "db": {"type": "dict"},
            }
        )
    )
    assert main(["check", str(p), "--schema", str(schema_p)]) == 0


def test_cli_check_toml_invalid_exit_1(tmp_path):
    from configkit.__main__ import main

    p = tmp_path / "cfg.toml"
    p.write_text("host = 5\n")  # host must be a string
    schema_p = tmp_path / "schema.json"
    schema_p.write_text(json.dumps({"host": "str"}))
    assert main(["check", str(p), "--schema", str(schema_p)]) == 1
