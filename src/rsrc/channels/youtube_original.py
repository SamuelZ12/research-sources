"""The YouTube transcript policy: which caption track is the video's own language, a caption file
as timed lines, and which videos may be given to speech recognition. Pure functions;
`rsrc.channels.youtube` makes the runs.

yt-dlp's metadata is untrusted input. A language that cannot be told is never read as "no
captions", and a translated track is never chosen.
"""

import html
import re
from urllib.parse import parse_qs, urlsplit

ORIGINAL = 10  # yt-dlp's language_preference for the audio YouTube names as the original
# The languages Qwen3-ASR recognises, as primary subtags.
ASR_LANGUAGES = frozenset("zh en yue ar de fr es pt id it ko ru th vi ja tr hi ms nl sv da fi pl cs fil fa el ro hu mk"
                          .split())
MAX_MEDIA_SECONDS = 600
LIVE = ("is_live", "is_upcoming", "post_live")  # yt-dlp's live_status while a stream has no final recording

# A caption tag (`<c>`, `</i>`, `<v.loud Ann>`) or an inline timestamp (`<00:00:01.200>`); not a
# comparison such as `x < y and z > w` in recognised speech.
_TAG = re.compile(r"</?(?:c|i|b|u|v|ruby|rt|lang)(?:[.\s][^<>]*)?>|<\d+:[\d:.]+>")
_VOICE = re.compile(r"<v(?:\.[^\s<>]*)?[ \t]+([^\s<>][^<>]*)>")
# A cue's timing line, WebVTT (`00:01.000`, hours optional) or SRT (`00:00:01,000`).
_STAMP = r"(?:(\d{1,4}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
_TIMING = re.compile(rf"{_STAMP}\s+-->\s+{_STAMP}")
CHUNK_SECONDS = 20  # a transcript line spans about this long, so a quote can be found by its time
_ONE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")  # one language tag, not a '+'-joined selection
_LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")


class Unavailable(Exception):
    """The policy gives no transcript; `status` is the reason."""

    def __init__(self, status: str, note: str | None = None):
        super().__init__(status)
        self.status = status
        self.note = note


def marked_original(info: dict) -> set[str]:
    """The audio languages yt-dlp marks as the original (more than one only if the metadata is odd)."""
    formats = info.get("formats")
    return {f["language"] for f in (formats if isinstance(formats, list) else [])
            if isinstance(f, dict) and f.get("language_preference") == ORIGINAL and isinstance(f.get("language"), str)}


def _original(info: dict, originals: set[str]) -> str:
    """The one `-orig` caption language that is the video's own audio.

    yt-dlp labels the speech-recognition track of every dub `-orig`, so a dubbed video has many;
    the audio language it marks as original decides. With none marked, `-orig` tracks that share
    one primary subtag (en, en-US) are one language listed per region, not dubs, and the video's
    stated language picks among them. Audio codes can be regional (en-US) where caption codes are
    bare (en), so a primary-subtag match counts when it is the only one. It cannot tell regional
    variants apart: an en-US original with a separate en-GB dub and one en-orig track is accepted."""
    marked = marked_original(info)
    if marked:
        declared = next(iter(marked)) if len(marked) == 1 else None
    elif len({o.split("-")[0] for o in originals}) == 1:
        declared = info.get("language") or (next(iter(originals)) if len(originals) == 1 else None)
    else:
        declared = None
    if isinstance(declared, str) and _ONE_TAG.fullmatch(declared):
        primary = declared.split("-")[0]
        matches = originals & {declared} or {o for o in originals if o.split("-")[0] == primary}
        if len(matches) == 1:
            return matches.pop()
    raise Unavailable("ambiguous_original_language")


def _translated(row: dict) -> bool:
    """Whether a caption row is a translation: YouTube's machine translation, not what was said.
    An address that cannot be read counts as one, so its track is never chosen."""
    url = row.get("url")
    if not isinstance(url, str):
        return False
    try:
        return "tlang" in parse_qs(urlsplit(url).query)
    except ValueError:
        return True


_SCRIPTS = {"CN": "Hans", "SG": "Hans", "MY": "Hans", "TW": "Hant", "HK": "Hant", "MO": "Hant"}


def _variant(code: str) -> tuple[str | None, str | None, bool]:
    """(script, region, whether a name follows) of a caption code. YouTube adds the name an uploader
    gave a track to its code (`en-nP7-2PuUl7o`)."""
    script, region, rest = re.fullmatch(r"[^-]+(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|\d{3}))?(?:-(.*))?", code, re.S).groups()
    if region in _SCRIPTS and code.startswith("zh"):  # zh-TW is written as zh-Hant is
        script, region = script or _SCRIPTS[region], None
    return script, region, rest is not None


