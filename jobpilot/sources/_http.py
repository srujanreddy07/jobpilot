"""Shared HTTP helper: honest User-Agent, hard timeouts, polite retries (PLAN R7, R20)."""
from __future__ import annotations

import re
import time
from html import unescape

import requests

from .. import __version__

UA = f"JobPilot/{__version__} (personal job search; +https://github.com/)"
TIMEOUT = (10, 40)  # connect, read — requests never hangs forever with these


class SourceError(Exception):
    pass


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/json, text/html;q=0.8"})
    return s


def get_json(s: requests.Session, url: str, params: dict | None = None, retries: int = 2):
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = s.get(url, params=params, timeout=TIMEOUT)
            if r.status_code == 429 or r.status_code >= 500:
                wait = min(int(r.headers.get("Retry-After", "0") or 0) or 5 * (attempt + 1), 60)
                last = SourceError(f"HTTP {r.status_code} from {url}")
                if attempt < retries:
                    time.sleep(wait)
                    continue
                raise last
            if r.status_code >= 400:
                raise SourceError(f"HTTP {r.status_code} from {url}")
            return r.json()
        except (requests.RequestException, ValueError) as e:
            last = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
    raise SourceError(f"{url}: {last}")


_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr)[^>]*>", re.I)


def html_to_text(html: str) -> str:
    """Cheap, dependency-free HTML → readable text for job descriptions."""
    if not html:
        return ""
    t = re.sub(r"<li[^>]*>", "\n- ", html, flags=re.I)
    t = _BLOCK.sub("\n", t)
    t = _TAG.sub("", t)
    t = unescape(t)
    t = re.sub(r"[ \t\xa0]+", " ", t)
    t = re.sub(r"\n\s*\n\s*\n+", "\n\n", t)
    return t.strip()


_MONEY = re.compile(r"(\$)?\s*(\d{2,3}(?:[,.]\d{3})+|\d{2,3}\s*[kK]\b|\d{4,7})")
_CURRENCY_HINT = re.compile(r"\b(USD|US\$|salary|compensation|base pay|per year|/yr|a year|annually)\b", re.I)
_RETIREMENT = re.compile(r"\b40[13]\s*\(?[kKbB]\)?")


def parse_salary(text: str) -> tuple[float | None, float | None]:
    """'$170k - $200k' / '211400-290600 USD' → (170000, 200000). Yearly-ish only.

    A bare number only counts as money with a '$', a 'k' suffix, or a currency/salary
    word in the same text — so '10,000 customers' and '401k match' are not salaries.
    """
    if not text:
        return None, None
    text = _RETIREMENT.sub(" ", str(text))
    hinted = bool(_CURRENCY_HINT.search(text))
    strong, weak = [], []
    for dollar, m in _MONEY.findall(text):
        m = m.replace(",", "").replace(" ", "")
        is_k = m.lower().endswith("k")
        if not (dollar or hinted or is_k):
            continue
        if is_k:
            v = float(m[:-1]) * 1000
        else:
            v = float(m.replace(".", "")) if re.fullmatch(r"\d{1,3}(\.\d{3})+", m) else float(m)
        if 15_000 <= v <= 2_000_000:
            (strong if dollar or is_k else weak).append(v)
    nums = strong or weak   # "$120k" beats a stray "50,000 users" in the same text
    if not nums:
        return None, None
    return min(nums), max(nums)
