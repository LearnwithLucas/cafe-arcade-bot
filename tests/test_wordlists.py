"""
Sanity checks for the word lists. Run from the repo root:

    python -m unittest discover tests
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from src.services.wordlist import WordList

ASSETS = Path("src/assets")
ASCII_WORD = re.compile(r"^[a-z]+$")


def _blocklist(name: str) -> set[str]:
    lines = (ASSETS / name).read_text(encoding="utf-8").splitlines()
    return {l.strip().lower() for l in lines if l.strip() and not l.startswith("#")}


class EnglishWordListTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.wl = WordList.load_from_txt(
            ASSETS / "words_en.txt",
            answers_path=ASSETS / "answers_en.txt",
            blocklist_path=ASSETS / "blocklist_en.txt",
        )
        cls.blocked = _blocklist("blocklist_en.txt")

    def test_no_slurs_anywhere(self) -> None:
        self.assertFalse(self.blocked & self.wl.words)
        self.assertFalse(self.blocked & set(self.wl.answers))

    def test_answers_are_plain_valid_words(self) -> None:
        self.assertGreater(len(self.wl.answers), 1000)
        for w in self.wl.answers:
            self.assertTrue(ASCII_WORD.match(w), w)
            self.assertTrue(4 <= len(w) <= 8, w)
            self.assertTrue(self.wl.is_word(w), w)

    def test_enough_wordle_answers(self) -> None:
        self.assertGreater(sum(1 for w in self.wl.answers if len(w) == 5), 1000)

    def test_common_words(self) -> None:
        for w in ("house", "water", "table", "happy"):
            self.assertIn(w, self.wl.answers)

    def test_random_word_uses_answers(self) -> None:
        answers = set(self.wl.answers)
        for _ in range(50):
            w = self.wl.random_word(length=5)
            self.assertEqual(len(w), 5)
            self.assertIn(w, answers)
            w = self.wl.random_word(min_len=4, max_len=8)
            self.assertIn(w, answers)


class DutchWordListTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.wl = WordList.load_from_txt(
            ASSETS / "words_nl_compleet.txt",
            answers_path=ASSETS / "answers_nl.txt",
            blocklist_path=ASSETS / "blocklist_nl.txt",
            skip_capitalized=True,
        )
        cls.blocked = _blocklist("blocklist_nl.txt")

    def test_no_slurs_anywhere(self) -> None:
        self.assertFalse(self.blocked & self.wl.words)
        self.assertFalse(self.blocked & set(self.wl.answers))

    def test_common_words_are_valid_guesses(self) -> None:
        # These were rejected by the old 794-word list.
        for w in ("zomer", "stoel", "hallo", "fiets", "huis", "kaas", "gezellig"):
            self.assertTrue(self.wl.is_word(w), w)

    def test_proper_nouns_are_not_words(self) -> None:
        for w in ("amsterdam", "utrecht"):
            self.assertFalse(self.wl.is_word(w), w)

    def test_answers_are_plain_valid_words(self) -> None:
        self.assertGreater(len(self.wl.answers), 1000)
        for w in self.wl.answers:
            self.assertTrue(ASCII_WORD.match(w), w)
            self.assertTrue(4 <= len(w) <= 8, w)
            self.assertTrue(self.wl.is_word(w), w)

    def test_unscramble_gets_all_lengths(self) -> None:
        lengths = {len(w) for w in self.wl.answers}
        self.assertEqual(lengths, {4, 5, 6, 7, 8})

    def test_enough_woordle_answers(self) -> None:
        self.assertGreater(sum(1 for w in self.wl.answers if len(w) == 5), 500)


if __name__ == "__main__":
    unittest.main()
