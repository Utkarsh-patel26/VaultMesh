import json

import pytest

from scripts import strings


def test_collect(tmp_path):
    pytest.importorskip("tree_sitter_javascript")
    (tmp_path / "test.js").write_text('button("Hello", cb); toast(`Moved ${n} files`); fetch("/api/list")')
    assert set(strings.collect(tmp_path)) == {"Hello", "Moved {0} files"}
    assert strings.missing(["Moved {0} files"], {"Moved {0} files": "Moved"}) == ["Moved {0} files"]


def test_catalogues():
    pytest.importorskip("tree_sitter_javascript")
    actual = strings.collect()
    for lang in ("en", "hi"):
        file = strings.LANG / f"{lang}.json"
        missing = strings.missing(actual, json.loads(file.read_text("utf8")))
        assert not missing, json.dumps(missing)


def test_audited_actions_have_words():
    from vaultmesh.notices import AUDITED
    page = strings.LANG.parents[2].joinpath("vaultmesh/web/app.js").read_text("utf8")
    labels = page[page.index("const DID"):page.index("function accessTile")]
    assert not [x for x in AUDITED if f"{x}: \"" not in labels]
