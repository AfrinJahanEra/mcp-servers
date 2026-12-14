"""Scrubs personal data out of text values in query results: the second line of defence after hidden columns.

Hidden columns (policy.py) keep known personal fields out. People also type emails and phone numbers into free text
(notes, descriptions), so every text value in a result is checked as well.
"""

from __future__ import annotations

import re

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# 8 to 15 digits, optionally with a leading + and spaces, dots, dashes or brackets between them: phone numbers in
# most countries' written forms. Plain numbers without separators shorter than 8 digits (years, ids) are left alone.
PHONE = re.compile(r"(?<![\w.])\+?\d(?:[\s().-]?\d){7,14}(?![\w.])")
EMAIL_MARK = "[email hidden]"
PHONE_MARK = "[phone hidden]"


def redact_text(text: str, *, emails: bool = True, phones: bool = True) -> tuple[str, int]:
    count = 0
    if emails:
        text, n = EMAIL.subn(EMAIL_MARK, text)
        count += n
    if phones:
        text, n = PHONE.subn(PHONE_MARK, text)
        count += n
    return text, count


def redact_rows(rows: list[list], *, emails: bool = True, phones: bool = True) -> tuple[list[list], int]:
    if not (emails or phones):
        return rows, 0
    total = 0
    out = []
    for row in rows:
        clean = []
        for value in row:
            if isinstance(value, str):
                value, n = redact_text(value, emails=emails, phones=phones)
                total += n
            clean.append(value)
        out.append(clean)
    return out, total
