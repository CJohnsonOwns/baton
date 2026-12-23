"""Conservative, whole-label matching. Scores measure similarity, not ASR certainty."""
import re
import unicodedata
from rapidfuzz.fuzz import ratio

_CARDINAL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_ORDINAL = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split()
_NUMBERS = {name: i for names in (_CARDINAL, _ORDINAL) for i, name in enumerate(names)}
for n, tens in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2):
    _NUMBERS[tens] = _NUMBERS[tens[:-1] + "ieth"] = n * 10
    for units in (_CARDINAL, _ORDINAL):
        for i in range(1, 10):
            _NUMBERS[f"{tens} {units[i]}"] = n * 10 + i


def normalize(text):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold().replace("_", " ")))


def position(text):
    words = text.removeprefix("the ").removeprefix("number ")
    if words.endswith(" one") and words not in _NUMBERS:
        words = words[:-4]
    if match := re.fullmatch(r"([0-9]{1,5})(?:st|nd|rd|th)?", words):
        return int(match[1])
    return _NUMBERS.get(words)


def sound(text):
    return " ".join({"safe": "save", "lite": "light", "knight": "night",
                     "rite": "right", "write": "right", "clothes": "close",
                     "council": "cancel"}.get(t, t) for t in text.split())


def best_match(text: str, candidates: list[str]) -> tuple[int, float] | None:
    query = normalize(text)
    if not query or not candidates:
        return None
    index = position(query)
    if index is not None:
        return (index - 1, 1.0) if 1 <= index <= len(candidates) else None
    labels = [normalize(c) for c in candidates]
    exact = [i for i, label in enumerate(labels) if label == query]
    if exact:
        return (exact[0], 1.0) if len(exact) == 1 else None
    ranked = []
    q = sound(query)
    for i, label in enumerate(labels):
        if not label or len(query.split()) != len(label.split()):
            continue
        # Never fuzz a file number or negate/insert an action.
        if re.findall(r"\d+", query) != re.findall(r"\d+", label):
            continue
        c = sound(label)
        if q == c:
            score = 0.96
        else:
            pairs = list(zip(q.split(), c.split()))
            if any(a != b and (min(len(a), len(b)) <= 3 or ratio(a, b) < 75
                               or a in _NUMBERS or b in _NUMBERS) for a, b in pairs):
                continue
            score = ratio(q, c) / 100
        ranked.append((score, i))
    ranked.sort(reverse=True)
    if not ranked or ranked[0][0] < 0.84:
        return None
    score, i = ranked[0]
    if len(ranked) > 1 and score - ranked[1][0] < 0.07:
        return None
    return i, score
