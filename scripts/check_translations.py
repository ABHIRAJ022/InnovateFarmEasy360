from __future__ import annotations

import re
import sys
import ast
from gettext import translation
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
LOCALE_DIR = BASE_DIR / "locale"
LANGUAGES = ("hi", "gu")
DOMAINS = ("django", "djangojs")
PAGE_TEXT = (
    "Join your community",
    "Marketplace",
    "Create your account",
)


def audit_catalog(language: str, domain: str) -> list[str]:
    path = LOCALE_DIR / language / "LC_MESSAGES" / f"{domain}.po"
    if not path.exists():
        return [f"{path.relative_to(BASE_DIR)} is missing"]

    fuzzy_count = 0
    empty_count = 0
    for block in path.read_text(encoding="utf-8").split("\n\n"):
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        current = None
        for line in block.splitlines():
            if line.startswith("msgid "):
                current = "msgid"
                fields[current] = ast.literal_eval(line[6:])
            elif line.startswith("msgid_plural "):
                current = "msgid_plural"
                fields[current] = ast.literal_eval(line[13:])
            elif line.startswith("msgstr "):
                current = "msgstr"
                fields[current] = ast.literal_eval(line[7:])
            elif line.startswith("msgstr["):
                current = line.split("]", 1)[0] + "]"
                fields[current] = ast.literal_eval(line.split(" ", 1)[1])
            elif line.startswith('"') and current:
                fields[current] += ast.literal_eval(line)
            elif line.startswith("#"):
                continue
        msgid = fields.get("msgid", "")
        translations = [
            value for field, value in fields.items()
            if field == "msgstr" or field.startswith("msgstr[")
        ]
        if msgid and not all(translations):
            empty_count += 1
        if msgid and re.search(r"^#,.*\bfuzzy\b", block, re.MULTILINE):
            fuzzy_count += 1

    errors = []
    if fuzzy_count:
        errors.append(f"{path.relative_to(BASE_DIR)}: {fuzzy_count} fuzzy entries")
    if empty_count:
        errors.append(f"{path.relative_to(BASE_DIR)}: {empty_count} empty translations")
    if domain == "django":
        catalog = translation(domain, localedir=LOCALE_DIR, languages=[language], fallback=True)
        for source in PAGE_TEXT:
            if catalog.gettext(source) == source:
                errors.append(f"{language} page text is untranslated: {source}")
    return errors


def main() -> int:
    errors = [
        error
        for language in LANGUAGES
        for domain in DOMAINS
        for error in audit_catalog(language, domain)
    ]
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Hindi and Gujarati catalogs are complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
