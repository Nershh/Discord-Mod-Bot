"""The dashboard's case browser: which filters are accepted, and the spreadsheet (CSV) download. No Discord, no database in here."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Mapping, Sequence
from urllib.parse import urlencode

PAGE_SIZE = 25
CSV_LIMIT = 5000
MAX_PAGE = 100000
_ID = re.compile(r"(\d{15,22})")


@dataclass
class CaseFilter:
    user_id: int | None = None
    moderator_id: int | None = None
    action: str = ""
    text: str = ""
    page: int = 1

    def query(self, page: int | None = None) -> str:
        """The filter as the text after the "?" of a link (only what is set)."""
        pairs: list[tuple[str, str]] = []
        if self.user_id:
            pairs.append(("user", str(self.user_id)))
        if self.moderator_id:
            pairs.append(("mod", str(self.moderator_id)))
        if self.action:
            pairs.append(("action", self.action))
        if self.text:
            pairs.append(("q", self.text))
        shown = self.page if page is None else page
        if shown > 1:
            pairs.append(("page", str(shown)))
        return urlencode(pairs)

    @property
    def offset(self) -> int:
        return (self.page - 1) * PAGE_SIZE

    @property
    def narrowed(self) -> bool:
        return bool(self.user_id or self.moderator_id or self.action or self.text)


def pull_id(text: str) -> int | None:
    """A member id from what was typed: 123456789012345678, or a mention like <@123456789012345678>."""
    found = _ID.search(text or "")
    return int(found.group(1)) if found else None


def parse_filter(query: Mapping[str, str], actions: Iterable[str]) -> tuple[CaseFilter, list[str]]:
    """What the address asked for, made safe, plus a sentence for everything that could not be understood."""
    problems: list[str] = []
    known = set(actions)
    user_text, mod_text = query.get("user", "").strip(), query.get("mod", "").strip()
    user_id = pull_id(user_text) if user_text else None
    mod_id = pull_id(mod_text) if mod_text else None
    if user_text and user_id is None:
        problems.append("The member box needs the number (id) of the member, like 123456789012345678 (or a mention).")
    if mod_text and mod_id is None:
        problems.append("The moderator box needs the number (id) of the moderator, like 123456789012345678 (or a mention).")
    action = query.get("action", "").strip()
    if action and action not in known:
        action = ""
    text = query.get("q", "").strip()[:100]
    page = query.get("page", "1")
    number = int(page) if page.isdigit() and len(page) < 7 else 1
    return CaseFilter(user_id, mod_id, action, text, max(1, min(MAX_PAGE, number))), problems


def pages_for(total: int) -> int:
    return max(1, -(-total // PAGE_SIZE))


# --------------------------------------------------------------------------- the spreadsheet

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
CSV_COLUMNS = ("Case", "Action", "Member id", "Member", "Moderator id", "Moderator", "Reason", "Date", "Still active", "Ends")


def csv_safe(value: object) -> str:
    """A cell that a spreadsheet will show as text. Excel and friends run a cell that starts with = + - or @ as a formula, and a
    reason is typed by a member of staff (or copied from a member's message), so such a cell gets a ' in front."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def _date(timestamp: int | None) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M") if timestamp else ""


def cases_csv(rows: Sequence[tuple], ) -> str:
    """`rows`: (case, member_name, moderator_name) triples. The text starts with a byte-order mark so that Excel reads the accents right."""
    out = io.StringIO()
    out.write("﻿")
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for case, member, moderator in rows:
        writer.writerow([case.case_number, csv_safe(case.action), case.user_id, csv_safe(member), case.moderator_id, csv_safe(moderator),
                         csv_safe(case.reason or ""), _date(case.created_at), "yes" if case.active else "no", _date(case.expires_at)])
    return out.getvalue()
