# configkit

A tiny **type-safe config loader** for JSON, YAML and TOML files, with
declarative validation.

Load a config file, validate it against a schema, and get an immutable,
attribute-accessible object back. Unknown keys are rejected by default so
typos fail loudly instead of silently producing `None`.

- **Zero hard dependencies** — stdlib only; PyYAML is used for `.yaml`/`.yml` files.
- **Declarative schemas** — required types, defaults, min/max bounds, string
  patterns, allowed choices, nested dict schemas, list item types.
- **Env-var substitution** — `${VAR}` and `${VAR:default}` in any string value,
  resolved before validation so secrets can live outside the file.
- **CLI checker** — `python -m configkit config.yaml --schema schema.yaml` for
  CI-friendly validation with exit codes, plus a `merge` command that layers
  config files (later wins, deep merge) for base/override setups.
- **Strict by design** — `True` is not an `int`, unknown keys raise, missing
  required keys raise. Fail at load time, not at runtime.

## Install

```bash
pip install .            # JSON only (pure stdlib)
pip install .[yaml]      # + PyYAML for YAML support
pip install .[toml]      # + tomli for TOML on Python 3.10 and earlier
```

TOML parsing uses `tomllib` from the stdlib on Python 3.11+, `tomli` (the
`toml` extra) on 3.8-3.10, and falls back to a built-in mini-parser that
covers the subset config files actually need — `[table]` headers (including
dotted paths), `[[array-of-tables]]` headers, key = value lines (bare, quoted
and dotted keys), comments, and scalar/inline-array values (comma-splitting
respects quotes, so `"x,y"` stays one item). Datetimes and multi-line strings
raise a clear `ConfigError` from the mini-parser; on 3.11+ the full spec works.

The mini-parser's TOML subset in one example — every form below loads on any
supported Python, with or without tomllib/tomli installed:

```toml
host = "example.internal"          # basic string (escapes like \n decoded)
literal = 'raw\path'               # literal string (no escape decoding)
ports = [80, 443]                  # inline array of ints
names = ["web,api", "batch"]       # comma inside quotes stays one item

[db]                               # table header (dotted paths allowed: [a.b])
user = "app"

[[workers]]                        # array-of-tables: one dict per header
name = "alpha"
[[workers]]
name = "beta"
```

## Usage

```python
from configkit import load, field

cfg = load(
    "config.yaml",
    {
        "host": str,                                  # required, must be a string
        "port": field(int, minimum=1, maximum=65535), # required, bounded int
        "workers": field(int, default=2),             # optional, defaults to 2
        "mode": field(str, choices=("fast", "safe")), # enum-like constraint
        "tags": {"type": list, "items": str},         # list of strings
        "db": {                                       # nested dict with its own schema
            "type": dict,
            "schema": {
                "user": str,
                "password": str,
                "pool_size": field(int, minimum=1, maximum=128, default=5),
            },
        },
    },
)

cfg.host       # 'localhost'
cfg.db.user    # nested Config objects
cfg.workers    # 2 (default applied)
cfg.missing    # AttributeError listing valid keys
```

A schema entry can be:

- a type (`str`, `int`, `float`, `bool`, or a tuple of them) — required,
- `field(...)` for anything with constraints,
- or the dict form `{"type": ..., "schema": {...}}` for nested dicts.

`field()` arguments: `types`, `default`, `minimum`, `maximum`, `min_length`,
`max_length`, `pattern` (regex, fullmatch), `choices`, `schema` (nested),
`items` (element spec for lists).

Numeric bounds (`minimum`/`maximum`) are **exclusive**: a value equal to the
bound is rejected. `field(int, minimum=1, maximum=65535)` accepts 2–65534,
not 1 or 65535. String length bounds work the same way (`min_length`/
`max_length` are exclusive character counts).

## Environment-variable substitution

String values may contain `${VAR}` placeholders, resolved from the process
environment (or any mapping/callable passed as `env`) before validation runs:

```python
import os
from configkit import loads

cfg = loads('{"dsn": "${DB_USER}:${DB_PASS}@${HOST:localhost}"}',
            {"dsn": str}, env=os.environ)
# ${DB_USER} and ${DB_PASS} must be set; ${HOST:localhost} falls back if unset
```

Unset variables without a default raise `EnvError` — a typo'd name fails loudly
rather than leaking through as an empty string.

The CLI can take those variables from an explicit file instead of the ambient
environment, which keeps CI runs reproducible regardless of what the runner
happens to have exported:

```bash
# vars.env:  KEY=VALUE lines, # comments and blank lines allowed,
#            quoted values stripped, export FOO=bar accepted
python -m configkit config.yaml --schema schema.yaml --env-file vars.env
```

File variables win over the ambient environment for any name present in both;
a placeholder missing from both still fails (exit 1).

## CLI checker

Validate a config file against a schema from the command line (CI-friendly):

