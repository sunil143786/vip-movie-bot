"""Offline Unicode text styles for names, bios and captions.

Only ASCII letters/digits are remapped; original non-Latin text stays intact.
These are Unicode characters, not downloadable font files.
"""
import string

MAX_FONT_TEXT = 80
FONT_TTL = 300


def _alphabet(start, overrides=None):
    return "".join((overrides or {}).get(i,chr(start+i)) for i in range(26))


def _style(upper, lower, digits=None, upper_overrides=None, lower_overrides=None):
    source=string.ascii_uppercase+string.ascii_lowercase
    target=_alphabet(upper,upper_overrides)+_alphabet(lower,lower_overrides)
    if digits is not None:
        source+=string.digits
        target+=digits if isinstance(digits,str) else "".join(chr(digits+i) for i in range(10))
    return str.maketrans(source,target)


STYLE_MAPS=(
    ("Bold",_style(0x1D400,0x1D41A,0x1D7CE)),
    ("Italic",_style(0x1D434,0x1D44E,lower_overrides={7:"ℎ"})),
    ("Bold Italic",_style(0x1D468,0x1D482)),
    ("Script",_style(0x1D49C,0x1D4B6,upper_overrides={1:"ℬ",4:"ℰ",5:"ℱ",7:"ℋ",8:"ℐ",11:"ℒ",12:"ℳ",17:"ℛ"},lower_overrides={4:"ℯ",6:"ℊ",14:"ℴ"})),
    ("Bold Script",_style(0x1D4D0,0x1D4EA)),
    ("Gothic",_style(0x1D504,0x1D51E,upper_overrides={2:"ℭ",7:"ℌ",8:"ℑ",17:"ℜ",25:"ℨ"})),
    ("Double Line",_style(0x1D538,0x1D552,0x1D7D8,upper_overrides={2:"ℂ",7:"ℍ",13:"ℕ",15:"ℙ",16:"ℚ",17:"ℝ",25:"ℤ"})),
    ("Sans Bold",_style(0x1D5D4,0x1D5EE,0x1D7EC)),
    ("Mono",_style(0x1D670,0x1D68A,0x1D7F6)),
    ("Circle",_style(0x24B6,0x24D0,"⓪①②③④⑤⑥⑦⑧⑨")),
    ("Fullwidth",_style(0xFF21,0xFF41,0xFF10)),
    ("Small Caps",str.maketrans(string.ascii_uppercase+string.ascii_lowercase,"ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ"*2)),
)


def generate_styles(text):
    text=text.strip()
    if not text or len(text)>MAX_FONT_TEXT:
        raise ValueError("Send 1–80 characters.")
    result=[]
    seen={text}
    for label,table in STYLE_MAPS:
        styled=text.translate(table)
        if styled not in seen:
            result.append((label,styled))
            seen.add(styled)
    # Decorative borders work for non-Latin names too, without modifying the script.
    result.extend((("Royal",f"꧁༒ {text} ༒꧂"),("Sparkle",f"✦ {text} ✦"),("Hearts",f"♡ {text} ♡")))
    return result
