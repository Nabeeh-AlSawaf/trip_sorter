"""Splits a sentence into the word pieces the text model was trained on (CLIP byte pair encoding).
words.txt.gz holds the 48,894 merges, trimmed from the vocabulary OpenAI published with CLIP (MIT License)."""
import gzip, html, re, threading, unicodedata
from functools import lru_cache
from pathlib import Path
import numpy as np

LENGTH = 77
# what the original cleans up with the ftfy package: ligatures, full-width letters, curly quotes, stray control characters
_FIX = {**{c: unicodedata.normalize("NFKC", chr(c)) for c in (0x3000, *range(0xFF01, 0xFFF0)) if unicodedata.category(chr(c)) != "Cn"},
        **{ord(a): b for a, b in zip("ĲĳǱǲǳǄǅǆǇǈǉǊǋǌﬀﬁﬂﬃﬄﬅﬆ", "IJ ij DZ Dz dz DŽ Dž dž LJ Lj lj NJ Nj nj ff fi fl ffi ffl ſt st".split())},
        ord("ŉ"): "'n", **dict.fromkeys(map(ord, "ʼ‘’‚‛"), "'"), **dict.fromkeys(map(ord, "“”„‟"), '"'),
        **dict.fromkeys((*range(9), 11, *range(14, 32), 127, *range(0x206A, 0x2070), 0xFEFF, *range(0xFFF9, 0xFFFD)))}
_SHORT = re.compile("<start_of_text>|<end_of_text>|'(?:s|t|re|ve|m|ll|d)")
_vocab, _lock = None, threading.Lock()


def _load():
    global _vocab
    with _lock:
        if _vocab is None:
            printable = [*range(33, 127), *range(161, 173), *range(174, 256)]
            hidden = [b for b in range(256) if b not in printable]
            chars = [chr(b) for b in printable] + [chr(256 + i) for i in range(len(hidden))]
            merges = [tuple(x.split()) for x in gzip.decompress((Path(__file__).parent / "words.txt.gz").read_bytes()).decode("utf8").split("\n")]
            names = chars + [c + "</w>" for c in chars] + [a + b for a, b in merges] + ["<start_of_text>", "<end_of_text>"]
            _vocab = dict(zip(printable + hidden, chars)), {p: i for i, p in enumerate(merges)}, {n: i for i, n in enumerate(names)}
    return _vocab


def clean(text):
    if "<" not in text:
        text = html.unescape(text)
    text = unicodedata.normalize("NFC", re.sub(r"\x1b\[[\d;]*[A-Za-z]", "", text).translate(_FIX))
    text = re.sub("[\ud800-\udfff]", "\ufffd", html.unescape(html.unescape(text)))
    return " ".join(text.split()).lower()


def pieces(text):
    """Words, single digits, and runs of anything else."""
    kind = lambda c: "L" if c.isalpha() else "N" if unicodedata.category(c)[0] == "N" else " " if c.isspace() else "P"
    i, out = 0, []
    while i < len(text):
        m = _SHORT.match(text, i)
        k = kind(text[i])
        j = m.end() if m else i + 1
        while not m and k in "LP" and j < len(text) and kind(text[j]) == k:
            j += 1
        if k != " ":
            out.append(text[i:j])
        i = j
    return out


@lru_cache(4096)
def _bpe(word):
    chars, rank, ids = _load()
    if word in ("<start_of_text>", "<end_of_text>"):
        return [ids[word]]
    w = [chars[b] for b in word.encode("utf8")]
    w[-1] += "</w>"
    while len(w) > 1:
        r, best = min((rank.get(p, 1e9), p) for p in zip(w, w[1:]))
        if r == 1e9:
            break
        out, i = [], 0
        while i < len(w):
            if tuple(w[i:i + 2]) == best:
                out.append(w[i] + w[i + 1]); i += 2
            else:
                out.append(w[i]); i += 1
        w = out
    return [ids[x] for x in w]


def tokens(texts):
    """Token ids [n, 77] with start and end marks, cut to length and filled up with zeros."""
    ids = _load()[2]
    out = np.zeros((len(texts), LENGTH), np.int64)
    for row, text in zip(out, texts):
        t = [x for p in pieces(clean(text)[:2000]) for x in _bpe(p)][:LENGTH - 2]
        row[:len(t) + 2] = [ids["<start_of_text>"], *t, ids["<end_of_text>"]]
    return out
