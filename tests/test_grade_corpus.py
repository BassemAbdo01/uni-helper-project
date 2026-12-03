"""Every grade pattern, through the real engine.

`tests/golden/` pins the two real courses that exposed the bugs; this pins the
PATTERNS, so a fix cannot pass by recognising those courses. The cases live in
`tests/corpus/` and are picked up automatically.
"""
import importlib
import os
import pkgutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests.corpus as corpus_pkg
from tests.gradecases import CHECKERS, check_all, install


def _load():
    found = []
    for mod in pkgutil.iter_modules(corpus_pkg.__path__):
        module = importlib.import_module("tests.corpus." + mod.name)
        found.extend(getattr(module, "CASES", []))
    assert found, "no corpus cases found"
    slugs = [c["slug"] for c in found]
    assert len(slugs) == len(set(slugs)), "duplicate slug in the corpus"
    return sorted(found, key=lambda c: c["slug"])


CASES = _load()
IDS = [c["slug"] for c in CASES]


@pytest.fixture()
def loaded(client, request):
    import app as nexora
    return install(client, nexora, request.param)


@pytest.mark.parametrize("loaded", CASES, ids=IDS, indirect=True)
def test_the_pattern_comes_out_right(loaded):
    case, result = loaded["case"], loaded["result"]
    assert not loaded["error"], loaded["error"]
    problems = check_all(case, result)
    assert not problems, case["title"] + "\n  - " + "\n  - ".join(problems)
