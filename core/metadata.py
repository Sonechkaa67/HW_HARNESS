"""Deterministic document inventory; candidate case numbers, no legal inference."""

import re
from collections import defaultdict


def inventory(sources, originals):
    groups = defaultdict(list)
    for s in sources:
        m = re.fullmatch(r"D(\d+)S\d+", s.id)
        if m:
            groups[int(m.group(1))].append(s)
    rows = []
    for o in originals:
        parts = groups[o.index]
        # Header area only; cited cases elsewhere should not be treated as main case.
        text = "\n".join(s.text for s in parts)[:2500]
        matches = re.findall(r"(?<![А-ЯA-Z0-9])[АA]\s*\d{2}\s*[-–—]\s*\d+\s*/\s*\d{4}(?!\d)", text, re.I)
        candidates = list(
            dict.fromkeys(
                re.sub(r"\s+", "", v).upper().replace("A", "А").replace("–", "-").replace("—", "-")
                for v in matches
            )
        )
        rows.append(
            dict(
                name=o.name,
                bytes=len(o.data),
                sha256=o.sha256,
                fragments=len(parts),
                candidate_cases=candidates,
            )
        )
    return rows
