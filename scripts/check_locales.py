#!/usr/bin/env python3
"""Check or compile NANDE GNU gettext catalogs without external gettext tools.

python scripts/check_locales.py --compile [--audit-marked]
python scripts/check_locales.py [--audit-marked]
"""

import argparse
import ast
import gettext
import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

PO_FIELD = re.compile(r"^(msgctxt|msgid_plural|msgid|msgstr(?:\[\d+\])?)\s+(.+)$")
NAMED_PLACEHOLDER = re.compile(r"%\(([^)]+)\)[#0 .+\-\d]*[diouxXeEfFgGcrsa]")
CALL_FIELDS = {
    "_": ("msgid",),
    "gettext": ("msgid",),
    "gettext_lazy": ("msgid",),
    "gettext_noop": ("msgid",),
    "pgettext": ("msgctxt", "msgid"),
    "pgettext_lazy": ("msgctxt", "msgid"),
    "ngettext": ("msgid", "msgid_plural"),
    "ngettext_lazy": ("msgid", "msgid_plural"),
    "npgettext": ("msgctxt", "msgid", "msgid_plural"),
    "npgettext_lazy": ("msgctxt", "msgid", "msgid_plural"),
}
TEMPLATE_CALL = re.compile(r"\b(_|gettext|pgettext|ngettext|npgettext)\(")
PY_STRING = re.compile(r"""\s*(u?(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"))\s*,?""")
EXCLUDED_PARTS = {
    "node_modules",
    "migrations",
    "tests",
    "__pycache__",
    "staticfiles",
    "media",
    "locale",
}


@dataclass
class Entry:
    line: int
    values: dict[str, str] = field(default_factory=dict)
    flags: set[str] = field(default_factory=set)


def _literal(raw, path, number):
    try:
        value = ast.literal_eval(raw)
    except (ValueError, SyntaxError) as exc:
        raise ValueError(f"{path}:{number}: invalid PO string {raw}") from exc
    if not isinstance(value, str) or "\x00" in value or "\x04" in value:
        raise ValueError(f"{path}:{number}: expected text without reserved separators")
    return value


def read_po(path):
    entries = []
    current = Entry(1)
    active_field = None
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line:
            if current.values:
                entries.append(current)
            current = Entry(number + 1)
            active_field = None
            continue
        if line.startswith("#"):
            # A comment starts the next entry if the preceding translation is complete.
            if any(key.startswith("msgstr") for key in current.values):
                entries.append(current)
                current = Entry(number)
                active_field = None
            if line.startswith("#,"):
                current.flags.update(flag.strip() for flag in line[2:].split(","))
            continue
        match = PO_FIELD.match(line)
        if match:
            name, literal = match.groups()
            if name in ("msgctxt", "msgid") and "msgid" in current.values:
                entries.append(current)
                current = Entry(number)
            if name in current.values:
                raise ValueError(f"{path}:{number}: duplicate PO field {name}")
            current.values[name] = _literal(literal, path, number)
            active_field = name
        elif line.startswith('"') and active_field:
            current.values[active_field] += _literal(line, path, number)
        else:
            raise ValueError(f"{path}:{number}: unrecognized PO line {line!r}")
    if current.values:
        entries.append(current)
    return entries


def _message_key(values):
    key = values["msgid"]
    if "msgctxt" in values:
        key = values["msgctxt"] + "\x04" + key
    return key


def validated_messages(path):
    """Return GNU MO messages, Python gettext semantic catalog, and source keys."""
    entries = read_po(path)
    headers = [
        e.values.get("msgstr", "")
        for e in entries
        if e.values.get("msgid") == "" and "msgctxt" not in e.values
    ]
    if len(headers) != 1 or not re.search(r"charset=UTF-8", headers[0], re.I):
        raise ValueError(f"{path}: exactly one UTF-8 header is required")
    plural_match = re.search(r"nplurals\s*=\s*(\d+)", headers[0])
    plural_count = int(plural_match.group(1)) if plural_match else 0
    messages = {}
    runtime = {}
    source_keys = set()
    for entry in entries:
        values = entry.values
        context = f"{path}:{entry.line}"
        if "msgid" not in values:
            raise ValueError(f"{context}: msgid missing")
        if "fuzzy" in entry.flags:
            raise ValueError(f"{context}: fuzzy entry {values['msgid']!r}")
        key = _message_key(values)
        source = values["msgid"]
        plural = values.get("msgid_plural")
        if key in source_keys:
            raise ValueError(f"{context}: duplicate source {key!r}")
        source_keys.add(key)
        if plural is None:
            if "msgstr" not in values or not values["msgstr"]:
                raise ValueError(f"{context}: untranslated {source!r}")
            target = values["msgstr"]
            if Counter(NAMED_PLACEHOLDER.findall(source)) != Counter(
                NAMED_PLACEHOLDER.findall(target)
            ):
                raise ValueError(f"{context}: named placeholders differ in {source!r}")
            messages[key] = target
            runtime[key] = target
            continue
        if not plural_count or plural_count > 10:
            raise ValueError(f"{context}: invalid or missing nplurals header")
        expected = {f"msgstr[{i}]" for i in range(plural_count)}
        actual = {field for field in values if field.startswith("msgstr")}
        if expected != actual:
            raise ValueError(f"{context}: expected all plural forms {sorted(expected)}")
        translated = []
        for i in range(plural_count):
            target = values[f"msgstr[{i}]"]
            if not target:
                raise ValueError(f"{context}: untranslated plural form {i} of {source!r}")
            # A language may omit the number in its singular form, even when source
            # singular/plural forms differ. Permit either source's placeholders.
            target_vars = Counter(NAMED_PLACEHOLDER.findall(target))
            if target_vars not in (
                Counter(NAMED_PLACEHOLDER.findall(source)),
                Counter(NAMED_PLACEHOLDER.findall(plural)),
            ):
                raise ValueError(f"{context}: plural placeholders differ in {source!r}")
            translated.append(target)
            runtime[(key, i)] = target
        messages[key + "\x00" + plural] = "\x00".join(translated)
    return messages, runtime, source_keys


