"""The README's walkthrough ("The demo, call by call") as data: its steps, read from the README itself, and the check
of one step's result against what the README says it returns. Used by tests/test_walkthrough.py.

The walkthrough lies between ``<!-- walkthrough:start -->`` and ``<!-- walkthrough:end -->``. A step is a numbered
line holding one call in backticks, ``N. `tool {json arguments}` ``, and a line ``returns: `clause`, `clause` ``.
A clause is ``PATH OP VALUE``: PATH is dotted keys with ``[i]`` (one item) or ``[*]`` (every item); OP is ``==``,
``has`` (a list or text holds the value), ``startswith`` or ``>=``; VALUE is JSON. A string ``"$N.PATH"``, in the
arguments or as a VALUE, is that PATH of step N's result.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

README = Path(__file__).resolve().parent.parent / "README.md"
_STEP = re.compile(r"^(\d+)\. `(\w+) (\{.*\})`")
_RETURNS = re.compile(r"^\s+returns: (.*)$")
_CLAUSE = re.compile(r"^(\S+) (==|has|startswith|>=) (.+)$")
_REF = re.compile(r"^\$(\d+)\.(.+)$")


def steps(readme: Path = README) -> list[dict]:
    """``[{n, tool, arguments, expect: [(path, op, value)]}]`` in README order."""
    text = readme.read_text(encoding="utf-8")
    body = text.split("<!-- walkthrough:start -->", 1)[1].split("<!-- walkthrough:end -->", 1)[0]
    out: list[dict] = []
    for line in body.splitlines():
        m = _STEP.match(line)
        if m:
            out.append({"n": int(m.group(1)), "tool": m.group(2), "arguments": json.loads(m.group(3)), "expect": []})
            continue
        r = _RETURNS.match(line)
        if r and out:
            for clause in re.findall(r"`([^`]+)`", r.group(1)):
                c = _CLAUSE.match(clause)
                if not c:
                    raise ValueError(f"step {out[-1]['n']}: not a clause: {clause!r}")
                out[-1]["expect"].append((c.group(1), c.group(2), json.loads(c.group(3))))
    if [s["n"] for s in out] != list(range(1, len(out) + 1)):
        raise ValueError("the walkthrough's steps are not numbered 1, 2, 3, ...")
    return out


def get(obj: Any, path: str) -> Any:
    """``path`` of ``obj`` (``a.b[0].c``, ``a[*].name``)."""
    parts = re.findall(r"[^.\[\]]+|\[\d+\]|\[\*\]", path)
    cur: Any = obj
    for i, p in enumerate(parts):
        if p == "[*]":
            rest = "".join(x if x.startswith("[") else "." + x for x in parts[i + 1:]).lstrip(".")
            return [get(x, rest) if rest else x for x in cur]
        cur = cur[int(p[1:-1])] if p.startswith("[") else cur[p]
    return cur


def resolve(value: Any, results: dict[int, dict]) -> Any:
    """Replace every ``"$N.PATH"`` string in ``value`` by step N's result at PATH."""
    if isinstance(value, str):
        m = _REF.match(value)
        return get(results[int(m.group(1))], m.group(2)) if m else value
    if isinstance(value, list):
        return [resolve(v, results) for v in value]
    if isinstance(value, dict):
        return {k: resolve(v, results) for k, v in value.items()}
    return value


def failures(step: dict, result: dict, results: dict[int, dict]) -> list[str]:
    """Each clause of ``step`` that ``result`` does not satisfy (empty: the documented output matches)."""
    bad = []
    for path, op, raw in step["expect"]:
        want = resolve(raw, results)
        try:
            got = get(result, path)
        except (KeyError, IndexError, TypeError):
            bad.append(f"{path}: not in the result")
            continue
        if op == "==":
            ok = got == want
        elif op == "has":
            ok = want in got
        elif op == "startswith":
            ok = isinstance(got, str) and got.startswith(want)
        else:
            ok = got >= want
        if not ok:
            bad.append(f"{path} {op} {json.dumps(want)}: got {json.dumps(got)[:300]}")
    return bad
