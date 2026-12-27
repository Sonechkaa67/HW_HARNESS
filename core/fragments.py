"""Stable source addresses. No parsing of legal entities or actions."""

import re
from .hybrid import iso
from .quality import MONTHS

# Recognise explicit full dates in office documents. Do not infer a missing
# year or month, or assign dates based on the words surrounding them.
DATE_PATTERN = re.compile(
    r"(?<!\d)(?:\d{4}\s*-\s*\d{2}\s*-\s*\d{2}|"
    r"\d{1,2}\s*([./-])\s*\d{1,2}\s*\1\s*\d{4}|"
    r'(?:[«„“"]\s*)?\d{1,2}(?:\s*[»“”"])?\s+(?:'
    + "|".join(MONTHS)
    + r")\s+\d{4})(?!\d)",
    re.I,
)


def calendar_day(text):
    if not isinstance(text, str):
        return ""
    compact = re.sub(r'[«»“”„"]', "", text)
    compact = re.sub(r"\s*([./-])\s*", r"\1", compact)
    compact = re.sub(r"(?<=\d)\s*г(?:\.|ода?)?\s*$", "", compact, flags=re.I)
    value = " ".join(compact.split())
    return iso(value) if DATE_PATTERN.fullmatch(value) else ""


def days_in(text):
    return {day for m in DATE_PATTERN.finditer(text) if (day := calendar_day(m[0]))}


# Soft character budgets, not a claim about a provider's tokenizer.
PART_SIZE = 55_000


def split_text(text):
    text = " ".join(text.split())
    pos = 0
    while pos < len(text):
        end = min(pos + 320, len(text))
        if end < len(text):
            cut = max(
                text.rfind(". ", pos + 105, end), text.rfind("; ", pos + 105, end)
            )
            if cut < 0:
                cut = text.rfind(" ", pos, end)
            if cut <= pos:
                cut = text.find(" ", end, end + 48)
            if cut > pos:
                end = cut + 1
            # A date written in words may contain spaces.
            for match in DATE_PATTERN.finditer(text, max(pos, end - 26), end + 26):
                if match.start() < end < match.end():
                    end = match.end()
                    break
        q = text[pos:end].strip()
        if q:
            yield q
        pos = end


def make_index(sources):
    return {
        i: pair
        for i, pair in enumerate(
            ((s, q) for s in sources for q in split_text(s.text)), 1
        )
    }


class Dossier:
    """Keep verbatim excerpts separate from the numbered copy sent to the model."""

    def __init__(self, sources):
        self.index = make_index(sources)
        if not self.index:
            raise ValueError("Нет читаемых фрагментов.")
        self.locations = {}
        self.documents = {}
        for key, (src, quote) in self.index.items():
            self.documents[key] = src.id.split("S")[0]
            for match in DATE_PATTERN.finditer(quote):
                day = calendar_day(match[0])
                if day:
                    self.locations.setdefault(day, set()).add(key)
        self.keys = set(self.index)
        self.costs = {k: len(v) + len(str(k)) + 4 for k, (_, v) in self.index.items()}
        self.boundaries = set()
        last = None
        for k, (src, _) in self.index.items():
            if src.id.split("S")[0] != last:
                self.boundaries.update((k - 1, k))
                last = src.id.split("S")[0]
        self.boundaries.discard(0)
        self.boundaries.add(len(self.index))

    def text(self, keys):
        lines = []
        prior = 0
        previous = None
        for key in sorted(keys):
            src = self.index[key][0]
            doc = src.id.split("S")[0]
            if doc != previous:
                lines.append("--- Документ " + doc)
            elif key != prior + 1:
                lines.append("…")
            lines.append(f"[{key}] {self.index[key][1]}")
            previous = doc
            prior = key
        return "\n".join(lines)

    def parts(self):
        full = self.text(self.keys)
        if len(full) <= PART_SIZE:
            return [self.keys]
        # At most two complete readings, sharing a boundary inside one document.
        total = sum(self.costs.values())
        offset = 0
        for k, c in self.costs.items():
            offset += c
            if offset >= total / 2:
                break
        end = k + 1
        shared = (
            end in self.index
            and self.index[k][0].id.split("S")[0] == self.index[end][0].id.split("S")[0]
        )
        parts = [
            set(range(1, end)),
            set(range(k if shared else end, len(self.index) + 1)),
        ]
        if any(
            len(self.text(group)) > PART_SIZE + 2500 or not group for group in parts
        ):
            raise ValueError(
                "Слишком много фрагментов для трёх запросов. Разделите материалы на части."
            )
        return parts
