"""Keyword search (BM25) and how it is combined with the vector search.

Why two kinds of search?
  - Vector search understands *meaning*: "how do I clean the scale out of the
    machine" finds the "Descaling" section even without the same words.
  - Keyword search is good at *exact* things that small embedding models
    often miss: names, part numbers, error codes like "E-17", dates.

We run both and merge the two ranked lists with "reciprocal rank fusion":
a chunk gets 1/(60 + rank) points from each list, so chunks that rank well
in both lists end up on top. It's simple and works well in practice.

BM25 is the classic formula search engines used for decades. It gives a
chunk more points when it contains the question's words, especially rare
words, and slightly fewer points when the chunk is very long.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

# A word, or a code made of words joined by - . / (e.g. "E-17", "v1.2", "3/4").
_WORD = re.compile(r"\w+(?:[-./]\w+)*", re.UNICODE)


def strip_accents(text: str) -> str:
    """Remove accents: Είναι -> Ειναι, café -> cafe."""
    text = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


# Very common words that say nothing about the topic. One line group per
# language: English, Greek, German, French, Spanish, Italian. Words that mean
# something in another language are left out (e.g. German "die", "war",
# Spanish "son"), so they still count when someone searches for them.
_STOPWORDS_TEXT = """
    a an and are as at be but by can could did do does for from had has have how i if in
    into is it its me my no not of on or our should so than that the their them then there
    these they this to was we were what when where which who why will with would you your
    about any all also been being i'm it's just more most much some such very
    mean means tell explain show find know need want please give get describe happen
    happens say says said often usually many anything something
    και το τα η ο οι του της των τον την στο στη στην στα στον σε με για από που να
    θα είναι ειναι τι πως πώς ένα ενα μια μία δεν ή ως αν
    der das den dem des ein eine einen einem einer und oder ist sind wie was wo wer warum
    ich du er sie es wir ihr mit von zu auf für im ins nicht kein keine bei aus nach
    über wird werden kann können soll muss hat haben bitte welche welcher wann
    de le la les un une des du et ou est sont comment quoi quel quelle quels quelles
    je tu il elle nous vous ils elles avec pour dans sur pas ne que qui au aux ce cette
    ces mon ma mes peut faut être avoir où quand pourquoi
    el los las una unos unas y o es está están cómo qué cuál cuáles dónde cuándo
    yo él ella nosotros ellos con para por del al lo le se su sus mi mis puede hay
    il lo gli una uno e è sono come cosa quale quali dove quando perché
    io lui lei noi voi loro con per nel nella della dello dei degli delle al alla
    si suo sua mio mia può c'è ci
    """


def stem(word: str) -> str:
    """A very small English "stemmer": walks/walked/walking -> walk.

    Real stemmers are much smarter; this catches the most common endings,
    so "filters" in a question matches "filter" in a document.
    """
    if not word.isalpha() or not word.isascii():
        return word  # codes, numbers and non-English words stay as they are
    if len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 4 and word.endswith("ed"):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    # descale / descaling -> descal, machine / machines -> machin
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word


STOPWORDS = {strip_accents(word) for word in _STOPWORDS_TEXT.split()}
STOPWORDS |= {stem(word) for word in STOPWORDS}  # so "means" -> "mean" is caught too


def tokenize(text: str) -> list[str]:
    """Lowercase, accent-free, stemmed words.

    "Είναι error E-17!" -> ["ειναι", "error", "e-17", "e", "17"]
    A code like "E-17" is kept whole *and* split into its parts.
    """
    tokens = []
    for token in _WORD.findall(strip_accents(text.lower())):
        if re.search(r"[-./]", token):
            tokens.append(token)
            tokens.extend(stem(part) for part in re.split(r"[-./]", token) if part)
        else:
            tokens.append(stem(token))
    return tokens


def keywords(text: str) -> list[str]:
    """The meaningful words of a question (no stopwords, no duplicates)."""
    seen: list[str] = []
    for word in tokenize(text):
        if word not in STOPWORDS and word not in seen:
            seen.append(word)
    return seen


class KeywordIndex:
    """A small in-memory BM25 index over all chunks of one agent."""

    K1 = 1.5  # how much repeating a word helps (standard value)
    B = 0.75  # how much long chunks are penalised (standard value)

    def __init__(self, ids: list[str], texts: list[str]):
        self._setup(ids, [Counter(tokenize(t)) for t in texts])

    @classmethod
    def from_counts(cls, ids: list[str], term_counts: list[dict]) -> KeywordIndex:
        """Rebuild an index from saved word counts (skips the slow tokenizing)."""
        index = cls.__new__(cls)
        index._setup(ids, [Counter(c) for c in term_counts])
        return index

    def _setup(self, ids: list[str], term_counts: list[Counter]) -> None:
        self.ids = ids
        self.term_counts = term_counts
        self.lengths = [sum(c.values()) for c in self.term_counts]
        self.average_length = (sum(self.lengths) / len(self.lengths)) if self.lengths else 0
        # In how many chunks does each word appear?
        self.doc_freq: Counter = Counter()
        for counts in self.term_counts:
            self.doc_freq.update(counts.keys())

    def idf(self, term: str) -> float:
        """Rare words are worth more than common ones."""
        n = len(self.ids)
        df = self.doc_freq.get(term, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def search(self, question: str, limit: int) -> list[tuple[str, float, float]]:
        """Best chunks for the question: [(chunk_id, score, coverage), ...]

        coverage (0..1) is how much of the question's "rare-word weight" the
        chunk contains. 1.0 means it contains every meaningful word.
        """
        terms = keywords(question)
        if not terms or not self.ids:
            return []
        weights = {t: self.idf(t) for t in terms}
        total_weight = sum(weights.values()) or 1.0

        results = []
        for i, counts in enumerate(self.term_counts):
            score = 0.0
            matched_weight = 0.0
            for term in terms:
                tf = counts.get(term, 0)
                if tf == 0:
                    continue
                matched_weight += weights[term]
                norm = 1 - self.B + self.B * self.lengths[i] / (self.average_length or 1)
                score += weights[term] * tf * (self.K1 + 1) / (tf + self.K1 * norm)
            if score > 0:
                results.append((self.ids[i], score, matched_weight / total_weight))
        results.sort(key=lambda r: r[1], reverse=True)
        return results[:limit]


def reciprocal_rank_fusion(rankings: list[list[str]], k: int = 60) -> list[str]:
    """Merge several ranked lists of ids into one (best first)."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores, key=lambda item: scores[item], reverse=True)
