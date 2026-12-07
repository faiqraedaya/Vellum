"""Page labels: the names a PDF viewer shows for pages ("Cover", "iii", "A-3").

A PDF stores labels as numbering ranges by page position (ISO 32000-1,
12.4.2, the /PageLabels number tree), so moving a page would leave its label
behind. Here each page instead carries its own label, or None to continue the
numbering of the page before it. After pages are moved, inserted or deleted
the labels are resolved again and written back as ranges.

A document with no custom labels carries None for every page, and its pages
are simply numbered 1, 2, 3... by position.
"""

from __future__ import annotations

import re

import fitz  # PyMuPDF

# A label ending in a number the next page can continue: "12", "A-3", "Fig 7".
# Leading zeros are left alone ("A-01" continues as prefix "A-0" + 2), which
# is how a /D numbering range with that prefix would show them too.
_NUMBERED = re.compile(r"(.*?)([1-9]\d*)", re.DOTALL)


def next_label(previous: str | None, position: int) -> str:
    """The label of the page at `position` (0-based) when it continues from
    a page labelled `previous`: that page's number plus one, or, if
    `previous` ends in no number (or there is no page before), the page's
    own position counted from 1."""
    if previous is not None:
        m = _NUMBERED.fullmatch(previous)
        if m:
            return f"{m[1]}{int(m[2]) + 1}"
    return str(position + 1)


def resolve(carried: list[str | None]) -> list[str]:
    """Every page's shown label, from the labels the pages carry."""
    labels: list[str] = []
    for i, own in enumerate(carried):
        labels.append(own if own is not None else
                      next_label(labels[-1] if labels else None, i))
    return labels


def carry(labels: list[str]) -> list[str | None]:
    """The inverse of `resolve`: None wherever a page's label is what
    continuing from the page before would give it anyway."""
    carried: list[str | None] = []
    for i, label in enumerate(labels):
        follows = next_label(labels[i - 1] if i else None, i)
        carried.append(None if label == follows else label)
    return carried


def to_rules(labels: list[str]) -> list[dict]:
    """The fewest /PageLabels ranges that reproduce `labels`, in PyMuPDF's
    `Document.set_page_labels` form. A run of numbered labels sharing a
    prefix is one decimal range; any other label starts a prefix-only range,
    which repeats on following pages that have the same label."""
    rules: list[dict] = []
    for i, label in enumerate(labels):
        if rules and _rule_label(rules[-1], i) == label:
            continue
        m = _NUMBERED.fullmatch(label)
        if m:
            rules.append({"startpage": i, "prefix": m[1], "style": "D",
                          "firstpagenum": int(m[2])})
        else:
            rules.append({"startpage": i, "prefix": label, "style": "",
                          "firstpagenum": 1})
    return rules


def _rule_label(rule: dict, page: int) -> str:
    """The label `rule` gives `page`, for the two kinds `to_rules` writes."""
    if rule["style"] == "D":
        return f"{rule['prefix']}{rule['firstpagenum'] + page - rule['startpage']}"
    return rule["prefix"]


def read(doc: fitz.Document) -> list[str | None]:
    """The labels `doc`'s pages carry (see the module docstring)."""
    if not doc.get_page_labels():
        return [None] * len(doc)
    return carry([page.get_label() for page in doc])


def write(doc: fitz.Document, carried: list[str | None]) -> None:
    """Store `carried` as `doc`'s page labels. Plain numbering from 1 is
    stored as no labels at all, which every viewer shows the same way."""
    if len(carried) != len(doc):
        raise ValueError(f"{len(carried)} labels for {len(doc)} pages")
    if all(c is None for c in carried):
        doc.set_page_labels([])
    else:
        doc.set_page_labels(to_rules(resolve(carried)))
