"""Text-quality validation for a book's per-section Markdown files (text/*.md).

Read-only: it reports and never modifies the book or the book-skills checkout. For
every readable file it runs three checks:

1. Invisible characters (the INVISIBLE_CHARS table) and control characters (Unicode
   category Cc other than newline, tab and carriage return) -- in every language.
2. Script mixing inside one word, with a per-language rule (SCRIPT_MIX_RULES):
   ru -- a Latin lookalike letter inside a Cyrillic word (the original rule);
   en -- any word that mixes Latin and Cyrillic letters.
3. Spelling with the language's engine (SPELLCHECK_BACKENDS): pymorphy3 for ru,
   pyspellchecker for en. Words on the book's allowlist are skipped, ignoring case
   (Unicode casefold).

Recommended use -- one shared book-skills checkout, settings kept with the book:

    python -B <book-skills>/.github/skills/pdf-to-markdown/reference/validate_text_quality.py BOOK_DIR

(-B stops Python itself from caching bytecode, including for modules it imports at
startup, so nothing is written even when the interpreter's environment lives inside
the checkout.) BOOK_DIR holds text/*.md and the book-owned settings file
text-quality.json, e.g.

    {"language": "en", "allowlist": ["Hegel", "Nuremberg"]}

Legacy use: copied as a single file into <project>/scripts/ beside <project>/text/ and
run with no arguments, it checks <project>/text/*.md with the LANGUAGE and KNOWN_OK
constants below (Russian and an empty allowlist, as shipped).

Exit codes:
  0  every check ran for every .md file found (at least one) and nothing was found;
  1  every check ran and something was found (each FINDING line names its file);
  2  validation incomplete -- NOT CHECKED lines say what did not run. Findings from
     the part that did run are still listed. Never a clean result. (A bad command
     line also exits 2, with only argparse's usage and error on stderr.)
"""
from __future__ import annotations

import argparse
import bisect
import functools
import itertools
import json
import re
import stat
import sys
import traceback
import unicodedata
from collections import Counter
from pathlib import Path

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_INCOMPLETE = 2

SETTINGS_FILE = "text-quality.json"
SETTINGS_KEYS = ("language", "allowlist")
SEPARATOR = "=" * 70

# --- legacy single-file configuration (used only when run with NO arguments) --------
# The old copy-into-scripts/ convention: text/ is a sibling of the folder holding this
# file (matching audiobook-from-markdown's REPO_ROOT = parent.parent). When a BOOK_DIR
# argument is given these three constants are ignored; the book's settings file rules.

LANGUAGE = "ru"  # "ru" (morphological, via pymorphy3) or "en" (flat dictionary)
TEXT_DIR = Path(__file__).resolve().parent.parent / "text"
# Proper nouns / domain terms the dictionary doesn't know. Compared case-insensitively,
# so add a name exactly as it appears in the book (e.g. "Пропп").
KNOWN_OK: set[str] = set()

# --- 1. invisible / control character scan (language-agnostic) ----------------------

INVISIBLE_CHARS = {
    "\u200b": "ZERO WIDTH SPACE", "\u200c": "ZERO WIDTH NON-JOINER",
    "\u200d": "ZERO WIDTH JOINER", "\ufeff": "BOM/ZERO WIDTH NO-BREAK SPACE",
    "\u00ad": "SOFT HYPHEN", "\u2060": "WORD JOINER",
    "\u00a0": "NO-BREAK SPACE", "\u2028": "LINE SEPARATOR",
    "\u2029": "PARAGRAPH SEPARATOR",
}


def _visible(snippet: str) -> str:
    """Make a context snippet printable: newlines as \\n, invisible and control
    characters as <U+XXXX>, so a finding stays readable in any log."""
    out = []
    for ch in snippet:
        if ch == "\n":
            out.append("\\n")
        elif ch in INVISIBLE_CHARS or unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            out.append(f"<U+{ord(ch):04X}>")
        else:
            out.append(ch)
    return "".join(out)


def _context(text: str, start: int, end: int) -> str:
    return "..." + _visible(text[max(0, start - 20):end + 20]) + "..."


def _line_finder(text: str):
    """Return line_of(offset) -> 1-based line number. The newline index is built once,
    on the first lookup, so many findings in one file cost one pass over the text."""
    newline_ends: list[int] | None = None

    def line_of(offset: int) -> int:
        nonlocal newline_ends
        if newline_ends is None:
            newline_ends = [m.end() for m in re.finditer("\n", text)]
        return bisect.bisect_right(newline_ends, offset) + 1

    return line_of


