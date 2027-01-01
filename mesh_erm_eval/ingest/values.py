"""
One cell at a time: numbers, amounts, dates and yes/no as people write them. Each function gives (value, None) or
(None, why not). What can be read in two ways (1.234, 03/04/2025, "kr") is not guessed: it is said, and an option
settles it for the whole file.
"""

import math
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

EARLIEST = date(1970, 1, 1)
CURRENCIES = {"DKK", "SEK", "NOK", "ISK", "EUR", "USD", "GBP", "CHF", "PLN", "JPY", "CAD", "AUD"}
KRONER = {"DKK", "SEK", "NOK", "ISK"}
SIGNS = {"€": "EUR", "£": "GBP"}
TIMES = {"t": 1e3, "tusind": 1e3, "tusinde": 1e3, "k": 1e3, "thousand": 1e3, "mio": 1e6, "mill": 1e6, "million": 1e6,
         "millioner": 1e6, "millions": 1e6, "mia": 1e9, "mrd": 1e9, "milliard": 1e9, "milliarder": 1e9, "bn": 1e9,
         "billion": 1e9}
YES = {"yes", "y", "ja", "j", "true", "sand", "1", "x"}
NO = {"no", "n", "nej", "false", "falsk", "0"}
SPACES = re.compile(r"[\s\u00a0\u202f']+")

Number = Tuple[Optional[float], Optional[str]]


def shown(value: Any) -> str:
    """A cell as it is shown in the quarantine list."""
    text = value.isoformat() if isinstance(value, (date, datetime)) else str(value)
    return text if len(text) <= 200 else text[:199] + "…"


def number(value: Any, decimal: Optional[str] = None) -> Number:
    """`decimal` is the file's decimal sign, if it is known; the other sign then separates thousands."""
    if isinstance(value, bool):
        return None, "yes/no where a number was expected"
    if isinstance(value, (int, float)):
        return (float(value), None) if math.isfinite(value) else (None, "not a finite number")
    text = SPACES.sub("", str(value)).replace("\u2212", "-")
    if text.startswith("(") and text.endswith(")"):       # the accountant's minus
        text = "-" + text[1:-1]
    if not re.fullmatch(r"[+-]?\d[\d.,]*", text):
        return None, "not a number"
    sign, digits = (-1.0, text[1:]) if text[0] == "-" else (1.0, text.lstrip("+"))
    marks = [c for c in digits if c in ".,"]
    if not marks:
        return sign * float(digits), None
    last = marks[-1]
    if len(set(marks)) == 2:
        if marks.count(last) > 1:
            return None, "the signs for thousands and decimals are mixed"
        point: Optional[str] = last
    elif len(marks) > 1:
        point = None                                       # 1.234.567: only thousands
    else:
        before, after = digits.split(last)
        if len(after) != 3 or len(before) > 3 or before == "0":
            point = last
        elif decimal is None:
            return None, (f"can be both {before}{after} and {before}.{after}: say which sign is the decimal "
                          "sign (--decimal)")
        else:
            point = last if last == decimal else None
    if decimal and ((point and point != decimal) or (point is None and last == decimal)):
        return None, f"does not fit the decimal sign '{decimal}'"
    whole, _, rest = digits.partition(point) if point else (digits, "", "")
    groups = re.split(r"[.,]", whole)
    if len(groups) > 1 and (any(len(g) != 3 for g in groups[1:]) or not 1 <= len(groups[0]) <= 3):
        return None, "the thousands are not in groups of three"
    return sign * float("".join(groups) + "." + (rest or "0")), None


def unit(words: str, kroner: Optional[str]) -> Tuple[float, Optional[str], Optional[str]]:
    """(multiplier, currency, why not) from what stands beside a number: "t.kr.", "mio. DKK", "€"."""
    times, found = 1.0, set()
    text = words
    for sign, code in SIGNS.items():
        if sign in text:
            found.add(code)
            text = text.replace(sign, " ")
    if "$" in text:
        return 1.0, None, "$ is used by several currencies: write USD, CAD or AUD"
    for word in re.findall(r"[^\W\d_]+", text.lower()):
        if len(word) in (4, 5) and word[-3:].upper() in CURRENCIES and word[:-3] in ("t", "m"):
            times, word = times * (1e3 if word[0] == "t" else 1e6), word[-3:]
        elif word == "tkr":
            times, word = times * 1e3, "kr"
        if word in TIMES:
            times *= TIMES[word]
        elif word.upper() in CURRENCIES:
            found.add(word.upper())
        elif word in ("kr", "kroner"):
            if kroner is None:
                return 1.0, None, "'kr' can be Danish, Swedish, Norwegian or Icelandic: write the currency"
            found.add(kroner)
        else:
            return 1.0, None, f"'{word}' is not a known unit or currency"
    if len(found) > 1:
        return 1.0, None, "two currencies in one place: " + ", ".join(sorted(found))
    return times, next(iter(found), None), None


