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
        if len(term)>=3 and len(set(term))==1 and term.isalpha():
            # A repeated-letter title such as RRR is a whole word, not Grrr.
            where.append("name ~* %s")
            args.append(r"(^|[^[:alnum:]])"+re.escape(term)+r"([^[:alnum:]]|$)")
        else:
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


def _collapse_repeats(word):
    return re.sub(r"([^\W\d_])\1+",r"\1",word)


def _repeated_title(terms):
    if len(terms)==1 and len(terms[0])>=3 and terms[0].isalpha() and len(set(terms[0]))==1:
        return terms[0][0]*3
    return None


def lookup_spelling(sql,mode,terms,group=False):
    """Find actual catalogue names, tolerate repeated letters, and keep ambiguous matches selectable."""
    from difflib import SequenceMatcher
    from web_portal import smart_search_patterns, smart_search_phrases
    query=" ".join(terms)
    if not 3<=len(query)<=75 or len(terms)>6 or not any(w.isalpha() for w in terms):
        return None,[]
    repeat=_repeated_title(terms)
    normalized=[_collapse_repeats(w) if w.isalpha() else w for w in terms]
    lookup_terms=[repeat] if repeat else terms
    # Preserve original anchors first; add variants for accidental double letters.
    anchors=smart_search_patterns(lookup_terms)
    if not repeat:
        anchors=list(dict.fromkeys(anchors+smart_search_patterns(normalized)))[:48]
    if not anchors:return None,[]
    eligible="(%s='all' OR c.access=%s) AND c.file_id IS NOT NULL AND c.file_id<>'' AND c.kind IN ('video','document') AND c.file_size>0"
    search_query=repeat or query
    try:
        rows=sql("SELECT c.name,word_similarity(%s,c.name) AS score FROM catalogue c WHERE "+eligible+
                 " AND (c.name %%> %s OR c.name ILIKE ANY(%s::text[])) ORDER BY score DESC,c.id DESC LIMIT 600",
                 (search_query,mode,mode,search_query,anchors))
    except Exception:
        try:
            rows=sql("SELECT c.name FROM catalogue c WHERE "+eligible+
                     " AND c.name ILIKE ANY(%s::text[]) ORDER BY c.id DESC LIMIT 600",(mode,mode,anchors))
        except Exception:
            return None,[]
    names=[r[0] for r in rows]
    if repeat:
        # Do not mistake another word containing RRR for the actual RRR title.
        found=any(repeat in re.findall(r"[^\W_]+",str(n).casefold()) for n in names)
        return (repeat,[]) if found else (None,[])
    corrected,suggestions=smart_search_phrases(terms,names)
    if normalized!=terms:
        _,extra=smart_search_phrases(normalized,names)
        suggestions=list(dict.fromkeys(suggestions+extra))
    if not suggestions:
        return None,[]
    a=query.replace(" ","")
    collapsed=_collapse_repeats(a)
    def score(candidate):
        b=candidate.replace(" ","")
        raw=SequenceMatcher(None,a,b,autojunk=False).ratio()
        reduced=SequenceMatcher(None,collapsed,_collapse_repeats(b),autojunk=False).ratio()
        # Minor penalty for relying on repeat normalization.
        return max(raw,reduced-0.02)
    ranked=sorted(suggestions,key=lambda phrase:(-score(phrase),abs(len(phrase)-len(query)),phrase))
    best=ranked[0]
    confidence=score(best)
    unique=len(ranked)==1 or confidence-score(ranked[1])>=0.06
    single=_one_typo(a,best.replace(" ",""))
    # Short titles need a single edit. Longer titles can tolerate repeated
    # characters and more than one edit, but only with a clear winner.
    threshold=0.75 if single else 0.81 if len(a)>=6 else 0.86
    if unique and confidence>=threshold and (single or len(a)>=6 or not group):
        return best,ranked[:3]
    # Strong but ambiguous near matches should be shown as choices, not ignored.
    return None,[phrase for phrase in ranked if score(phrase)>=0.75][:3]
