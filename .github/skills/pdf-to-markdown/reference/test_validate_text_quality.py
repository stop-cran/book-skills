"""Offline tests for validate_text_quality.py.

Run from the book-skills root (no network, no paid services):

    python -B -m unittest discover -s .github/skills/pdf-to-markdown/reference -p "test_*.py"

Spell-check tests need the engines in requirements.txt. Without them those tests are
skipped with the reason, and test_spell_engines_installed FAILS, so a run without the
engines never reports success.
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import validate_text_quality as vtq

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "validate_text_quality.py"
SKILL_DIR = HERE.parent
SKILL_MD = SKILL_DIR / "SKILL.md"
# The book-skills checkout this file sits in (<checkout>/.github/skills/<skill>/reference),
# taken without resolving links so a linked skills folder still maps to its checkout.
CHECKOUT = Path(__file__).absolute().parents[4]
if not (CHECKOUT / ".github" / "skills").is_dir():
    CHECKOUT = SKILL_DIR


# The command-line contract, spelled out here rather than read from the validator, so
# that this file still imports -- and its command-line assertions still run and can
# fail -- when another revision of validate_text_quality.py is put in its place.
SETTINGS_FILE = "text-quality.json"
EXIT_CLEAN, EXIT_FINDINGS, EXIT_INCOMPLETE = 0, 1, 2


def _build_ru_engine():
    import pymorphy3
    pymorphy3.MorphAnalyzer()


def _build_en_engine():
    from spellchecker import SpellChecker
    SpellChecker(language="en")


def _engine_error(build):
    try:
        build()
    except Exception as e:  # mirrors the validator: any failure means "unavailable"
        return f"{type(e).__name__}: {e}"
    return None


# The engines in requirements.txt, built as the validator builds them.
ENGINE_ERRORS = {"en": _engine_error(_build_en_engine), "ru": _engine_error(_build_ru_engine)}


def needs_engine(*languages):
    missing = [f"{lang}: {ENGINE_ERRORS[lang]}" for lang in languages if ENGINE_ERRORS[lang]]
    return unittest.skipIf(bool(missing), "spell-check engine unavailable -- " + "; ".join(missing))


# Original synthetic texts. \u escapes keep invisible characters and homoglyphs auditable.
RU_DIRTY = {
    "01-nachalo.md": "# I. Начало\n\nДе\u200bти долго гуляли в саду.\n",
    "02-doroga.md": "# II. Дорога\n\nВечером они пошли домой через м\u006fст.\n",
}
RU_CLEAN = {
    "01-nachalo.md": "# I. Начало\n\nДети долго гуляли в саду. Об этом рассказывал Впрпр.\n",
    "02-doroga.md": "# II. Дорога\n\nВечером они пошли домой через мост.\n",
}
EN_DIRTY = {
    "01-one.md": "# Chapter One\n\nIn his first lecture H\u0435gel speaks of pure being.\n",
    "02-two.md": "# Chapter Two\n\nHegel taught in Nuremberg. The Russian title is "
                 "\u00abНаука логики\u00bb.\n",
}
EN_CLEAN = {
    "01-one.md": "# Chapter One\n\nIn his first lecture Hegel speaks of pure being.\n",
    "02-two.md": "# Chapter Two\n\nHe taught in Nuremberg. The Russian title is "
                 "\u00abНаука логики\u00bb. Zyrgle agreed.\n",
}
RU_SETTINGS = {"language": "ru", "allowlist": ["ВПРПР"]}
EN_SETTINGS = {"language": "en", "allowlist": ["Hegel", "nuremberg", "ZYRGLE"]}


def make_book(root, files, settings=None, name="book"):
    book = Path(root) / name
    (book / "text").mkdir(parents=True)
    for rel, content in files.items():
        data = content.encode("utf-8") if isinstance(content, str) else content
        (book / "text" / rel).write_bytes(data)
    if settings is not None:
        raw = settings if isinstance(settings, str) else json.dumps(settings, ensure_ascii=False)
        (book / SETTINGS_FILE).write_text(raw, encoding="utf-8")
    return book


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = vtq.main([str(a) for a in argv])
    return code, out.getvalue()


def findings(output):
    return [line for line in output.splitlines() if line.startswith("FINDING ")]


def not_checked(output):
    return [line for line in output.splitlines() if line.startswith("NOT CHECKED: ")]


def child_env(**extra):
    """Python's default settings: no stdio encoding overrides and no inherited
    bytecode-cache settings, so only the command line decides what gets written."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONIOENCODING", "PYTHONUTF8", "PYTHONLEGACYWINDOWSSTDIO",
                        "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX")}
    env.update(extra)
    return env


