"""Preview basename changes. All dates are supplied by the caller."""

import re
import unicodedata
from collections import Counter
from os.path import splitext


def _fold(name):
    return unicodedata.normalize("NFC", name).casefold()


def _invalid(name):
    return (not name.strip() or name.endswith((" ", ".")) or len(name) > 255
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.fullmatch(r"con|aux|prn|nul|com[1-9]|lpt[1-9]", name.split(".")[0], re.I))


def preview(names, rule, existing=()):
    names = list(names)
    mode = rule["kind"]
    targets = []
    pattern = re.compile(rule["find"]) if mode == "regex" else None
    for index, name in enumerate(names):
        stem, ext = splitext(name) if rule.get("keep_extension", True) else (name, "")
        match mode:
            case "replace":
                stem = stem.replace(rule["find"], rule.get("replace", ""))
            case "regex":
                stem = pattern.sub(rule.get("replace", ""), stem)
            case "number":
                number = index + int(rule.get("start", 1))
                stem = rule.get("prefix", "") + str(number).zfill(min(12, rule.get("width", 3))) + "_" + stem
            case "date":
                stamp = (rule["dates"][index] if "dates" in rule else rule["date"]).strftime(rule.get("format", "%Y-%m-%d"))
                stem = stamp + "_" + stem
            case "case":
                stem = {"upper": str.upper, "lower": str.lower, "title": str.title}[rule["case"]](stem)
            case _:
                raise ValueError("Unknown rename rule")
        targets.append(stem + ext)
    counts = Counter(map(_fold, targets))
    occupied = set(map(_fold, existing)) - set(map(_fold, names))
    result = []
    for old, new in zip(names, targets, strict=True):
        reason = None
        if _invalid(new):
            reason = "Invalid name"
        elif counts[_fold(new)] > 1 or _fold(new) in occupied:
            reason = "Name already used"
        result.append(dict(old=old, new=new, conflict=reason))
    return result
