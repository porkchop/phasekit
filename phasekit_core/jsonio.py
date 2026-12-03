"""jq-compatible JSON I/O.

Every record the bash loop wrote went through `jq` (pretty, 2-space indent,
keys in insertion order, UTF-8 kept, control characters and DEL escaped) and
was read back with `jq -r` (strings raw, everything else as JSON). These are
the two halves, so a record the core writes is byte-identical to the one the
bash wrote and a value the core reads is the string the bash compared.
"""

import json


def dumps(obj):
    """`jq .` output (without the trailing newline).

    C1-DEVIATION 5: invalid UTF-8 is kept as raw bytes (jq wrote U+FFFD);
    integers past 2^53 and float spellings follow Python's json.
    C1 stage 4 (review L2): a float out of JSON's range (inf/nan — `1E400`
    read back) raises ValueError instead of writing `Infinity`, which is not
    JSON; every writer's existing failure path (the WARN, the file left as it
    was) takes it.
    """
    s = json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)
    return s.replace("\x7f", "\\u007f")


def dumps_c(obj):
    """`jq -c .` output."""
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return s.replace("\x7f", "\\u007f")


def write(path, obj):
    """`jq ... > path`. The text is made before the file is opened, so a
    value dumps() refuses (L2) leaves the file as it was."""
    text = dumps(obj) + "\n"
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write(text)


def load(path):
    """Parse a JSON file; None when absent, empty or invalid (the bash's
    `jq ... 2>/dev/null || ...` fallbacks)."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as fh:
            text = fh.read()
    except OSError:
        return None
    return loads(text)


def loads(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        # jq accepts a stream of values; the loop only ever read the first
        try:
            dec = json.JSONDecoder()
            v, _ = dec.raw_decode(text.lstrip())
            return v
        except ValueError:
            return None


def is_object_file(path):
    """`jq -e 'type == "object"' path`."""
    return isinstance(load(path), dict)


def raw(v):
    """`jq -r` rendering of one value."""
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list)):
        return dumps(v)
    return json.dumps(v)


def alt(v, default):
    """jq's `v // default`: null and false fall through."""
    return default if v is None or v is False else v


def get(obj, *path):
    """`.a.b.c` with jq's null propagation (None for any missing link)."""
    cur = obj
    for k in path:
        if isinstance(cur, dict):
            cur = cur.get(k)
        else:
            return None
    return cur


def field_r(path_file, key, default=""):
    """`jq -r '.key // empty' file` → the string, `default` when absent/null/false
    or the file is unreadable."""
    obj = load(path_file)
    if not isinstance(obj, dict):
        return default
    v = obj.get(key)
    if v is None or v is False:
        return default
    return raw(v)


def tostring(v):
    """jq `tostring`."""
    if isinstance(v, str):
        return v
    return dumps_c(v)