# --- 2. homoglyph / script-mixing scan (per language) -------------------------------

# ru: the original rule, unchanged. A word (run of basic Latin/Cyrillic letters) with
# Cyrillic letters and a Latin lookalike, and no Latin letter WITHOUT a Cyrillic twin,
# is almost certainly an OCR/copy-paste error. Words that also contain an unambiguous
# Latin letter are left alone: more likely a deliberate abbreviation or notation.
RU_WORD_RE = re.compile(r"[A-Za-zА-Яа-яёЁ]+")
PRIMARY_SCRIPT_RE = re.compile(r"[а-яА-ЯёЁ]")
OTHER_SCRIPT_LOOKALIKES = set("aAeEoOpPcCxXyYkKmMhHtTiIbBdDgG")


def _ru_words(text: str):
    for m in RU_WORD_RE.finditer(text):
        yield m.start(), m.group()


def _ru_mixed(word: str):
    has_primary = bool(PRIMARY_SCRIPT_RE.search(word))
    lookalikes = [c for c in word if c in OTHER_SCRIPT_LOOKALIKES]
    has_unambiguous_latin = any(
        c.isascii() and c.isalpha() and c not in OTHER_SCRIPT_LOOKALIKES for c in word
    )
    if has_primary and lookalikes and not has_unambiguous_latin:
        return "Latin", lookalikes, "Cyrillic"
    return None


# en: any word that contains both Latin and Cyrillic letters. Words are maximal runs of
# letters of any script, digits, underscore and combining marks (every Unicode category
# M, e.g. U+0301 or U+1AB0), so Cyrillic letters outside the Russian alphabet (і, ј, ѕ,
# һ, ...), letters without a lookalike in the other script, and marks stay inside the word.
def _en_words(text: str):
    start = None
    for i, ch in enumerate(text):
        if ch.isalnum() or ch == "_" or unicodedata.category(ch).startswith("M"):
            if start is None:
                start = i
        elif start is not None:
            yield start, text[start:i]
            start = None
    if start is not None:
        yield start, text[start:]


@functools.lru_cache(maxsize=None)
def _letter_script(ch: str) -> str | None:
    """'Latin', 'Cyrillic' or None, by the letter's Unicode name or else by its NFKD
    base letter, so compatibility forms such as fullwidth U+FF26 or KELVIN SIGN U+212A
    count as Latin. Only classifies; findings show the original characters."""
    if not ch.isalpha():
        return None
    for candidate in (ch, unicodedata.normalize("NFKD", ch)[0]):
        name = unicodedata.name(candidate, "")
        if name.startswith("LATIN "):
            return "Latin"
        if name.startswith("CYRILLIC "):
            return "Cyrillic"
    return None


def _en_mixed(word: str):
    latin = [c for c in word if _letter_script(c) == "Latin"]
    cyrillic = [c for c in word if _letter_script(c) == "Cyrillic"]
    if not (latin and cyrillic):
        return None
    # Report the minority script: the letters most likely to be the intruders.
    if len(cyrillic) <= len(latin):
        return "Cyrillic", cyrillic, "Latin"
    return "Latin", latin, "Cyrillic"


# language -> (word tokenizer yielding (offset, word), judge(word) -> verdict or None)
SCRIPT_MIX_RULES = {"ru": (_ru_words, _ru_mixed), "en": (_en_words, _en_mixed)}


def scan_char_hygiene(text: str, language: str | None) -> list[tuple[int, str]]:
    """Return (line, message) findings. Script mixing is skipped for a language
    without a rule; the caller reports that as NOT CHECKED."""
    line_of = _line_finder(text)
    issues = []
    for ch, name in INVISIBLE_CHARS.items():
        count = text.count(ch)
        if count:
            first = text.index(ch)
            issues.append((line_of(first),
                           f"{count}x {name} (U+{ord(ch):04X}); first: {_context(text, first, first + 1)}"))
    for i, ch in enumerate(text):
        if unicodedata.category(ch) == "Cc" and ch not in "\n\t\r":
            issues.append((line_of(i),
                           f"control char U+{ord(ch):04X} at offset {i}: {_context(text, i, i + 1)}"))
    rule = SCRIPT_MIX_RULES.get(language)
    if rule is not None:
        words, judge = rule
        for start, word in words(text):
            verdict = judge(word)
            if verdict:
                intruder, letters, host = verdict
                codes = " ".join(f"U+{ord(c):04X}" for c in dict.fromkeys(letters))
                issues.append((line_of(start),
                               f"mixed-script word '{word}': {intruder} {codes} among "
                               f"{host} letters: {_context(text, start, start + len(word))}"))
    return issues