def run_script(script, *args, env=None, cwd=None, stdout=subprocess.PIPE, flags=("-B",)):
    """The documented command: python -B validate_text_quality.py [BOOK_DIR]."""
    return subprocess.run([sys.executable, *flags, str(script), *map(str, args)],
                          stdout=stdout, stderr=subprocess.PIPE, env=env or child_env(),
                          cwd=cwd, timeout=600)


def snapshot(root, skip=()):
    """Every entry under root, ignored and untracked ones included: path -> (size,
    mtime). A created file or folder also changes its parent folder's mtime."""
    state = {}
    for dirpath, dirs, names in os.walk(root):
        if Path(dirpath) == Path(root):
            dirs[:] = [d for d in dirs if d not in skip]
            names = [n for n in names if n not in skip]
        for name in names + dirs:
            p = Path(dirpath) / name
            st = p.lstat()
            state[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return state


class EngineAvailability(unittest.TestCase):
    def test_spell_engines_installed(self):
        missing = {lang: err for lang, err in ENGINE_ERRORS.items() if err}
        self.assertFalse(missing, "spell-check engine(s) unavailable, so spelling tests were "
                                  f"skipped -- python -m pip install -r {HERE / 'requirements.txt'}: "
                                  f"{missing}")


class ScriptMixing(unittest.TestCase):
    def mixed(self, text, language):
        return [m for _, m in vtq.scan_char_hygiene(text, language) if m.startswith("mixed-script")]

    def test_english_words_with_cyrillic_lookalikes(self):
        cases = {
            "H\u0435gel": "U+0435",        # Cyrillic е next to g, l (no Cyrillic twin)
            "b\u0456g": "U+0456",          # Cyrillic і: outside the Russian alphabet
            "W\u0430lk": "U+0430",
            "\u0421oca": "U+0421",         # every letter has a twin
            "H2\u041e": "U+041E",          # digits stay inside the word
            "\uff26\u043e\uff38": "U+043E",  # fullwidth Ｆ, Ｘ count as Latin
            "\u212a\u043e": "U+043E",      # KELVIN SIGN counts as Latin K
            "N\u1ab0\u043e": "U+043E",     # a combining mark does not split the word
        }
        for word, code in cases.items():
            with self.subTest(word=word):
                hits = self.mixed(f"Then {word} came.", "en")
                self.assertEqual(len(hits), 1, hits)
                self.assertIn(f"'{word}'", hits[0])  # reported with its original characters
                self.assertIn(f"Cyrillic {code} among Latin letters", hits[0])

    def test_english_whole_foreign_words_are_not_findings(self):
        text = ("Its title is \u00abНаука логики\u00bb; Hegel, H2O and naïve stay clean, as do "
                "приве\u0301т, \uff21\uff22\uff23 and \u212a.")
        self.assertEqual(self.mixed(text, "en"), [])

    def test_russian_rule_unchanged(self):
        self.assertEqual(len(self.mixed("на р\u0061боту", "ru")), 1)
        self.assertIn("Latin U+0061 among Cyrillic letters", self.mixed("на р\u0061боту", "ru")[0])
        # A Latin word whose only Cyrillic letter has a Latin twin is caught too.
        self.assertIn("Latin U+0070 U+0061 among Cyrillic letters",
                      self.mixed("слово p\u0430pa", "ru")[0])
        # Whole Latin words, and words with a Latin letter that has no Cyrillic twin,
        # are left alone -- exactly as before.
        self.assertEqual(self.mixed("Термин Hegel, век ХVIII, Hеgel.", "ru"), [])

    def test_invisible_and_control_characters_in_both_languages(self):
        text = "a\u200bb\u00adc\x07d\ufeff"
        for language in ("ru", "en", None):
            with self.subTest(language=language):
                messages = [m for _, m in vtq.scan_char_hygiene(text, language)]
                self.assertTrue(any("ZERO WIDTH SPACE (U+200B)" in m for m in messages))
                self.assertTrue(any("SOFT HYPHEN (U+00AD)" in m for m in messages))
                self.assertTrue(any("BOM/ZERO WIDTH NO-BREAK SPACE (U+FEFF)" in m for m in messages))
                self.assertTrue(any(m.startswith("control char U+0007") for m in messages))
                self.assertTrue(all("\u200b" not in m and "\x07" not in m for m in messages),
                                "context must show invisible characters as <U+XXXX>")


class SpellCheckUnit(unittest.TestCase):
    """spell_check with a stand-in engine, so these run without the real engines."""

    def test_repeated_word_line_is_computed_once(self):
        lookups = []
        real_finder = vtq._line_finder

        def counting_finder(text):
            line_of = real_finder(text)

            def counted(offset):
                lookups.append(offset)
                return line_of(offset)
            return counted

        text = "Intro line.\n\n" + "zyrgle " * 100 + "\n"
        with mock.patch.object(vtq, "_line_finder", counting_finder):
            counts, first_line, examined = vtq.spell_check(
                text, "en", lambda w: w == "zyrgle", [])
        self.assertEqual((counts, first_line, examined),
                         (Counter({"zyrgle": 100}), {"zyrgle": 3}, 102))
        self.assertEqual(len(lookups), 1)

    def test_allowlist_covers_accented_and_apostrophe_names(self):
        text = "This book is by Brontë. O’Keeffe’s paintings: O’Keeffe painted.\n"
        flag = {"bront", "keeffe"}.__contains__
        counts, _, _ = vtq.spell_check(text, "en", flag, [])
        self.assertEqual(counts, Counter({"bront": 1, "keeffe": 2}))
        counts, _, _ = vtq.spell_check(text, "en", flag, ["BRONTË", "o’keeffe"])
        self.assertEqual(counts, Counter())
        # Whole-word occurrences only, and the apostrophe must be written as in the book.
        counts, _, _ = vtq.spell_check("Brontësque. O'Keeffe.", "en", flag, ["Brontë", "O’Keeffe"])
        self.assertEqual(counts, Counter({"bront": 1, "keeffe": 1}))

    def test_allowlist_matches_names_by_casefold_on_whole_words(self):
        flag = {"wei", "kirchberg", "kirchbergz", "kirchber", "gro", "gerau", "keeffe"}.__contains__
        cases = [
            ("Weißkirchberg", [], {"wei": 1, "kirchberg": 1}),
            ("Weißkirchberg", ["WEISSKIRCHBERG"], {}),
            ("WEI\u1e9eKIRCHBERG", ["weißkirchberg"], {}),  # capital sharp s
            ("Groß-Gerau", ["GROSS-GERAU"], {}),
            # Only the occurrence of the name is covered, not the same fragment elsewhere.
            ("Weißkirchberg stood near kirchberg.", ["WEISSKIRCHBERG"], {"kirchberg": 1}),
            ("Weißkirchbergz", ["WEISSKIRCHBERG"], {"wei": 1, "kirchbergz": 1}),
            # A match may not begin or end inside the two letters that ß folds to ...
            ("ßkirchberg", ["Skirchberg"], {"kirchberg": 1}),
            ("ßkirchberg", ["SSKIRCHBERG"], {}),
            ("Kirchberß", ["KIRCHBERS"], {"kirchber": 1}),
            # ... nor before a combining mark of any block or kind (Mn U+1AB0, Me U+20DD).
            ("O’Keeffe\u1ab0 painted.", ["O’Keeffe"], {"keeffe": 1}),
            ("O’Keeffe\u20dd painted.", ["O’Keeffe"], {"keeffe": 1}),
        ]
        for text, allowlist, expected in cases:
            with self.subTest(text=text, allowlist=allowlist):
                counts, _, _ = vtq.spell_check(text, "en", flag, allowlist)
                self.assertEqual(counts, Counter(expected))


class BookRuns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    @needs_engine("ru")
    def test_russian_book_findings_name_their_files(self):
        book = make_book(self.tmp, RU_DIRTY, RU_SETTINGS)
        code, out = run_main(book)
        self.assertEqual(code, EXIT_FINDINGS, out)
        self.assertIn("RESULT: FINDINGS", out)
        self.assertEqual(not_checked(out), [])
        hits = findings(out)
        self.assertEqual(len(hits), 2, out)
        self.assertTrue(hits[0].startswith("FINDING text/01-nachalo.md:3: 1x ZERO WIDTH SPACE (U+200B)"))
        self.assertTrue(hits[1].startswith("FINDING text/02-doroga.md:3: mixed-script word 'м\u006fст'"))

    @needs_engine("en")
    def test_english_book_flags_homoglyph_not_quote_or_allowlist(self):
        book = make_book(self.tmp, EN_DIRTY, EN_SETTINGS)
        code, out = run_main(book)
        self.assertEqual(code, EXIT_FINDINGS, out)
        hits = findings(out)
        self.assertEqual(len(hits), 1, out)
        self.assertIn("text/01-one.md:3: mixed-script word 'H\u0435gel': Cyrillic U+0435", hits[0])
        for word in ("Наука", "логики", "Nuremberg", "hegel"):
            self.assertFalse(any(word in h for h in hits if "H\u0435gel" not in h), word)

    @needs_engine("ru", "en")
    def test_clean_books_exit_zero(self):
        for name, files, settings in (("ru", RU_CLEAN, RU_SETTINGS), ("en", EN_CLEAN, EN_SETTINGS)):
            with self.subTest(language=name):
                code, out = run_main(make_book(self.tmp, files, settings, name=name))
                self.assertEqual(code, EXIT_CLEAN, out)
                self.assertIn("RESULT: CLEAN", out)
                self.assertEqual(findings(out) + not_checked(out), [])

    @needs_engine("ru", "en")
    def test_allowlist_is_case_insensitive_and_owned_by_the_book(self):
        ru_no_list = make_book(self.tmp, RU_CLEAN, {"language": "ru"}, name="ru-bare")
        en_no_list = make_book(self.tmp, EN_CLEAN, {"language": "en"}, name="en-bare")
        _, out = run_main(ru_no_list)
        self.assertEqual([h.split(": ", 1)[1] for h in findings(out)],
                         ["suspicious spelling 'впрпр' (x1 in file, x1 total in corpus)"])
        _, out = run_main(en_no_list)
        self.assertIn("suspicious spelling 'zyrgle'", out)

    @needs_engine("ru", "en")
    def test_books_get_independent_verdicts_in_any_order(self):
        books = {
            "ru-clean": make_book(self.tmp, RU_CLEAN, RU_SETTINGS, name="ru-clean"),
            "en-dirty": make_book(self.tmp, EN_DIRTY, EN_SETTINGS, name="en-dirty"),
            "en-clean": make_book(self.tmp, EN_CLEAN, EN_SETTINGS, name="en-clean"),
            "ru-dirty": make_book(self.tmp, RU_DIRTY, RU_SETTINGS, name="ru-dirty"),
            "en-bare": make_book(self.tmp, EN_CLEAN, {"language": "en"}, name="en-bare"),
        }
        orders = [list(books), list(reversed(books))]
        results = []
        for order in orders:
            results.append({name: run_main(books[name]) for name in order})
        self.assertEqual(results[0], results[1])
        codes = {name: code for name, (code, _) in results[0].items()}
        self.assertEqual(codes, {"ru-clean": 0, "en-dirty": 1, "en-clean": 0, "ru-dirty": 1,
                                 "en-bare": 1})
        # Subprocesses from one shared copy, each its own process, agree with in-process runs.
        for name, book in books.items():
            with self.subTest(book=name):
                self.assertEqual(run_script(SCRIPT, book).returncode, codes[name])

    @needs_engine("ru")
    def test_spelling_finding_names_file_and_line(self):
        book = make_book(self.tmp, {"a.md": "Строка.\n\nВсе жили в радасти.\n"}, {"language": "ru"})
        code, out = run_main(book)
        self.assertEqual(code, EXIT_FINDINGS)
        self.assertEqual(findings(out), ["FINDING text/a.md:3: suspicious spelling 'радасти' "
                                         "(x1 in file, x1 total in corpus)"])

    @needs_engine("ru")
    def test_book_without_words_to_spell_check_is_a_complete_check(self):
        # Only short words, or (undetected) text in another language: every check ran.
        for name, text in (("short", "Он и я. Мы за.\n"), ("english", "He taught there.\n")):
            with self.subTest(text=name):
                book = make_book(self.tmp, {"01.md": text}, {"language": "ru"}, name=name)
                code, out = run_main(book)
                self.assertEqual(code, EXIT_CLEAN, out)
                self.assertIn("Words examined: 0; distinct suspicious words: 0", out)
                self.assertIn("Note: no ru words of 3+ letters in the checked files", out)
                self.assertEqual(not_checked(out), [])

    @needs_engine("en")
    def test_allowlisted_accented_and_apostrophe_names_with_real_engine(self):
        files = {"01.md": "This book is by Brontë. O’Keeffe painted.\n"}
        code, out = run_main(make_book(self.tmp, files, {"language": "en"}, name="bare"))
        self.assertEqual(code, EXIT_FINDINGS, out)
        book = make_book(self.tmp, files, {"language": "en", "allowlist": ["BRONTË", "O’KEEFFE"]})
        code, out = run_main(book)
        self.assertEqual(code, EXIT_CLEAN, out)

    @needs_engine("en")
    def test_allowlisted_name_matches_by_casefold_on_the_command_line(self):
        hit = "FINDING text/01.md:1: suspicious spelling '{}' (x1 in file, x1 total in corpus)"
        cases = [
            ("Weißkirchberg", [], EXIT_FINDINGS, [hit.format("kirchberg")]),
            ("Weißkirchberg", ["Weißkirchberg"], EXIT_CLEAN, []),
            ("Weißkirchberg", ["WEISSKIRCHBERG"], EXIT_CLEAN, []),
            ("WEISSKIRCHBERG", ["Weißkirchberg"], EXIT_CLEAN, []),
            ("Weißkirchbergz", ["WEISSKIRCHBERG"], EXIT_FINDINGS, [hit.format("kirchbergz")]),
            ("Weißkirchberg stood near kirchberg.", ["WEISSKIRCHBERG"], EXIT_FINDINGS,
             [hit.format("kirchberg")]),
        ]
        for i, (text, allowlist, code, expected) in enumerate(cases):
            with self.subTest(text=text, allowlist=allowlist):
                book = make_book(self.tmp, {"01.md": text + "\n"},
                                 {"language": "en", "allowlist": allowlist}, name=f"b{i}")
                result = run_script(SCRIPT, book)
                out = result.stdout.decode("utf-8", "replace")
                self.assertEqual((result.returncode, findings(out)), (code, expected), out)

    @needs_engine("en")
    def test_allowlist_does_not_hide_invisible_or_mixed_script_characters(self):
        files = {"01.md": "Wei\u00df\u200bkirchberg met H\u0435gel.\n"}
        settings = {"language": "en", "allowlist": ["Wei\u00df\u200bkirchberg", "H\u0435gel"]}
        result = run_script(SCRIPT, make_book(self.tmp, files, settings))
        out = result.stdout.decode("utf-8", "replace")
        hits = findings(out)
        self.assertEqual((result.returncode, len(hits)), (EXIT_FINDINGS, 2), out)
        self.assertIn("1x ZERO WIDTH SPACE (U+200B)", hits[0])
        self.assertIn("mixed-script word 'H\u0435gel'", hits[1])

    def test_settings_file_with_bom_is_accepted(self):
        book = make_book(self.tmp, RU_CLEAN)
        (book / SETTINGS_FILE).write_bytes(b"\xef\xbb\xbf" + json.dumps(RU_SETTINGS).encode())
        self.assertEqual(vtq.load_settings(book / SETTINGS_FILE), ("ru", ["ВПРПР"]))


class IncompleteRuns(unittest.TestCase):
    """Exit 2 and NOT CHECKED, never 0, whenever part of the validation did not run."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def assertIncomplete(self, argv, reason, **kw):
        code, out = run_main(*argv)
        self.assertEqual(code, EXIT_INCOMPLETE, out)
        self.assertIn("RESULT: INCOMPLETE", out)
        self.assertNotIn("RESULT: CLEAN", out)
        self.assertTrue(any(reason in line for line in not_checked(out)), out)
        return out

    def test_missing_book_text_dir_or_md_files(self):
        self.assertIncomplete([self.tmp / "nope"], "book directory not found")
        bare = self.tmp / "bare"
        bare.mkdir()
        (bare / SETTINGS_FILE).write_text('{"language": "en"}', encoding="utf-8")
        self.assertIncomplete([bare], "text directory not found")
        no_md = make_book(self.tmp, {"notes.txt": "Hello."}, {"language": "en"}, name="no-md")
        self.assertIncomplete([no_md], "no .md files in")

    def test_missing_or_invalid_settings(self):
        cases = {
            None: "book settings file not found",
            "{not json": "is not valid JSON",
            '["ru"]': "must hold a JSON object",
            '{"lang": "ru"}': "unknown setting(s) 'lang'",
            '{"allowlist": []}': '"language" is required',
            '{"language": "ru", "allowlist": "Пропп"}': '"allowlist" must be a list',
            '{"language": "ru", "allowlist": ["Наука логики"]}': '"allowlist" must be a list',
        }
        for i, (raw, reason) in enumerate(cases.items()):
            with self.subTest(settings=raw):
                book = make_book(self.tmp, RU_CLEAN, raw, name=f"b{i}")
                out = self.assertIncomplete([book], reason)
                self.assertEqual(findings(out), [])

    def test_unsupported_language_still_scans_characters(self):
        book = make_book(self.tmp, RU_DIRTY, {"language": "de"})
        out = self.assertIncomplete([book], "language 'de' is not supported")
        self.assertEqual(len(findings(out)), 1)  # the zero-width space; no script/spelling rule
        self.assertIn("U+200B", findings(out)[0])

    def test_non_utf8_file_is_reported_and_others_still_checked(self):
        files = {"01-bad.md": "Привет, мир.".encode("cp1251"), "02-ok.md": RU_DIRTY["02-doroga.md"]}
        book = make_book(self.tmp, files, RU_SETTINGS)
        out = self.assertIncomplete([book], "text/01-bad.md: not valid UTF-8")
        self.assertTrue(any(h.startswith("FINDING text/02-ok.md:3: mixed-script") for h in findings(out)))

    def test_unresolvable_md_entry_is_reported_and_folders_are_skipped(self):
        book = make_book(self.tmp, {"01-ok.md": RU_DIRTY["02-doroga.md"]}, RU_SETTINGS)
        target, link = self.tmp / "moved-away", book / "text" / "02-dangling.md"
        target.mkdir()
        try:
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            else:
                os.symlink(target, link, target_is_directory=True)
        except (OSError, ImportError, AttributeError) as e:
            self.skipTest(f"cannot create a link here: {e}")
        target.rmdir()  # the link now points nowhere
        (book / "text" / "03-folder.md").mkdir()
        out = self.assertIncomplete([book], "text/02-dangling.md: cannot be resolved")
        self.assertTrue(any(h.startswith("FINDING text/01-ok.md:3: mixed-script") for h in findings(out)))
        self.assertNotIn("03-folder.md", out)
        self.assertNotIn("no .md files", out)

    def test_missing_spell_engine(self):
        def unavailable():
            raise ImportError("No module named 'pymorphy3'")
        with mock.patch.dict(vtq.SPELLCHECK_BACKENDS, {"ru": unavailable}), \
                mock.patch.object(vtq, "_ENGINES", {}):
            out = self.assertIncomplete([make_book(self.tmp, RU_DIRTY, RU_SETTINGS)],
                                        "spell-check (ru) did not run: engine unavailable")
        self.assertIn("python -m pip install pymorphy3 pymorphy3-dicts-ru", out)
        self.assertEqual(len(findings(out)), 2)  # character checks still ran

    def test_internal_error_is_incomplete_not_clean(self):
        with mock.patch.object(vtq, "scan_char_hygiene", side_effect=RuntimeError("boom")):
            self.assertIncomplete([make_book(self.tmp, RU_CLEAN, RU_SETTINGS)], "internal error")

    def test_bad_command_line_exits_2_with_usage_only(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                self.assertRaises(SystemExit) as cm:
            vtq.main(["a", "b"])
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("usage: validate_text_quality.py [-h] [BOOK_DIR]", err.getvalue())
        self.assertIn("error: unrecognized arguments: b", err.getvalue())


class ProcessLevel(unittest.TestCase):
    """The script as users run it: a separate process with Python's default settings."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def expected_dirty_code(self, language):
        return EXIT_INCOMPLETE if ENGINE_ERRORS[language] else EXIT_FINDINGS

    def test_redirected_cyrillic_output_is_complete_utf8(self):
        book = make_book(self.tmp, RU_DIRTY, RU_SETTINGS)
        piped = run_script(SCRIPT, book)
        out_file = self.tmp / "report.txt"
        with open(out_file, "wb") as fh:
            to_file = run_script(SCRIPT, book, stdout=fh)
        for label, code, raw, err in (("pipe", piped.returncode, piped.stdout, piped.stderr),
                                      ("file", to_file.returncode, out_file.read_bytes(),
                                       to_file.stderr)):
            with self.subTest(redirect=label):
                self.assertEqual(err, b"")
                text = raw.decode("utf-8")  # strict: the report is valid UTF-8
                self.assertIn("mixed-script word 'м\u006fст'", text)
                self.assertIn("RESULT: ", text)
                self.assertEqual(code, self.expected_dirty_code("ru"))

    def test_caller_chosen_legacy_encoding_degrades_but_completes(self):
        book = make_book(self.tmp, RU_DIRTY, RU_SETTINGS)
        result = run_script(SCRIPT, book, env=child_env(PYTHONIOENCODING="cp1252"))
        self.assertEqual(result.stderr, b"")
        text = result.stdout.decode("cp1252")
        self.assertIn("\\u043c", text)  # Cyrillic escaped rather than crashing the run
        self.assertIn("RESULT: ", text)
        self.assertEqual(result.returncode, self.expected_dirty_code("ru"))

    def test_uninstalled_engines_are_reported_not_passed(self):
        fake = self.tmp / "fake-site"
        (fake / "spellchecker").mkdir(parents=True)
        (fake / "pymorphy3.py").write_text('raise ImportError("simulated: pymorphy3 missing")\n')
        (fake / "spellchecker" / "__init__.py").write_text(
            'raise ImportError("simulated: pyspellchecker missing")\n')
        env = child_env(PYTHONPATH=str(fake))
        for language, files, package in (("ru", RU_CLEAN, "pymorphy3 pymorphy3-dicts-ru"),
                                         ("en", EN_CLEAN, "pyspellchecker")):
            with self.subTest(language=language):
                book = make_book(self.tmp, files, {"language": language}, name=language)
                result = run_script(SCRIPT, book, env=env)
                text = result.stdout.decode("utf-8")
                self.assertEqual(result.returncode, EXIT_INCOMPLETE, text)
                self.assertIn(f"NOT CHECKED: spell-check ({language}) did not run: engine "
                              "unavailable (ImportError: simulated", text)
                self.assertIn(f"python -m pip install {package}", text)

    def test_run_from_shared_copy_writes_nothing(self):
        # The whole checkout, ignored and untracked entries included. Only .git is left
        # out: other tools (an editor's git status) may refresh .git/index at any time.
        book = make_book(self.tmp, RU_DIRTY, RU_SETTINGS)
        before = (snapshot(CHECKOUT, skip={".git"}), snapshot(book))
        result = run_script(SCRIPT, book, cwd=CHECKOUT)
        self.assertIn(b"RESULT: ", result.stdout)
        self.assertEqual((snapshot(CHECKOUT, skip={".git"}), snapshot(book)), before)

    def test_documented_command_writes_nothing_even_with_imports_inside_checkout(self):
        # A throwaway checkout whose interpreter imports modules from inside it -- like a
        # .venv in the checkout: a startup hook (sitecustomize, as a venv's .pth hooks
        # are) and the spell engine, imported lazily by the script.
        checkout = self.tmp / "checkout"
        script = checkout / ".github" / "skills" / "pdf-to-markdown" / "reference" / SCRIPT.name
        script.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT, script)
        site = checkout / "site-packages"
        (site / "spellchecker").mkdir(parents=True)
        (site / "sitecustomize.py").write_text("STARTUP_HOOK = True\n")
        (site / "spellchecker" / "__init__.py").write_text(
            "class SpellChecker:\n"
            "    def __init__(self, language):\n"
            "        self.language = language\n"
            "    def unknown(self, words):\n"
            "        return set()\n")
        book = make_book(self.tmp, EN_CLEAN, EN_SETTINGS)
        env = child_env(PYTHONPATH=str(site))
        before = snapshot(checkout)
        result = run_script(script, book, env=env, cwd=checkout)
        self.assertEqual(result.returncode, EXIT_CLEAN, result.stdout.decode("utf-8"))
        self.assertEqual(snapshot(checkout), before)
        # Control: the same run without -B does write, so the snapshot would notice.
        # The script itself keeps the lazily imported engine uncached; only -B covers
        # what Python imports at startup.
        result = run_script(script, book, env=env, cwd=checkout, flags=())
        self.assertEqual(result.returncode, EXIT_CLEAN)
        self.assertNotEqual(snapshot(checkout), before)
        self.assertTrue(any((site / "__pycache__").glob("sitecustomize.*.pyc")))
        self.assertFalse((site / "spellchecker" / "__pycache__").exists())

    def legacy_project(self, files):
        project = self.tmp / "project"
        (project / "scripts").mkdir(parents=True)
        shutil.copy2(SCRIPT, project / "scripts" / SCRIPT.name)
        if files is not None:
            (project / "text").mkdir()
            for rel, content in files.items():
                (project / "text" / rel).write_text(content, encoding="utf-8")
        # A book settings file must not change the legacy no-argument run.
        (project / SETTINGS_FILE).write_text('{"language": "en"}', encoding="utf-8")
        return project / "scripts" / SCRIPT.name

    def test_legacy_copy_without_arguments(self):
        result = run_script(self.legacy_project(RU_DIRTY))
        text = result.stdout.decode("utf-8")
        self.assertEqual(result.returncode, self.expected_dirty_code("ru"), text)
        self.assertIn("legacy constants", text)
        hits = [h.split(": ", 1) for h in findings(text)]
        self.assertEqual([(where, msg.split(";")[0].split(":")[0]) for where, msg in hits],
                         [("FINDING text/01-nachalo.md:3", "1x ZERO WIDTH SPACE (U+200B)"),
                          ("FINDING text/02-doroga.md:3", "mixed-script word 'м\u006fст'")])

    @needs_engine("ru")
    def test_legacy_copy_clean_and_missing_text(self):
        clean = self.legacy_project(RU_CLEAN)
        result = run_script(clean)
        # The legacy KNOWN_OK is empty, so the made-up name is a spelling finding there.
        self.assertEqual(result.returncode, EXIT_FINDINGS)
        (clean.parent.parent / "text" / "01-nachalo.md").write_text(
            "# I. Начало\n\nДети долго гуляли в саду.\n", encoding="utf-8")
        self.assertEqual(run_script(clean).returncode, EXIT_CLEAN)
        shutil.rmtree(clean.parent.parent / "text")
        result = run_script(clean)
        self.assertEqual(result.returncode, EXIT_INCOMPLETE)
        self.assertIn(b"NOT CHECKED: text directory not found", result.stdout)

    @needs_engine("ru")
    def test_legacy_copy_with_only_short_words_is_clean_as_before(self):
        result = run_script(self.legacy_project({"01.md": "Он и я. Мы за.\n"}))
        text = result.stdout.decode("utf-8")
        self.assertEqual(result.returncode, EXIT_CLEAN, text)
        self.assertIn("Words examined: 0", text)


