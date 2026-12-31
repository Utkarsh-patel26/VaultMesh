"""Collect interface copy without running JS. Run from a checkout with the core worktree."""

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "vaultmesh/web"
CORE = ROOT / ".claude/worktrees/core/vaultmesh/web"
LANG = WEB / "languages"


def _walk(node):
    yield node
    for child in node.named_children:
        yield from _walk(child)


def _literal(node):
    value = node.text.decode()
    if node.type == "string":
        return ast.literal_eval(value)
    start = node.start_byte
    raw = node.text
    expressions = [x for x in node.named_children if x.type == "template_substitution"]
    for i, child in reversed(list(enumerate(expressions))):
        raw = raw[:child.start_byte - start] + f"{{{i}}}".encode() + raw[child.end_byte - start:]
    return raw[1:-1].decode().replace("\\n", "\n")


def _visible(s, node):
    value = re.sub(r"\{\d+\}", "", s).strip()
    if not re.search("[A-Za-z]", value):
        return False
    if value.startswith(("/api", "/web", "http", "ws:", "#", "./", "data:", "tag:", "var(", "^(", "video/")):
        return False
    if value in {"BUTTON", "noopener noreferrer"} or re.fullmatch(r"[a-z0-9]+(?: [a-z0-9]+){4,}", value):
        return False
    if value in {"GET", "POST", "PUT", "Content-Type", "Enter", "Escape", "Backspace",
                 "ArrowLeft", "ArrowRight", "ArrowDown", "ArrowUp", "Tab", "DeleteKey"}:
        return False
    if re.search(r"\s", value) or value[0].isupper() or value.endswith((".", "?", "!")):
        return True
    context = node.parent.text[:48].decode(errors="ignore")
    if node.parent.type == "arguments":
        call = node.parent.parent.child_by_field_name("function")
        if call and call.text == b"count":
            return True
    return bool(re.match(r'(?:title|placeholder|label|text|ok):', context))


def collect(folder=None):
    import tree_sitter_javascript
    from tree_sitter import Language, Parser

    parser = Parser(Language(tree_sitter_javascript.language()))
    result = {}
    folder = folder or (CORE if CORE.is_dir() else WEB)
    for path in sorted(folder.glob("*.js")):
        root = parser.parse(path.read_bytes()).root_node
        if root.has_error:
            raise ValueError(f"Check JavaScript syntax in {path.name}")
        for node in _walk(root):
            if node.type in ("string", "template_string"):
                value = _literal(node)
                if _visible(value, node):
                    result.setdefault(value, f"{path.name}:{node.start_point.row + 1}")
    return result


def missing(strings, catalogue):
    return [s for s in strings if not catalogue.get(s) or
            sorted(re.findall(r"\{\d+\}", s)) != sorted(re.findall(r"\{\d+\}", catalogue[s]))]


def main():
    strings = collect()
    if "--collect" in sys.argv:
        print(json.dumps(list(strings)))
        return 0
    count = 0
    for language in ("en", "hi"):
        data = json.loads((LANG / f"{language}.json").read_text("utf8"))
        gaps = missing(strings, data)
        for s in gaps:
            print(language, strings[s], json.dumps(s))
        print(f"{language} has {len(gaps)} missing or mismatched texts out of {len(strings)}")
        count += len(gaps)
    return int(bool(count))


if __name__ == "__main__":
    sys.exit(main())