def _spoken(info: dict, language: str) -> str:
    """The most exact code known for the speech: caption codes can be bare (pt) where the audio's or
    the video's own language names a region (pt-BR)."""
    marked = marked_original(info)
    for code in (language, *(marked if len(marked) == 1 else ()), info.get("language")):
        if (isinstance(code, str) and _LANGUAGE.fullmatch(code) and code.split("-")[0] == language.split("-")[0]
                and any(_variant(code)[:2])):
            return code
    return language


def _uploaded_codes(info: dict, language: str) -> tuple[list[str], list[str]]:
    """The uploaded tracks in `language`, best first, and those in another variant of it (pt-PT for
    pt-BR, zh-Hant for zh-Hans), which can be translations. A track that leaves out the region or
    script, or names one the video leaves out, is in the video's language."""
    spoken = _spoken(info, language)
    script, region, _ = _variant(spoken)
    same, other = [], []
    for code, rows in info["subtitles"].items():
        if rows and code.split("-")[0] == language.split("-")[0]:
            theirs = _variant(code)
            clash = any(a and b and a != b for a, b in zip((script, region), theirs))
            (other if clash and code != language else same).append(code)
    same.sort(key=lambda code: (code != language, code != spoken, _variant(code)[2], len(code), code))
    return same, sorted(other)


def variant_note(info: dict, track: str | None, source: str | None, language: str) -> str | None:
    """What to say when the uploader supplied captions in several variants of the video's language, or
    only in one the video is not in."""
    same, other = _uploaded_codes(info, language)
    spoken = _spoken(info, language)
    if source == "automatic" and (unused := same + other):
        return f"uploaded captions not used: {', '.join(unused)}; the video is in {spoken}"
    rivals = [code for code in same if code != track and not (_variant(code)[2] and _variant(code)[:2] in
                                                              ((None, None), _variant(track or code)[:2]))]
    if source == "uploaded" and track not in (language, spoken) and rivals:
        return f"used the uploaded {track} captions; there are also {', '.join(rivals)}, and YouTube says only {spoken}"
    return None


def choose_track(info: dict) -> tuple[str | None, str | None, str]:
    """(track code, "uploaded" or "automatic", language) for the caption track in the video's own
    language, an uploaded one first; (None, None, language) when the video has no caption track at all.

    Raises Unavailable when the maps are malformed, the language cannot be told, or the only
    tracks are translations or in another language."""
    maps = (info.get("subtitles"), info.get("automatic_captions"))
    if not all(isinstance(m, dict) for m in maps) or any(
            not isinstance(code, str) or not isinstance(rows, list) for m in maps for code, rows in m.items()):
        raise Unavailable("invalid_caption_metadata")
    uploaded, automatic = maps
    originals = {code.removesuffix("-orig") for code, rows in automatic.items() if rows and code.endswith("-orig")}
    language = _original(info, originals) if originals else info.get("language")
    if not isinstance(language, str) or not _LANGUAGE.fullmatch(language):
        raise Unavailable("unknown_original_language")
    for source, tracks, codes in (("uploaded", uploaded, _uploaded_codes(info, language)[0]),
                                  ("automatic", automatic, (language + "-orig", language))):
        for code in codes:
            rows = tracks.get(code, [])
            if rows and all(isinstance(row, dict) for row in rows) and not any(_translated(row) for row in rows):
                return code, source, language
    if any(rows for m in maps for rows in m.values()):
        other = _uploaded_codes(info, language)[1]
        raise Unavailable("original_caption_unavailable",
                          variant_note(info, None, "automatic", language) if other else None)
    return None, None, language


def listed(info: dict) -> dict:
    """What a video's metadata lists, as codes only (never an address): its uploaded caption
    tracks, its automatic tracks that are not translations, and the audio marked original."""
    def codes(tracks, keep=lambda rows: True) -> list[str]:
        return sorted(code for code, rows in (tracks.items() if isinstance(tracks, dict) else ())
                      if isinstance(rows, list) and rows and keep(rows))

    return {
        "uploaded": codes(info.get("subtitles")),
        "automatic": codes(info.get("automatic_captions"),
                           lambda rows: not any(isinstance(row, dict) and _translated(row) for row in rows)),
        "audio_original": sorted(marked_original(info)),
    }