# --- 3. spell-check (pluggable backend) ---------------------------------------------

SPELL_WORD_RES = {
    "ru": re.compile(r"[А-Яа-яёЁ]+(?:-[А-Яа-яёЁ]+)*"),
    "en": re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*"),
}
SPELL_ENGINE_PACKAGES = {"ru": "pymorphy3 pymorphy3-dicts-ru", "en": "pyspellchecker"}


def _make_spellcheck_ru():
    """Morphological spell-check for Russian via pymorphy3.

    is_known=True means the lemma is in the dictionary -- never flagged. For
    is_known=False words, pymorphy3's suffix-based guesser still assigns a
    confidence score; a genuine (if rare/archaic) Russian word form typically
    scores much higher than OCR garbage or a typo. Empirically, score < 0.25 is a
    reasonable threshold for "suspicious enough to review" -- tune per corpus.
    """
    import pymorphy3
    morph = pymorphy3.MorphAnalyzer()
    threshold = 0.25

    def check(word: str) -> bool:
        """Return True if `word` should be flagged as suspicious."""
        best = morph.parse(word)[0]
        return not best.is_known and best.score < threshold

    return check


def _make_spellcheck_en():
    """Flat-dictionary spell-check for English via pyspellchecker.

    Adequate for English because inflection is comparatively minimal (a handful of
    surface forms per lemma, not dozens), so a frequency-based word list doesn't
    drown in false positives the way it does for Russian.
    """
    from spellchecker import SpellChecker
    spell = SpellChecker(language="en")

    def check(word: str) -> bool:
        return word in spell.unknown([word])

    return check


SPELLCHECK_BACKENDS = {"ru": _make_spellcheck_ru, "en": _make_spellcheck_en}
SUPPORTED_LANGUAGES = tuple(sorted(SPELLCHECK_BACKENDS))
_ENGINES: dict = {}


def load_spellcheck(language: str):
    """Build (once per process) the language's checker; raises if the engine is missing."""
    if language not in _ENGINES:
        _ENGINES[language] = functools.lru_cache(maxsize=None)(SPELLCHECK_BACKENDS[language]())
    return _ENGINES[language]


def _is_word_char(ch: str) -> bool:
    """A letter or digit of any script, underscore, or a combining mark of any kind
    (Unicode category M), which belongs to the letter before it."""
    return ch.isalnum() or ch == "_" or unicodedata.category(ch)[0] == "M"


def _entry_spans(run: str, entries) -> list[tuple[int, int]]:
    """(start, end) in run of every whole-word occurrence of a casefolded allowlist
    entry, compared by Unicode casefold so that, e.g., Weißkirchberg and WEISSKIRCHBERG
    match either way round. An occurrence must begin and end on character boundaries of
    the run, not inside a character whose casefold is several characters (ß -> ss), and
    must have no word character (see _is_word_char) directly before or after it."""
    starts: dict[int, int] = {}
    ends: dict[int, int] = {}
    parts = []
    pos = 0
    for i, ch in enumerate(run):
        starts[pos] = i
        parts.append(ch.casefold())
        pos += len(parts[-1])
        ends[pos] = i + 1
    folded = "".join(parts)
    spans = []
    for entry in entries:
        k = folded.find(entry)
        while k >= 0:
            start, end = starts.get(k), ends.get(k + len(entry))
            if (start is not None and end is not None
                    and not (start > 0 and _is_word_char(run[start - 1]))
                    and not (end < len(run) and _is_word_char(run[end]))):
                spans.append((start, end))
            k = folded.find(entry, k + 1)
    return spans


