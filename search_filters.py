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




def _one_typo(a,b):
    """Single insertion/deletion/substitution or adjacent transposition."""
    if a==b:return True
    if abs(len(a)-len(b))>1:return False
    if len(a)==len(b):
        differences=[i for i,(x,y) in enumerate(zip(a,b)) if x!=y]
        return len(differences)==1 or (len(differences)==2 and differences[1]==differences[0]+1
            and a[differences[0]]==b[differences[1]] and a[differences[1]]==b[differences[0]])
    if len(a)>len(b):a,b=b,a
    return any(b[:i]+b[i+1:]==a for i in range(len(b)))


def lookup_spelling(sql,mode,terms,group=False):
    """Search actual matching filenames across the catalogue, not its first 5000 names."""
    from difflib import SequenceMatcher
    from web_portal import smart_search_patterns, smart_search_phrases
    query=" ".join(terms)
    if not 3<=len(query)<=75 or len(terms)>6 or not any(w.isalpha() for w in terms):
        return None,[]
    anchors=smart_search_patterns(terms)
    if not anchors:return None,[]
    eligible="(%s='all' OR c.access=%s) AND c.file_id IS NOT NULL AND c.file_id<>'' AND c.kind IN ('video','document') AND c.file_size>0"
    try:
        rows=sql("SELECT c.name,word_similarity(%s,c.name) AS score FROM catalogue c WHERE "+eligible+
                 " AND (c.name %%> %s OR c.name ILIKE ANY(%s::text[])) ORDER BY score DESC,c.id DESC LIMIT 600",
                 (query,mode,mode,query,anchors))
    except Exception:
        # Optional pg_trgm may not be installed on a hosting database.
        try:
            rows=sql("SELECT c.name FROM catalogue c WHERE "+eligible+
                     " AND c.name ILIKE ANY(%s::text[]) ORDER BY c.id DESC LIMIT 600",(mode,mode,anchors))
        except Exception:
            return None,[]
    corrected,suggestions=smart_search_phrases(terms,[r[0] for r in rows])
    if corrected and group:
        a=query.replace(" ","");b=corrected.replace(" ","")
        # Short transpositions (e.g. Kign -> King) are safe if the shared
        # scorer found a unique winner; longer guesses require a strong score.
        if not _one_typo(a,b) and (len(a)<6 or SequenceMatcher(None,a,b,autojunk=False).ratio()<0.86):
            corrected=None
    return corrected,suggestions
