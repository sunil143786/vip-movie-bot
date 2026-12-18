"""Local catalogue metadata; never requests external movie information."""
import re
from search_filters import build_where

SAMPLE_LIMIT = 200
MEDIA_WHERE = " AND file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document')"
LANGUAGES = ("Hindi", "English", "Tamil", "Telugu", "Kannada", "Malayalam", "Bengali", "Marathi", "Gujarati", "Punjabi", "Japanese", "Korean", "Dual Audio", "Multi Audio")
SEASON_RE = re.compile(r"(?<![A-Za-z0-9])(?:season[ ._-]*|s)0*(\d{1,2})(?=e\d|[^0-9A-Za-z]|$)", re.I)
EPISODE_RE = re.compile(r"(?<![A-Za-z0-9])(?:s\d{1,2})?(?:episode[ ._-]*|ep[ ._-]*|e)0*(\d{1,3})(?![A-Za-z0-9])", re.I)
YEAR_RE = re.compile(r"(?<![A-Za-z0-9])(?:19\d{2}|20\d{2})(?![A-Za-z0-9])")
QUALITY_RE = re.compile(r"(?<![A-Za-z0-9])(?:240p|360p|480p|540p|720p|960p|1080p|1440p|2160p|4320p|[2458]k|fhd)(?![A-Za-z0-9])", re.I)
FORMATS = (("WEB-DL", r"web[ ._-]*dl"), ("WEBRip", r"web[ ._-]*rip"), ("Blu-ray", r"blu[ ._-]*ray|bdrip|brrip"), ("HDRip", r"hd[ ._-]*rip"), ("HDTC", r"hdtc"), ("HDTS", r"hdts"))

def has_tag(value, pattern):
    return re.search(r"(?<![A-Za-z0-9])(?:" + pattern + r")(?![A-Za-z0-9])", value, re.I) is not None

def display_title(title):
    """Separate an explicitly requested season/episode from the title."""
    title = " ".join(str(title).split())
    match = SEASON_RE.search(title)
    if match and match.start()>0:
        tail = title[match.end():].strip()
        if not tail or EPISODE_RE.fullmatch(title[match.start():]) or EPISODE_RE.fullmatch(tail):
            return title[:match.start()].strip(" ._-()[]"), match.group(1)
    return title, None

def _joined(values, limit=6):
    seq=list(values)
    return " • ".join(str(v) for v in seq[:limit]) + (f" • +{len(seq)-limit} more" if len(seq)>limit else "")

def year_tags(names):
    return sorted({match.group() for name in names for match in YEAR_RE.finditer(str(name or "")[:1000])})

def fields(title, year, names):
    """Return only labels supported by the requested title or actual filename tags."""
    main, requested_season = display_title(title)
    values = [str(name or "")[:1000] for name in names]
    # The input title supplies only its explicit year/season; all other tags
    # come from filenames, not guesses about the underlying movie.
    detail = []
    if year: detail.append(("📅 Year", year))
    else:
        years=year_tags(values)
        if years: detail.append(("📅 Year" if len(years)==1 else "📅 Years", _joined(years)))
    seasons=sorted({int(match.group(1)) for name in values for match in SEASON_RE.finditer(name)})
    if requested_season: detail.append(("📺 Season", str(int(requested_season))))
    elif seasons: detail.append(("📺 Season tags", _joined(seasons)))
    episodes=sorted({int(match.group(1)) for name in values for match in EPISODE_RE.finditer(name)})
    if episodes: detail.append(("🎞 Episode tags", _joined(episodes)))
    langs=[label for label in LANGUAGES if any(has_tag(name, re.escape(label) if " " not in label else label.replace(" ", "[ ._-]*")) for name in values)]
    if langs: detail.append(("🌐 Language", _joined(langs)))
    quality={match.group().lower() for name in values for match in QUALITY_RE.finditer(name)}
    if quality:
        order=("240p","360p","480p","540p","720p","960p","1080p","fhd","1440p","2k","2160p","4k","5k","4320p","8k")
        detail.append(("✨ Quality", _joined(v.upper() if v.endswith("k") or v=="fhd" else v for v in order if v in quality)))
    formats=[label for label,pattern in FORMATS if any(has_tag(name,pattern) for name in values)]
    if formats: detail.append(("🎥 Format", _joined(formats)))
    return main, detail

async def matching_names(db, query):
    where,args=build_where("all",query,{})
    where+=MEDIA_WHERE
    total=int((await db("SELECT COUNT(*) FROM catalogue WHERE "+where,args))[0][0])
    rows=await db("SELECT name FROM catalogue WHERE "+where+" ORDER BY id DESC LIMIT "+str(SAMPLE_LIMIT),args) if total else []
    return total,[row[0] for row in rows]