def compile_mo(messages):
    """Build portable little-endian revision-0 GNU gettext MO bytes."""
    originals = [key.encode("utf-8") for key in sorted(messages)]
    translations = [messages[key].encode("utf-8") for key in sorted(messages)]
    count = len(originals)
    orig_table_offset = 28
    trans_table_offset = orig_table_offset + count * 8
    offset = trans_table_offset + count * 8
    orig_table = bytearray()
    trans_table = bytearray()
    data = bytearray()
    for item in originals:
        orig_table.extend(struct.pack("<2I", len(item), offset + len(data)))
        data.extend(item + b"\0")
    for item in translations:
        trans_table.extend(struct.pack("<2I", len(item), offset + len(data)))
        data.extend(item + b"\0")
    header = struct.pack("<7I", 0x950412DE, 0, count, orig_table_offset, trans_table_offset, 0, 0)
    return bytes(header + orig_table + trans_table + data)


def _marked_key(name, arguments):
    fields = CALL_FIELDS[name]
    if len(arguments) < len(fields) or not all(
        isinstance(v, str) for v in arguments[: len(fields)]
    ):
        return None
    return _message_key(dict(zip(fields, arguments[: len(fields)], strict=True)))


def _python_messages(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = (
            node.func.id
            if isinstance(node.func, ast.Name)
            else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
        )
        if name not in CALL_FIELDS:
            continue
        args = [v.value if isinstance(v, ast.Constant) else None for v in node.args]
        key = _marked_key(name, args)
        if key:
            yield key


def _template_messages(path):
    # Django's own template-to-gettext conversion preserves blocktranslate
    # (trimmed, context, variables and all plural forms) exactly.
    from django.utils.translation import templatize

    converted = templatize(path.read_text(encoding="utf-8"))
    for call in TEMPLATE_CALL.finditer(converted):
        name = call.group(1)
        offset = call.end()
        args = []
        for _ in CALL_FIELDS[name]:
            value = PY_STRING.match(converted, offset)
            if not value:
                break
            args.append(ast.literal_eval(value.group(1)))
            offset = value.end()
        key = _marked_key(name, args)
        if key:
            yield key


def audit_marked(root, keys):
    marked = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if any(part.startswith(".") or part in EXCLUDED_PARTS for part in relative.parts):
            continue
        if (
            path.suffix not in (".py", ".html")
            or path.name.startswith("test_")
            or path.name == "tests.py"
        ):
            continue
        messages = _python_messages(path) if path.suffix == ".py" else _template_messages(path)
        for key in messages:
            marked.setdefault(key, []).append(str(relative))
    missing = {key: paths for key, paths in marked.items() if key not in keys}
    if missing:
        detail = "\n".join(
            f"{key!r}: {', '.join(paths[:3])}" for key, paths in sorted(missing.items())
        )
        raise ValueError(f"{len(missing)} marked messages missing from the catalog:\n{detail}")
    print(f"Marked translation coverage: {len(marked)}/{len(marked)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--compile", action="store_true", help="regenerate stable .mo bytes")
    parser.add_argument(
        "--audit-marked",
        action="store_true",
        help="audit marked Python/template msgids (needs Django)",
    )
    args = parser.parse_args()
    root = args.root.resolve()
    catalogs = sorted((root / "locale").glob("*/LC_MESSAGES/*.po"))
    if not catalogs:
        parser.error(f"No gettext catalogs found in {root / 'locale'}")
    try:
        for path in catalogs:
            messages, expected, keys = validated_messages(path)
            mo = path.with_suffix(".mo")
            if args.compile:
                mo.write_bytes(compile_mo(messages))
            with mo.open("rb") as handle:
                catalog = gettext.GNUTranslations(handle)
            # Compare semantic content, not GNU msgfmt's incidental hash table.
            if catalog._catalog != expected:
                raise ValueError(f"{mo}: compiled catalog does not match {path}")
            print(f"{path.relative_to(root)}: {len(messages) - 1} complete, .mo verified")
            if args.audit_marked and path.name == "django.po" and path.parent.parent.name == "ru":
                audit_marked(root, keys)
    except (ValueError, OSError, SyntaxError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