def _allowlist_cover(text: str, allowlist):
    """Return covered(start, end) -> True if text[start:end] lies inside a whole-word
    occurrence of an allowlist entry (see _entry_spans). Entries contain no whitespace,
    so an occurrence lies inside one whitespace-free run of the text: only the run
    around a queried word is casefolded, once per distinct run, and queries made in
    text order look at each run once."""
    entries = sorted({w.casefold() for w in allowlist if w})
    by_run: dict[str, tuple[list[int], list[int]]] = {}
    # The last run looked at: its start and end in text, the starts of its occurrences
    # in run order, and the furthest end among the occurrences up to each one.
    current = [0, 0, [], []]

    def covered(start: int, end: int) -> bool:
        if not entries:
            return False
        if not (current[0] <= start and end <= current[1]):
            lo, hi = start, end
            while lo > 0 and not text[lo - 1].isspace():
                lo -= 1
            while hi < len(text) and not text[hi].isspace():
                hi += 1
            run = text[lo:hi]
            if run not in by_run:
                spans = sorted(_entry_spans(run, entries))
                by_run[run] = ([a for a, _ in spans],
                               list(itertools.accumulate((b for _, b in spans), max)))
            current[:] = lo, hi, *by_run[run]
        i = bisect.bisect_right(current[2], start - current[0]) - 1
        return i >= 0 and current[3][i] >= end - current[0]

    return covered


def spell_check(text: str, language: str, is_suspicious, allowlist) -> tuple[Counter, dict, int]:
    """Return (suspicious word counts, first line per word, number of words examined).

    Words of three or more letters in the language's alphabet are examined. A word is
    skipped if it equals an allowlist entry, compared case-insensitively (both sides
    casefolded), or -- checked only for words the engine flags -- lies inside a
    whole-word occurrence of an entry in the text, compared by Unicode casefold (so
    "Brontë" covers the fragment "bront", and "WEISSKIRCHBERG" covers the "kirchberg"
    of "Weißkirchberg" but not a separate "kirchberg")."""
    allowed = {w.casefold() for w in allowlist}
    covered = _allowlist_cover(text, allowlist)
    line_of = _line_finder(text)
    suspicious: Counter = Counter()
    first_line: dict = {}
    examined = 0
    for m in SPELL_WORD_RES[language].finditer(text):
        word = m.group()
        if len(word) <= 2:
            continue
        examined += 1
        word = word.lower()
        if word.casefold() in allowed or not is_suspicious(word):
            continue
        if covered(m.start(), m.end()):
            continue
        suspicious[word] += 1
        if word not in first_line:
            first_line[word] = line_of(m.start())
    return suspicious, first_line, examined


# --- book settings ------------------------------------------------------------------

class SettingsError(ValueError):
    """The book's settings file is missing or invalid; nothing was checked."""


def load_settings(path: Path) -> tuple[str, list[str]]:
    """Read BOOK_DIR/text-quality.json -> (language, allowlist). Unknown keys are
    rejected so that a misspelled key cannot be silently ignored."""
    example = '{"language": "ru", "allowlist": ["Пропп"]}'
    if not path.is_file():
        raise SettingsError(f"book settings file not found: {path} -- create it, e.g. {example}")
    try:
        data = json.loads(path.read_bytes().decode("utf-8-sig"))
    except OSError as e:
        raise SettingsError(f"cannot read {path}: {e}") from None
    except UnicodeDecodeError as e:
        raise SettingsError(f"{path} is not valid UTF-8: {e.reason} at byte {e.start}") from None
    except json.JSONDecodeError as e:
        raise SettingsError(f"{path} is not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold a JSON object such as {example}")
    unknown = sorted(set(data) - set(SETTINGS_KEYS))
    if unknown:
        raise SettingsError(f"{path}: unknown setting(s) {', '.join(map(repr, unknown))}; "
                            f"allowed: {', '.join(SETTINGS_KEYS)}")
    language = data.get("language")
    if not isinstance(language, str):
        raise SettingsError(f'{path}: "language" is required, one of: {", ".join(SUPPORTED_LANGUAGES)}')
    allowlist = data.get("allowlist", [])
    if not isinstance(allowlist, list) or not all(
            isinstance(w, str) and w and not any(c.isspace() for c in w) for w in allowlist):
        raise SettingsError(f'{path}: "allowlist" must be a list of single words '
                            f'(nonempty strings without spaces)')
    return language, list(allowlist)


# --- run ----------------------------------------------------------------------------

