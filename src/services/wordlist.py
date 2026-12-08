from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


def _read_words(path: Path, *, skip_capitalized: bool = False) -> list[str]:
    """
    Read one word per line. Blank lines and lines starting with '#' are skipped.
    With skip_capitalized, entries that start with a capital (proper nouns in
    OpenTaal) are dropped.
    """
    out: list[str] = []
    # utf-8 with errors ignored to be resilient to odd characters
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            if skip_capitalized and raw[0].isupper():
                continue
            w = raw.lower()
            # keep only simple alphabetic words
            if not w.isalpha():
                continue
            out.append(w)
    return out


@dataclass(frozen=True)
class WordList:
    """
    In-memory word list loaded from text files (one word per line).
    Designed to be loaded once at startup and reused across games.

    words:   every word that counts as a valid guess
    answers: the smaller, curated list the games pick puzzles from
             (common words only, see scripts/build_wordlists.py)

    Words in the blocklist are removed from both, so they are never accepted
    as a guess and never chosen as an answer.
    """

    words: set[str]
    answers: tuple[str, ...] = field(default=())

    @classmethod
    def load_from_txt(
        cls,
        path: Path,
        *,
        answers_path: Path | None = None,
        blocklist_path: Path | None = None,
        skip_capitalized: bool = False,
    ) -> "WordList":
        if not path.exists():
            raise FileNotFoundError(f"Word list file not found: {path}")

        blocked: set[str] = set()
        if blocklist_path is not None:
            if not blocklist_path.exists():
                raise FileNotFoundError(f"Blocklist file not found: {blocklist_path}")
            blocked = set(_read_words(blocklist_path))

        words = set(_read_words(path, skip_capitalized=skip_capitalized)) - blocked

        answers: tuple[str, ...] = ()
        if answers_path is not None:
            if not answers_path.exists():
                raise FileNotFoundError(f"Answer list file not found: {answers_path}")
            seen: set[str] = set()
            picked: list[str] = []
            for w in _read_words(answers_path):
                if w in blocked or w in seen:
                    continue
                seen.add(w)
                picked.append(w)
                # An answer must always be a valid guess too.
                words.add(w)
            answers = tuple(picked)

        logger.info(
            "Loaded %s words (%s answers, %s blocked) from %s",
            len(words), len(answers), len(blocked), path,
        )
        return cls(words=words, answers=answers)

    def is_word(self, w: str) -> bool:
        """
        True if the normalized lowercase word is in the list.
        """
        return w in self.words

    def random_word(
        self,
        *,
        length: int | None = None,
        min_len: int | None = None,
        max_len: int | None = None,
    ) -> str:
        """
        Pick a random puzzle word. Uses the curated answer list when one was
        loaded, otherwise falls back to the full word list.
        """
        if length is not None:
            min_len = max_len = length
        lo = min_len if min_len is not None else 1
        hi = max_len if max_len is not None else 10_000

        pool = self.answers if self.answers else tuple(self.words)
        candidates = [w for w in pool if lo <= len(w) <= hi]
        if not candidates and self.answers:
            candidates = [w for w in self.words if lo <= len(w) <= hi]
        if not candidates:
            raise ValueError(f"No words between {lo} and {hi} letters")
        return random.choice(candidates)
