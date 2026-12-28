"""Taiwan security identifiers: preserve leading zeroes and letter suffixes."""
from __future__ import annotations
import re
import unicodedata

# Examples: 2330, 0050, 00919, 00631L, 00981A, 2887I, 02001L.
# Broker branch identifiers have a different format and are not normalized here.
CODE = r"(?:[0-9]{4,5}[A-Z]|[0-9]{4,6})"
FULL_CODE = re.compile(rf"^{CODE}$", re.ASCII)
PAREN_LABEL = re.compile(rf"^(.+?)[(（]\s*({CODE})\s*[)）]$", re.I)
JS_LABEL = re.compile(rf"GenLink2stk\s*\(\s*['\"][A-Za-z]*({CODE})['\"]\s*,\s*['\"]([^'\"]+)['\"]", re.I)
PREFIX = re.compile(r"^([0-9]{4,6})(?![0-9])(.*)$", re.S)
HAN = r"[\u3400-\u9fff]"


def normalize_code(value):
    if not isinstance(value, str):
        return ""
    value = value.strip().upper()
    return value if FULL_CODE.fullmatch(value) else ""


def _name_key(name):
    # Match official and broker spellings without guessing from a code alone.
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", str(name)).upper().replace("臺", "台"))


def _matches_name(left, right):
    a, b = _name_key(left), _name_key(right)
    return bool(a and b and (a == b or (min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a)))))


def _suffix_by_kind(base, suffix, name):
    """Conservative fallback for old concatenated labels when a listing
    is no longer in the current exchange master.
    """
    if not re.match(HAN, name):
        return False
    if len(base) == 5 and base.startswith("00"):
        # TWSE naming rules: A/D active, T multi-asset, L/R levered/inverse,
        # B bond, U futures. Foreign-currency classes require master evidence.
        return (
            (suffix in "AD" and name.startswith("主動"))
            or (suffix == "T" and "平衡" in name)
            or (suffix == "L" and any(t in name for t in ("正2", "正二", "正向", "正1", "正一", "正3", "正三")))
            or (suffix == "R" and any(t in name for t in ("反1", "反一", "反向", "反2", "反二")))
            or (suffix == "B" and "債" in name)
            or (suffix == "U" and name.startswith("期"))
        )
    if len(base) == 5 and base.startswith("02"):
        return suffix in "LR" and ("正" in name or "反" in name) and "N" in name.upper()
    # Preferred shares (e.g. 2887I 台新新光辛特), not common stocks.
    return len(base) == 4 and not base.startswith("0") and "特" in name


def split_suffix(base, leading_name, catalog=None):
    """Return (full code, clean name) for an undelimited symbol + name.

    Do not interpret the initial T of TPK-KY, F of FT臺灣Smart, etc. as
    a suffix. Prefer official names for cases where both codes exist.
    """
    catalog = catalog or {}
    base = normalize_code(base)
    label = str(leading_name).strip()
    if not base or not base.isdigit():
        return base, label
    m = re.match(r"^([A-Za-z])\s*(.+)$", label, flags=re.S)
    if not m:
        return base, label
    suffix, name = m.group(1).upper(), m.group(2).strip()
    candidate = normalize_code(base + suffix)
    if not candidate or not name:
        return base, label
    if _matches_name(label, catalog.get(base, "")):
        return base, label
    if candidate in catalog and _matches_name(name, catalog[candidate]):
        return candidate, name
    # If the exact suffixed symbol is officially listed and the numeric
    # prefix is not itself a listed security, a Chinese-name abbreviation
    # cannot make the prefix a competing security.
    if candidate in catalog and base not in catalog and re.match(HAN, name):
        return candidate, name
    # The suffix was explicitly separated from the name in the source.
    if re.match(r"^[A-Za-z]\s+", label) and candidate in catalog:
        return candidate, name
    if _suffix_by_kind(base, suffix, name):
        return candidate, name
    return base, label


def parse_stock(text, hint=None, catalog=None):
    """Parse explicit symbols, MoneyDJ JS/concatenations, or HiStock links.
    Return the exact code and the name without the code.
    """
    raw = "" if text is None else str(text).strip()
    hint = normalize_code(hint)
    m = JS_LABEL.search(raw)
    if m:
        return normalize_code(m.group(1)), m.group(2).strip()
    clean = raw.replace("<!--", "").replace("//-->", "").replace("-->", "")
    clean = re.sub(r"<[^>]+>", "", clean).strip()
    clean = re.sub(r"\s+", " ", clean)
    m = PAREN_LABEL.fullmatch(clean)
    if m:
        code, name = normalize_code(m.group(2)), m.group(1).strip()
        # A complete link can disambiguate an old numeric-only display label.
        if hint and not hint.isdigit() and hint[:-1] == code:
            if name.upper().startswith(hint[-1]) and _matches_name(name[1:].strip(), (catalog or {}).get(hint, "")):
                name = name[1:].strip()
            return hint, name
        return code, name
    if normalize_code(clean):
        code = normalize_code(clean)
        return code, (catalog or {}).get(code, "")
    m = PREFIX.match(clean)
    if m:
        base, tail = m.group(1), m.group(2).strip()
        if hint and not hint.isdigit() and hint[:-1] == base:
            # Explicit link supplies the full symbol. Remove a matching suffix
            # only when the concatenated source actually starts with it.
            if tail.upper().startswith(hint[-1]):
                tail = tail[1:].strip()
            return hint, tail
        return split_suffix(base, tail, catalog)
    if hint:
        return hint, clean
    return "", clean


def display_name(text, hint=None, catalog=None):
    code, name = parse_stock(text, hint, catalog)
    if code:
        return f"{name}({code})" if name else code
    return name


def recover_legacy(code, label, catalog=None):
    """Reverse the old formatter's loss: L元大台灣50正2(00631)
    -> 元大台灣50正2(00631L). Never strip a genuine name initial.
    """
    original = str(code).strip()
    c = normalize_code(original)
    if not c:
        return original, label
    m = PAREN_LABEL.fullmatch(str(label).strip())
    if m and normalize_code(m.group(2)) == c:
        full, name = split_suffix(c, m.group(1), catalog)
        if full != c:
            return full, f"{name}({full})"
    # Already valid alphanumeric code: do not alter the archived value.
    return original, label
