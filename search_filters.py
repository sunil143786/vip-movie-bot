"""Catalogue filter helpers, independent of Telegram and database connections."""
import re
from datetime import date

PAGE_SIZE = 8
FILTERS = {
    "lg": ("language", "Languages", ("all", "hindi", "english", "telugu", "tamil", "kannada", "malayalam", "bengali", "marathi", "gujarati", "punjabi", "dual", "multi", "japanese", "korean")),
    "ql": ("quality", "Qualities", ("all", "hdrip", "web-dl", "blu-ray", "hdr", "fhd", "240p", "360p", "480p", "540p", "720p", "960p", "1080p", "1440p", "2k", "2160p", "4k", "5k", "8k", "hevc")),
    "ep": ("episode", "Episodes", ("all",) + tuple(str(n) for n in range(1, 201))),
    "sn": ("season", "Seasons", ("all",) + tuple(str(n) for n in range(1, 51))),
    "yr": ("year", "Years", ("all",) + tuple(str(n) for n in range(date.today().year + 1, 1899, -1))),
}

TEXT = "(COALESCE(name,'') || ' ' || COALESCE(description,''))"


def filter_label(kind, value):
    if value == "all":
        return "All"
    if kind in ("ep", "sn"):
        return ("Episode " if kind == "ep" else "Season ") + value.zfill(2)
    return value.upper() if kind == "ql" else value.title()


def pattern_for(kind, value):
    if value not in FILTERS[kind][2] or value == "all":
        raise ValueError("Invalid filter")
    if kind == "sn":
        return rf"(^|[^[:alnum:]])(s|season[ ._-]*)0*{int(value)}([^[:digit:]]|$)"
    if kind == "ep":
        return rf"(^|[^[:alnum:]]|s[[:digit:]]+|e[[:digit:]]+)(e|ep[ ._-]*|episode[ ._-]*)0*{int(value)}([^[:digit:]]|$)"
    aliases = {
        "4k": "4k|2160p", "2160p": "2160p|4k", "2k": "2k|1440p", "fhd": "fhd|1080p", "5k": "5k|2880p", "8k": "8k|4320p", "hdrip": "hd[ ._-]*rip", "dual": "dual([ ._-]*audio)?",
        "multi": "multi([ ._-]*audio)?", "hevc": "hevc|x265|h265",
        "web-dl": "web[ ._-]*dl|webrip", "blu-ray": "blu[ ._-]*ray|bdrip|brrip",
    }
    return rf"(^|[^[:alnum:]])({aliases.get(value, re.escape(value))})([^[:alnum:]]|$)"


def build_where(mode, name, selections):
    if mode not in ("all", "free", "vip"):
        raise ValueError("Invalid mode")
    where = ["(%s='all' OR access=%s)"]
    args = [mode, mode]
    for term in re.findall(r"[^\W_]+", name.casefold())[:12]:
        where.append("(name ILIKE %s OR COALESCE(description,'') ILIKE %s)")
        args.extend(["%" + term + "%"] * 2)
    for kind, (field, _, _) in FILTERS.items():
        value = selections.get(field, "all")
        if value != "all":
            where.append(TEXT + " ~* %s")
            args.append(pattern_for(kind, value))
    return " AND ".join(where), args


def verification_stage(now, expiry, stage, checked_at, stages, second_gap, third_gap):
    """0 = access valid; 1/2/3 = next challenge. Legacy verifications stay valid."""
    if expiry is None or expiry <= now:
        return 1
    if checked_at is None or stage >= stages:
        return 0
    gap = second_gap if stage == 1 else third_gap
    return stage + 1 if now >= checked_at + gap * 3600 else 0
