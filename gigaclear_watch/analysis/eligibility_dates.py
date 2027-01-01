"""Date expressions in archived offers, independent of capture timestamps."""

import re
from datetime import date

MONTHS = {
    name: index
    for index, name in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ],
        1,
    )
}
MONTH = "|".join(MONTHS)
TEXT_DATE = rf"(?P<day>[0-3]?\d)(?:st|nd|rd|th)?(?: (?P<month>{MONTH}))?(?: (?P<year>20\d{{2}}))?"
NUM_DATE = r"(?P<num_day>[0-3]?\d)/(?P<num_month>[01]?\d)/(?P<num_year>(?:20)?\d{2})"
DATE = rf"(?:{NUM_DATE}|{TEXT_DATE})"
FIND_DATE = re.compile(rf"\b{DATE}\b(?![/.:]\d)", re.IGNORECASE)
TIME = r"(?:\d{1,2}[:.]\d{2}(?:\s*\((?:BST|GMT|UTC)\))?|\d{1,2} o['’]clock)"
RANGE = re.compile(
    rf"(?P<start>(?:{TIME} on )?{DATE}(?: at (?:{TIME}))?)"
    rf"\s*(?P<join>–|—|-|to (?:the )?|until )\s*"
    rf"(?P<end>(?:{TIME} on )?{re.sub(r'\?P<', '?P<end_', DATE)}(?: at (?:{TIME}))?)"
    r"\b(?![.:]\d)(?P<inclusive> inclusive)?",
    re.IGNORECASE,
)
WINDOW = re.compile(
    r"\b(?:(?:after (?:the )?)?promotional period(?: from)?|offer dates of|"
    r"will run from(?: from)?)\s*[(,]?\s*",
    re.IGNORECASE,
)
DEADLINE = re.compile(
    r"\b(all offers end|orders? placed by|place an order before|after the)(?: )",
    re.IGNORECASE,
)
OFFER_MONTH = r"(?P<first>" + MONTH + r")"
MONTH_PERIOD = re.compile(
    rf"\b{OFFER_MONTH}(?:\s*(?:&|and|–|-)\s*(?P<last>{MONTH})|"
    r" (?:launch|land))? (?P<year>20\d{2}|\d{2}\b(?=\s*$))\b",
    re.IGNORECASE,
)


def _components(match, prefix=""):
    parts = match.groupdict()
    numeric_year = parts.get(prefix + "num_year")
    if numeric_year:
        return (
            int(parts[prefix + "num_day"]),
            int(parts[prefix + "num_month"]),
            int(numeric_year) + (2000 if len(numeric_year) == 2 else 0),
        )
    return (
        int(parts[prefix + "day"]),
        MONTHS.get((parts.get(prefix + "month") or "").lower()),
        int(parts[prefix + "year"]) if parts.get(prefix + "year") else None,
    )


def _iso(day, month, year):
    if month and year:
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            pass
    return None


def _range_values(match, date_hint):
    first_day, first_month, first_year = _components(match)
    last_day, last_month, last_year = _components(match, "end_")
    if not (first_month or last_month):
        return None
    stated = {
        "start": (first_day, first_month, first_year),
        "end": (last_day, last_month, last_year),
    }
    first_month, last_month = first_month or last_month, last_month or first_month
    crosses_new_year = last_month < first_month
    if not first_year and last_year:
        first_year = last_year - crosses_new_year
    elif first_year and not last_year:
        last_year = first_year + crosses_new_year
    elif not first_year and date_hint:
        year_hint, month_hint = map(int, date_hint[:7].split("-"))
        if not crosses_new_year:
            first_year = last_year = year_hint
        elif month_hint == first_month:
            first_year, last_year = year_hint, year_hint + 1
        elif month_hint == last_month:
            first_year, last_year = year_hint - 1, year_hint
    start = _iso(first_day, first_month, first_year)
    end = _iso(last_day, last_month, last_year)
    times = [re.search(TIME, match[part], re.IGNORECASE) for part in ("start", "end")]
    boundaries = {}
    for side, values in (
        ("start", (first_day, first_month, first_year)),
        ("end", (last_day, last_month, last_year)),
    ):
        names = ("day", "month", "year")
        boundaries[side] = dict(zip(names, values))
        boundaries[side]["inferred"] = [
            name
            for name, original, value in zip(names, stated[side], values)
            if original is None and value is not None
        ]
    return {
        "kind": "campaign_window",
        "start": start,
        "end": end,
        "precision": "day" if start and end else "partial_day",
        "start_time_precision": (
            "ambiguous_hour" if "clock" in times[0][0].lower() else "minute"
        )
        if times[0]
        else None,
        "end_time_precision": (
            "ambiguous_hour" if "clock" in times[1][0].lower() else "minute"
        )
        if times[1]
        else None,
        "basis": "inferred_component"
        if None in (*stated["start"], *stated["end"])
        else "explicit",
        "components": boundaries,
        "end_boundary": "inclusive" if match["inclusive"] else match["join"].strip(),
        "end_inclusivity": "inclusive" if match["inclusive"] else "unspecified",
        "start_time_text": times[0][0] if times[0] else None,
        "end_time_text": times[1][0] if times[1] else None,
    }