class SkillDocumentation(unittest.TestCase):
    """The worked example in SKILL.md is the real output of the documented command."""

    BOOK_PLACEHOLDER = "<absolute path of my-book>"

    def doc_block(self, marker):
        doc = SKILL_MD.read_text(encoding="utf-8")
        m = re.search(re.escape(f"<!-- validator-example: {marker} -->") + r"\n```[a-z]*\n(.*?)```",
                      doc, re.S)
        self.assertIsNotNone(m, f"SKILL.md marker {marker!r} missing")
        return m.group(1)

    @needs_engine("ru")
    def test_worked_example_output_matches_real_run(self):
        doc = SKILL_MD.read_text(encoding="utf-8")
        settings = self.doc_block("settings")
        self.assertEqual(json.loads(settings), {"language": "ru", "allowlist": ["Пропп"]})
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, {"01-glava-1.md": "Всё бы\u200bло хорошо, и все жили в радасти.\n"},
                             settings, name="my-book")
            self.assertIn("`Всё бы<U+200B>ло хорошо, и все жили в радасти.`", doc)
            for marker, expected_code in (("before", 1), ("after", 0)):
                with self.subTest(run=marker):
                    if marker == "after":
                        self.assertIn("`Всё было хорошо, и все жили в радости.`", doc)
                        (book / "text" / "01-glava-1.md").write_text(
                            "Всё было хорошо, и все жили в радости.\n", encoding="utf-8")
                    result = run_script(SCRIPT, book)
                    actual = result.stdout.decode("utf-8").replace("\r\n", "\n")
                    actual = actual.replace(str(book.resolve()), self.BOOK_PLACEHOLDER)
                    self.assertEqual(actual, self.doc_block(marker))
                    self.assertEqual(result.returncode, expected_code)
                    self.assertIn(f"and exits **{expected_code}**", doc)

    @needs_engine("en")
    def test_documented_english_finding_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, EN_DIRTY, EN_SETTINGS)
            _, out = run_main(book)
        self.assertEqual(self.doc_block("en-finding"), findings(out)[0] + "\n")


if __name__ == "__main__":
    unittest.main()
