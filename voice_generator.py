"""Small offline text-to-speech generator; no third-party API or shell execution."""
import subprocess
import threading

MAX_VOICE_TEXT=300
VOICE_TTL=300
VOICE_LANGUAGES={"hi":"Hindi","en":"English"}
_slots=threading.BoundedSemaphore(2)


class VoiceBusy(RuntimeError):
    pass


class VoiceError(RuntimeError):
    pass


def detect_language(text):
    return "hi" if any("\u0900"<=char<="\u097f" for char in text) else "en"


def validate_voice(text,language):
    text=text.strip()
    if language not in VOICE_LANGUAGES:
        raise ValueError("Choose Hindi or English.")
    if not text or len(text)>MAX_VOICE_TEXT:
        raise ValueError(f"Send 1–{MAX_VOICE_TEXT} characters.")
    if not any(char.isalnum() for char in text):
        raise ValueError("Send readable words or numbers.")
    return text


def synthesize_voice(text,language):
    text=validate_voice(text,language)
    if not _slots.acquire(blocking=False):
        raise VoiceBusy("Voice generator busy. Please try again shortly.")
    try:
        # User text is passed over stdin, never as an executable argument.
        wav=subprocess.run(
            ["espeak-ng","-v","hi" if language=="hi" else "en-us","-s","145","--stdin","--stdout"],
            input=text.encode("utf-8"),capture_output=True,check=True,timeout=20).stdout
        if not wav.startswith(b"RIFF") or len(wav)>16*1024*1024:
            raise VoiceError("Speech generation returned invalid audio.")
        ogg=subprocess.run(
            ["ffmpeg","-hide_banner","-loglevel","error","-f","wav","-i","pipe:0","-threads","1",
             "-c:a","libopus","-b:a","32k","-f","ogg","pipe:1"],
            input=wav,capture_output=True,check=True,timeout=20).stdout
        if not ogg.startswith(b"OggS") or len(ogg)>4*1024*1024:
            raise VoiceError("Voice encoding returned invalid audio.")
        return ogg
    except (OSError,subprocess.SubprocessError):
        # Do not expose subprocess diagnostics or echo private text.
        raise VoiceError("Voice generation unavailable. Please try later.") from None
    finally:
        _slots.release()