def _display(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _read_text(path: Path) -> str:
    # Strict UTF-8 with universal newlines, exactly like Path.read_text(encoding="utf-8").
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _finish(not_checked: list[str], findings: int, files_with_findings: int,
            checked_files: int, language: str | None) -> int:
    print()
    print(SEPARATOR)
    if checked_files == 0 and not not_checked:
        not_checked.append("no file was checked")
    if not_checked:
        print("RESULT: INCOMPLETE -- validation did not run completely; this is NOT a clean "
              f"result. Exit code {EXIT_INCOMPLETE}.")
        for reason in not_checked:
            print(f"NOT CHECKED: {reason}")
        if findings:
            print(f"The part that did run has {findings} finding(s) in {files_with_findings} "
                  "file(s) -- see the FINDING lines above.")
        return EXIT_INCOMPLETE
    if findings:
        print(f"RESULT: FINDINGS -- {findings} finding(s) in {files_with_findings} file(s); "
              f"all checks ran for {checked_files} file(s). Exit code {EXIT_FINDINGS}.")
        return EXIT_FINDINGS
    print(f"RESULT: CLEAN -- all checks (invisible/control characters, script mixing, "
          f"spelling: {language}) ran for {checked_files} file(s); nothing found. "
          f"Exit code {EXIT_CLEAN}.")
    return EXIT_CLEAN


def validate(book_root: Path, text_dir: Path, language: str, allowlist, settings_note: str) -> int:
    """Run all checks over text_dir/*.md, print the report, return the exit code."""
    not_checked: list[str] = []
    files: list[Path] = []
    if text_dir.is_dir():
        unresolved = 0
        for path in sorted(text_dir.glob("*.md"), key=lambda p: p.name):
            shown = _display(path, book_root)
            try:
                mode = path.stat().st_mode
            except OSError as e:  # broken symlink or junction, access denied, ...
                unresolved += 1
                not_checked.append(f"{shown}: cannot be resolved ({type(e).__name__}: {e}); "
                                   "no check ran for this entry")
                continue
            if stat.S_ISREG(mode):
                files.append(path)
            elif not stat.S_ISDIR(mode):
                unresolved += 1
                not_checked.append(f"{shown}: not a regular file; no check ran for this entry")
        if not files and not unresolved:
            not_checked.append(f"no .md files in {text_dir}")
    else:
        not_checked.append(f"text directory not found: {text_dir}")

    print(f"Settings: {settings_note}")
    print(f"Text:     {_display(text_dir, book_root)}/*.md -- {len(files)} file(s)")
    supported = language in SPELLCHECK_BACKENDS
    if not supported:
        not_checked.append(f"language {language!r} is not supported (supported: "
                           f"{', '.join(SUPPORTED_LANGUAGES)}); script mixing and spelling "
                           "did not run")

    texts: dict[str, str] = {}
    for path in files:
        shown = _display(path, book_root)
        try:
            texts[shown] = _read_text(path)
        except UnicodeDecodeError as e:
            not_checked.append(f"{shown}: not valid UTF-8 ({e.reason} at byte {e.start}); "
                               "no check ran for this file")
        except OSError as e:
            not_checked.append(f"{shown}: cannot be read ({e}); no check ran for this file")
    if not texts:
        return _finish(not_checked, 0, 0, 0, language)

    findings = 0
    flagged_files: set[str] = set()

    def report(shown: str, line: int, message: str) -> None:
        nonlocal findings
        findings += 1
        flagged_files.add(shown)
        print(f"FINDING {shown}:{line}: {message}")

    print()
    print(SEPARATOR)
    print("CHARACTER HYGIENE SCAN" + ("" if supported else " (invisible/control characters only)"))
    print(SEPARATOR)
    for shown, text in texts.items():
        for line, message in scan_char_hygiene(text, language if supported else None):
            report(shown, line, message)
    if not findings:
        print("No invisible/control characters" + (" or script-mixing" if supported else "")
              + " found in any checked file.")

    print()
    print(SEPARATOR)
    print(f"SPELL-CHECK ({language})")
    print(SEPARATOR)
    if supported:
        try:
            is_suspicious = load_spellcheck(language)
        except Exception as e:  # missing package, missing dictionary data, ...
            packages = SPELL_ENGINE_PACKAGES[language]
            not_checked.append(f"spell-check ({language}) did not run: engine unavailable "
                               f"({type(e).__name__}: {e}); install: python -m pip install "
                               f"{packages}")
            print("Spell-check did not run: engine unavailable (see RESULT).")
        else:
            per_file: dict[str, tuple[Counter, dict]] = {}
            total: Counter = Counter()
            examined = 0
            for shown, text in texts.items():
                counts, first_line, n = spell_check(text, language, is_suspicious, allowlist)
                per_file[shown] = (counts, first_line)
                total.update(counts)
                examined += n
            print(f"Words examined: {examined}; distinct suspicious words: {len(total)}")
            for shown, (counts, first_line) in per_file.items():
                for word, n in sorted(counts.items()):
                    report(shown, first_line[word],
                           f"suspicious spelling '{word}' (x{n} in file, x{total[word]} total in corpus)")
            if not total:
                print("No suspicious words found.")
            if examined == 0:
                print(f"Note: no {language} words of 3+ letters in the checked files -- if the "
                      "book is not in that language, fix its language setting.")
    else:
        print("Spell-check did not run: unsupported language (see RESULT).")

    if findings:
        print()
        print("Reminder: triage every hit before fixing anything -- proper nouns, quoted "
              "dialect/archaic material, and a book's own symbolic notation will all show up "
              "here legitimately. See SKILL.md step 5.")
    return _finish(not_checked, findings, len(flagged_files), len(texts), language)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="validate_text_quality.py",
        description="Read-only text-quality check of a book's text/*.md files: invisible and "
                    "control characters, script mixing inside words, spelling.",
        epilog=f"BOOK_DIR must contain text/*.md and {SETTINGS_FILE}, e.g. "
               '{"language": "en", "allowlist": ["Hegel"]}. Without BOOK_DIR (legacy '
               "single-file copy in <project>/scripts/), checks ../text/*.md with the "
               "LANGUAGE and KNOWN_OK constants in this file. Run it as python -B ... so "
               "that nothing is written. Exit codes: 0 clean; 1 findings; 2 incomplete -- "
               "something was not checked (a bad command line also exits 2, with only "
               "argparse's usage and error on stderr).",
    )
    parser.add_argument("book_dir", nargs="?", metavar="BOOK_DIR",
                        help=f"book directory holding text/*.md and {SETTINGS_FILE}")
    args = parser.parse_args(argv)

    print("TEXT QUALITY CHECK")
    try:
        if args.book_dir is None:
            print(f"Book:     {TEXT_DIR.parent}")
            note = (f"legacy constants in {Path(__file__).name} (no BOOK_DIR given) -- "
                    f"language {LANGUAGE}, KNOWN_OK {len(KNOWN_OK)} word(s)")
            return validate(TEXT_DIR.parent, TEXT_DIR, LANGUAGE, sorted(KNOWN_OK), note)
        book = Path(args.book_dir).resolve()
        print(f"Book:     {book}")
        if not book.is_dir():
            return _finish([f"book directory not found: {book}"], 0, 0, 0, None)
        try:
            language, allowlist = load_settings(book / SETTINGS_FILE)
        except SettingsError as e:
            print(f"Settings: {SETTINGS_FILE} -- not loaded")
            return _finish([str(e)], 0, 0, 0, None)
        note = f"{SETTINGS_FILE} -- language {language}, allowlist {len(allowlist)} word(s)"
        return validate(book, book / "text", language, allowlist, note)
    except Exception:
        traceback.print_exc()
        return _finish(["internal error (traceback on stderr)"], 0, 0, 0, None)


def _configure_output() -> None:
    """Keep the report complete when redirected: Python on Windows writes redirected
    output in the ANSI code page by default, which cannot encode Cyrillic and would
    abort the run mid-report. Switch to UTF-8 unless the caller chose an encoding via
    PYTHONIOENCODING; never fail on an unencodable character."""
    import os
    for stream in (sys.stdout, sys.stderr):
        if not hasattr(stream, "reconfigure"):
            continue
        encoding = (stream.encoding or "").lower().replace("-", "").replace("_", "")
        if encoding == "utf8" or os.environ.get("PYTHONIOENCODING"):
            stream.reconfigure(errors="backslashreplace")
        else:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


if __name__ == "__main__":
    # Belt and braces for -B: keeps the lazily imported spell engines from caching
    # bytecode. Modules Python imports at startup (site, .pth hooks) are covered only by
    # running the script with python -B, as documented.
    sys.dont_write_bytecode = True
    _configure_output()
    sys.exit(main())