def check_recognisable(info: dict, language: str) -> None:
    """Raises Unavailable unless speech recognition may be tried on this video: a language the
    model knows, and a finished recording of at most ten minutes."""
    if language.split("-")[0] not in ASR_LANGUAGES:
        raise Unavailable("unsupported_asr_language")
    duration = info.get("duration")
    # The range test also refuses NaN and infinity, and is safe on an integer no float holds.
    if (isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not 0 < duration <= MAX_MEDIA_SECONDS or info.get("live_status") in LIVE):
        raise Unavailable("media_duration_limit")


def _seconds(hours, minutes, seconds, fraction):
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, "0")) / 1000


def caption_cues(text: str, *, scrolling: bool = True) -> list[tuple[float, str]]:
    """A WebVTT or SRT caption file as (start in seconds, spoken line) pairs, in order.

    Only cue payload is kept: the lines after a timing line, up to the next empty line. That drops
    the header, note and style blocks, cue numbers, and the timings' settings. Tags are removed,
    except that a voice tag `<v Ann>` becomes `Ann: `; entities are decoded and whitespace
    collapsed. With `scrolling` (YouTube's automatic captions repeat each line as it scrolls up), a
    repeated line keeps its first timestamp while its cues touch or overlap. After a gap it is
    counted as speech again."""
    cues: list[tuple[float, str]] = []
    previous, last_end = [], -1.0
    for start, end, lines in _caption_blocks(text):
        overlap = _rolling_overlap(previous, lines) if scrolling and start <= last_end else 0
        cues.extend((start, line) for line in lines[overlap:])
        last_end = max(last_end, end) if overlap == len(lines) else end
        previous = lines
    return cues


def _rolling_overlap(previous, current):
    """Length of the longest suffix of the old cue that starts the new one."""
    size = min(len(previous), len(current))
    if size == 1:
        return int(previous[-1] == current[0])
    lines = current[:size] + [None] + previous[-size:]
    prefix = [0] * len(lines)
    for i in range(1, len(lines)):
        n = prefix[i - 1]
        while n and lines[n] != lines[i]:
            n = prefix[n - 1]
        prefix[i] = n + (lines[n] == lines[i])
    return prefix[-1]


def _caption_blocks(text):
    start, end, lines = None, None, []
    rows = text.splitlines()
    for i, raw in enumerate(rows):
        timing = _TIMING.match(raw.lstrip(" \t"))
        # Automatic tracks use spaces inside cues. Only treat padding as a
        # separator when a cue number and its timing line follow it.
        if (lines and raw and not raw.strip(" \t") and i + 2 < len(rows)
                and rows[i + 1].strip().isdigit() and _TIMING.match(rows[i + 2].lstrip(" \t"))):
            raw = ""
        if timing or not raw:
            if start is not None and lines:
                yield start, end, lines
            start, lines = None, []
            if timing:
                fields = timing.groups()
                start, end = _seconds(*fields[:4]), _seconds(*fields[4:])
        elif start is not None:
            line = _VOICE.sub(lambda m: " " + m[1].strip() + ": ", raw)
            line = " ".join(html.unescape(_TAG.sub("", line)).split())
            if line:
                lines.append(line)
    if start is not None and lines:
        yield start, end, lines


def timed_transcript(cues: list[tuple[float, str]], words: int) -> tuple[str, int]:
    """The first `words` spoken words as lines of about `CHUNK_SECONDS` each, every line led by the
    time its first caption starts (`[MM:SS]`, or `[H:MM:SS]` from an hour on), and the count of
    all spoken words."""
    lines, chunk, at, kept, total = [], [], 0.0, 0, 0
    for start, line in cues:
        spoken = line.split()
        total += len(spoken)
        spoken = spoken[:max(words - kept, 0)]
        if not spoken:
            continue
        kept += len(spoken)
        if chunk and start - at >= CHUNK_SECONDS:
            lines.append(f"[{clock(at)}] {' '.join(chunk)}")
            chunk = []
        if not chunk:
            at = start
        chunk += spoken
    if chunk:
        lines.append(f"[{clock(at)}] {' '.join(chunk)}")
    return "\n".join(lines), total


def clock(seconds: float) -> str:
    whole = int(seconds)
    if whole >= 3600:
        return f"{whole // 3600}:{whole // 60 % 60:02d}:{whole % 60:02d}"
    return f"{whole // 60:02d}:{whole % 60:02d}"