```bash
python -m configkit config.yaml --schema schema.yaml   # or .json / .toml — inferred by extension
# exit 0 + "config.yaml: OK" on success
# exit 1 + one line per problem on stderr on failure
```

A failing file reports *every* problem in one run, not just the first: each
failing key gets its own `<key>: <message>` line (nested sections included),
ordered by schema key with unknown keys last — fix them all without re-running
once per typo. A document that cannot be parsed at all (bad JSON/YAML) or a
`${VAR}` placeholder with no value still produces a single file-level line.

The schema file is JSON or YAML; type names are written as strings (`"int"`,
`"str"`, ...) and resolved automatically. The `check` subcommand is optional —
omitting it runs the same check.

For machine consumption, `--json` prints a single JSON object on stdout
(`{"file", "ok", "problems"}`) instead of the human-readable lines; exit codes
are unchanged, so `configkit ... --json | jq -e .ok` works in CI:

```bash
python -m configkit config.yaml --schema schema.yaml --json
# {"file": "...", "ok": false, "problems": ["port: expected int, got str"]}
```

### Checking only some keys (`--keys`)

A full-schema run rejects *any* key the schema doesn't know about — right for
a complete config file, wrong for a sparse override that deliberately carries
only a handful of keys. `--keys` narrows the check to the listed schema keys;
their constraints (bounds, patterns, choices, nested schemas) still apply, but
every other key in the file is ignored:

```bash
# override.yaml contains just {"host": "prod.example.com"}
python -m configkit override.yaml --schema schema.yaml --keys host
# override.yaml: OK   (exit 0) — the missing 'port' and 'debug' are not your problem here

python -m configkit override.yaml --schema schema.yaml --keys host,port
# port: required key is missing   (exit 1) — a listed key you must satisfy
```

A `--keys` name that does not exist in the schema fails with one file-level
line (`no such key(s) in schema: ...`) so a typo'd override name cannot pass
silently. The filter applies to every file in a multi-file batch and composes
with `--json` and `--env-file`; omitting it leaves the historical full-schema
behaviour byte-for-byte unchanged.

The suppression is scoped to the top level only: unlisted keys — whether they
exist in the schema or not — are ignored, but a *listed* key is validated
exactly as before, including nested sections (a typo inside a listed `db`
section still fails with `db: unknown key(s): ...`). So checking a sparse
override never produces false negatives for what you asked to check.

## Merging config files

Layer a base config with overrides (12-factor style): later files win, dicts
merge key-by-key, everything else replaces:

```bash
python -m configkit merge base.yaml overrides.yaml            # -> JSON on stdout
python -m configkit merge base.yaml overrides.yaml --format yaml
python -m configkit merge a.json b.json c.json                # left to right
```

Nested sections combine instead of clobbering (`db.pool` from the override
keeps `db.user` from the base); lists and scalars are replaced wholesale.
Exit 0 on success, 1 (with one line per problem) if any file is missing or
malformed — so it slots into a deploy pipeline as-is.

## Diffing two config files

Print what changed between a base and an override as a compact, one-line-per-
change list (`added` / `removed` / `replaced`, dotted paths for nested keys):

```bash
python -m configkit diff base.yaml deployed.yaml
# host: replaced (old -> new)
# timeout: removed (30)
# debug: added (True)
# 3 change(s)
```

The left file is the base and the right file the override — same argument
order as `merge`. Identical files print a single "are identical" line.
Exit 0 on success, 1 if either file is missing or malformed.

## Looking up a value (`get`)

Print the value at a dotted path, for scripting and tab-completion pipelines:

```bash
python -m configkit get config.yaml db.host
# localhost
python -m configkit get config.yaml server.tls.0   # list members by index
```

Strings print bare (no quotes), so `configkit get cfg.yaml db.host | xargs ...`
composes directly with other tools; numbers, booleans and containers use a
compact `repr`-style form, and `null` stands for JSON/YAML null. A path that
does not resolve — missing key, out-of-range index, or descending into a
scalar — exits 1 with one line on stderr naming the file and the failing
segment:

```bash
python -m configkit get config.yaml nope.host
# config.yaml: no key 'nope.host' (missing segment 'nope')   # exit 1
```

The path syntax is exactly what `keys` prints, so `keys` output pipes straight
back into `get`.

## Errors

- `ConfigError` — file missing, bad JSON/YAML syntax, wrong top-level type.
- `ValidationError` — value failed a constraint; carries the dotted `path`
  (e.g. `"db.pool_size"`) and a human-readable message.

## Tests

```bash
pip install pytest
python -m pytest tests/ -q
```

## Why another config lib?

Because `os.environ.get("PORT")` and `int(cfg.get("port"))` are a one-line
bug away from a 3am deploy. configkit is deliberately small: one idea —
*validate once at the door, then never doubt your values again*.