def heading_dates(text, *, edition=False, basis="heading"):
    for match in MONTH_PERIOD.finditer(text):
        start = MONTHS[match["first"].lower()]
        end = MONTHS[match["last"].lower()] if match["last"] else None
        year = match["year"] if len(match["year"]) == 4 else "20" + match["year"]
        through = (
            re.search(r"\b(?:up to|to) $", text[: match.start()], re.IGNORECASE)
            if edition
            else None
        )
        # For named month ranges crossing New Year the written year follows
        # the final month. Keep the inferred start year and the original title.
        start_year = int(year) - (end is not None and end < start)
        start_date = f"{start_year}-{start:02d}"
        yield (
            (through.start() if through else match.start(), match.end()),
            {
                "kind": "edition" if edition else "heading_period",
                "start": None if through else start_date,
                "end": start_date if through else f"{year}-{end:02d}" if end else None,
                "precision": "month",
                "basis": "explicit"
                if basis == "edition statement"
                else "inferred_from_heading_or_title",
                "source": basis,
                "end_boundary": "through_unspecified" if through else None,
                "inferred_components": (
                    ["start.year"] if start_year != int(year) else []
                ),
            },
        )


def body_dates(text, date_hint=None):
    for marker in WINDOW.finditer(text):
        if match := RANGE.match(text, marker.end()):
            values = _range_values(match, date_hint)
            if values:
                closes_parenthesis = "(" in marker[0] and text[
                    match.end() :
                ].startswith(")")
                yield (marker.start(), match.end() + closes_parenthesis), values
                continue
        if marker[0].lower().startswith("will run from"):
            match = MONTH_PERIOD.match(text, marker.end())
            if match and not match["last"]:
                month = MONTHS[match["first"].lower()]
                year = match["year"]
                yield (
                    (marker.start(), match.end()),
                    {
                        "kind": "campaign_start",
                        "start": f"{int(year) + (2000 if len(year) == 2 else 0)}-{month:02d}",
                        "end": None,
                        "precision": "month",
                        "basis": "explicit",
                    },
                )
    for marker in DEADLINE.finditer(text):
        if match := FIND_DATE.match(text, marker.end()):
            day, month, year = _components(match)
            if end := _iso(day, month, year):
                wording = marker[0].strip().lower()
                if wording == "after the" and not re.match(
                    r"\b[^.!?]*\b(?:will not|no longer) be available to order\b",
                    text[match.end() :].lstrip(),
                    re.IGNORECASE,
                ):
                    continue
                yield (
                    (marker.start(), match.end()),
                    {
                        "kind": "campaign_deadline",
                        "start": None,
                        "end": end,
                        "precision": "day",
                        "basis": "explicit",
                        "end_boundary": {
                            "after the": "unavailable_after",
                            "all offers end": "end_unspecified",
                            "orders placed by": "by",
                            "order placed by": "by",
                            "place an order before": "before",
                        }[wording],
                    },
                )
    if re.search(r"\bquiz\b", text, re.IGNORECASE):
        for match in FIND_DATE.finditer(text):
            if when := _iso(*_components(match)):
                yield (
                    match.span(),
                    {
                        "kind": "event",
                        "start": when,
                        "end": None,
                        "precision": "day",
                        "basis": "explicit",
                    },
                )
    if match := re.search(
        r"\bfrom (\d{1,2}(?:st|nd|rd|th)? \w+ 20\d{2}) .{0,80}(?:links|referrals)",
        text,
        re.IGNORECASE,
    ):
        day = FIND_DATE.match(match[1])
        if day and (cutoff := _iso(*_components(day))):
            yield (
                match.span(),
                {
                    "kind": "campaign_cutoff",
                    "start": None,
                    "end": cutoff,
                    "precision": "day",
                    "basis": "explicit",
                    "end_boundary": "ineligible_from",
                },
            )