def format_currency(number_format: Optional[str], kroner: Optional[str]) -> Optional[str]:
    """The currency a cell's number format shows but its value does not have ('#,##0 "kr"'), as text."""
    words = re.findall(r'"([^"]*)"|\[\$([^\]\-]*)[^\]]*\]', number_format or "")
    text = " ".join(a or b for a, b in words) + "".join(c for c in "€£$" if c in re.sub(r"\[[^\]]*\]", "", number_format or ""))
    _, currency, problem = unit(text, kroner)
    return currency if not problem else None


def amount(value: Any, decimal: Optional[str], kroner: Optional[str]) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    """(amount, currency written with it, why not)."""
    if isinstance(value, (int, float)):
        n, why = number(value)
        return n, None, why
    m = re.fullmatch(r"([^\d(+\u2212-]*)([(+\u2212-]?[\d.,\s\u00a0\u202f']*\d\)?)([^\d]*)", str(value).strip())
    if not m:
        return None, None, "not an amount"
    after = re.sub(r"^\s*,-", "", m.group(3))              # 500,-
    times, currency, why = unit(m.group(1) + " " + after, kroner)
    if why:
        return None, None, why
    n, why = number(m.group(2), decimal)
    return (n * times if n is not None else None), currency, why


def day(value: Any, day_first: Optional[bool] = None) -> Tuple[Optional[date], Optional[str]]:
    """`day_first`: whether 03/04/2025 is 3 April (True) or 4 March (False); None: not known."""
    found: Optional[date] = None
    if isinstance(value, datetime):
        found = value.date()
    elif isinstance(value, date):
        found = value
    elif isinstance(value, (int, float)):
        return None, "a number where a date was expected (is the cell formatted as a date?)"
    else:
        text = str(value).strip()
        try:
            if re.match(r"\d{4}-\d{2}-\d{2}", text):
                found = datetime.fromisoformat(text.replace("Z", "+00:00")).date()
            else:
                m = re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})\2(\d{2,4})(?:[ T]\d{1,2}[:.]\d{2}(?:[:.]\d{2})?)?", text)
                if not m:
                    return None, "not a date that can be read (write YYYY-MM-DD)"
                a, b, year = int(m.group(1)), int(m.group(3)), int(m.group(4))
                if len(m.group(4)) != 4:
                    return None, "the year must have four digits"
                first = True if m.group(2) == "." else day_first      # with dots the day is always first
                if first is None and a != b and a <= 12 and b <= 12:
                    return None, "day and month can be swapped: say which is first (--day-first / --month-first)"
                if first is None:
                    first = b <= 12
                found = date(year, b, a) if first else date(year, a, b)
        except ValueError:
            return None, "not a date in the calendar"
    if found < EARLIEST:
        return None, f"before {EARLIEST.year}: probably not a date"
    return found, None


def yes_no(value: Any) -> Tuple[Optional[bool], Optional[str]]:
    word = key_word(value)
    if word in YES or value is True:
        return True, None
    if word in NO or value is False:
        return False, None
    return None, "neither yes nor no"


def key_word(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split()).casefold()


def chance(value: Any, decimal: Optional[str]) -> Number:
    text = str(value).strip()
    percent = text.endswith("%")
    n, why = number(text[:-1] if percent else value, decimal)
    if n is None:
        return None, why
    n = n / 100 if percent else n
    return (n, None) if 0 <= n <= 1 else (None, "not between 0 and 1 (write 20% or 0.2)")


def listed(value: Any) -> List[str]:
    """Several texts in one cell, one a line or with ; between. "none" is an empty list."""
    parts = [p.strip(" \t-•") for p in re.split(r"[;\n\r]+", str(value))]
    return [p for p in parts if p and p.casefold() not in ("none", "ingen", "n/a", "-")]


def choice(value: Any, choices: Dict[str, str]) -> Tuple[Optional[str], Optional[str]]:
    found = choices.get(key_word(value))
    return (found, None) if found else (None, "must be one of " + ", ".join(sorted(set(choices.values()))))
