#!/usr/bin/env python3
"""
mediasort.py -- Turn a flat, messy media dump into a Plex/Jellyfin layout.

Resulting structure:

    Movies/
        Title (Year)/Title (Year).mkv
        Title (Year)/Title (Year).nfo        (if a .nfo was present)
    TV Shows/
        Show (Year)/Season 01/Show - S01E01 - Episode Title.mkv
    _Duplicates/
        <duplicate video files>              (never deleted; only quarantined)

Behaviour:
  * DRY RUN by default. Pass --apply to actually move files.
  * After moving, empty source directories are pruned by default; pass
    --no-prune-empty to keep them.
  * Pass --hardlink to hard-link files into the library instead of moving them.
    Source files stay in place (active torrents keep seeding) and no data is
    copied; source and destination must be on the same filesystem. In this mode
    junk is not deleted, empty folders are not pruned, and duplicate losers are
    left in the source (reported as notes).
  * Scans into scene-release folders (YTS, GalaxyRG, PSA, ...) to find the video.
  * Recognises dotted (Movie.2024.1080p...) and spaced (Show S02E05 Title 1080p...)
    names, season packs (Show.S02, "Season 1", "...S01.COMPLETE"), and simple
    anime numbering ("... - 01 [1080p]").
  * Moves .nfo beside the video. Subtitle files (.srt/.ass/.ssa/.sub/.idx/.vtt/
    .sup, including inside Subs/ folders) are moved too and renamed to the
    video name with a language tag, e.g. "Movie (2024).en.srt".
  * Deletes .aria2/.torrent only once their video has been moved. Also removes
    scene clutter from processed release folders (release-info .txt, site
    .jpg/.png logos & screenshots, .xml resume files, .exe installers, checksums
    .sfv/.md5/.sha1, .url) once the folder's videos are gone. Local Plex
    artwork (poster.jpg/fanart.png/folder.jpg/...) is preserved. Leaves .img
    and unknown files untouched.
  * Duplicates (same title+year, or same show+season+episode) are resolved by
    keeping the newest file (by modification time) by default; losers go to
    _Duplicates/. Use --duplicates keep-largest to prefer the biggest file.
  * Writes nothing except the media changes. A dry run prints the full plan
    (including each subtitle mapping); --apply prints each operation live as it
    happens instead. Warnings (guessed episodes, no-year titles, orphan/leftover
    files, failures) are printed to stdout at the end.

Python 3.8+, standard library only.
"""

from __future__ import annotations

import argparse
import errno
import os
import re
import shutil
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

VIDEO_EXTS = {
    ".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".m2ts",
    ".wmv", ".mpg", ".mpeg", ".webm", ".flv", ".ogv", ".vob",
}
JUNK_EXTS = {".aria2", ".torrent"}

# Scene-release clutter found inside release folders: release-info text, site
# logos/screenshots, checksums, installers and player-resume metadata. Deleted
# only after the folder's videos have been moved.
SCENE_JUNK_EXTS = {
    ".txt", ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".xml", ".exe", ".url", ".sfv", ".md5", ".sha1",
}

# Never delete image files whose stem is a recognised local-artwork name.
PLEX_ART_STEMS = {
    "poster", "fanart", "folder", "banner", "logo", "thumb", "landscape",
    "backdrop", "clearart", "disc", "discart", "character", "keyart",
}

SUBTITLE_EXTS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup"}

# Language words/codes -> short ISO-style tag used in the subtitle filename.
LANG_MAP = {
    "en": "en", "eng": "en", "english": "en",
    "de": "de", "ger": "de", "german": "de", "deutsch": "de",
    "fr": "fr", "fre": "fr", "french": "fr", "francais": "fr",
    "es": "es", "spa": "es", "spanish": "es", "latino": "es",
    "it": "it", "ita": "it", "italian": "it",
    "pt": "pt", "por": "pt", "portuguese": "pt", "pob": "pt",
    "nl": "nl", "dut": "nl", "dutch": "nl",
    "ru": "ru", "rus": "ru", "russian": "ru",
    "ja": "ja", "jpn": "ja", "japanese": "ja",
    "ko": "ko", "kor": "ko", "korean": "ko",
    "zh": "zh", "chi": "zh", "chs": "zh", "cht": "zh", "chinese": "zh",
    "ar": "ar", "ara": "ar", "arabic": "ar",
    "hi": "hi", "hin": "hi", "hindi": "hi",
    "ta": "ta", "tam": "ta", "te": "te", "tel": "te",
    "pl": "pl", "pol": "pl", "polish": "pl",
    "tr": "tr", "tur": "tr", "turkish": "tr",
    "sv": "sv", "swe": "sv", "swedish": "sv",
    "da": "da", "dan": "da", "danish": "da",
    "no": "no", "nor": "no", "norwegian": "no",
    "fi": "fi", "fin": "fi", "finnish": "fi",
    "el": "el", "gre": "el", "greek": "el",
    "he": "he", "heb": "he", "hebrew": "he",
    "cs": "cs", "cze": "cs", "czech": "cs",
    "hu": "hu", "hun": "hu", "hungarian": "hu",
    "ro": "ro", "rum": "ro", "ron": "ro", "romanian": "ro",
    "uk": "uk", "ukr": "uk", "ukrainian": "uk",
    "vi": "vi", "vie": "vi", "vietnamese": "vi",
    "th": "th", "tha": "th", "thai": "th",
    "id": "id", "ind": "id", "indonesian": "id",
    "ms": "ms", "may": "ms", "malay": "ms",
    "sr": "sr", "hr": "hr", "sl": "sl", "sk": "sk", "slo": "sk",
    "bg": "bg", "bul": "bg", "fa": "fa", "per": "fa", "persian": "fa",
}

SKIP_DIR_NAMES = {
    "subs", "sub", "subtitles", "sample", "samples", "extras", "featurettes",
}

# Tokens that, once reached, mark the end of the title/episode name.
MARKER_WORDS = {
    "web", "webrip", "web-rip", "webdl", "web-dl", "bluray", "blu-ray",
    "brrip", "bdrip", "bdremux", "remux", "hdtv", "dvdrip", "dvd", "hdcam",
    "cam", "camrip", "telesync", "screener", "scr", "dvdscr", "hdrip",
    "amzn", "nf", "netflix", "atvp", "dsnp", "hmax", "pcok", "hulu",
    "itunes", "ita", "eng", "ger", "german", "korean", "japanese", "chinese",
    "french", "spanish", "hindi", "tamil", "telugu", "dubbed", "dual",
    "multi", "multi-audio", "multiaudio", "multi-subs", "subs", "proper",
    "repack", "remastered", "extended", "unrated", "imax", "complete",
    "x264", "x265", "h264", "h265", "hevc", "avc", "av1",
    "10bit", "10-bit", "8bit", "12bit",
    "aac", "ac3", "eac3", "dd", "ddp", "dd+", "dts", "truehd", "atmos",
    "flac", "opus", "lpcm", "yts", "yts.mx", "yts.lt", "yts.bz",
    "yify", "galaxyrg", "galaxyrg265", "galaxytv", "tgx", "rarbg", "psa",
    "lama", "ukb", "kontrast", "neonoir", "asiimov", "rapta", "primefix",
    "jklink1", "enyahd", "mghw", "flux", "ntb", "ethel", "successfulcrab",
    "megusta", "elite", "kyogo", "mircrew", "rmteam", "hodl", "t3nzin",
    "vyndros", "poke", "eztv", "eztvx", "bluebird", "edge2020",
}

TV_EP_RE = re.compile(r"(?i)\bS(\d{1,2})\s*[.\-_ ]?\s*E(\d{1,3})\b")
SEASON_RE = re.compile(r"(?i)\bSeason\s*(\d{1,2})\b")
BARE_S_RE = re.compile(r"(?i)\bS(\d{1,2})\b")
YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
ANIME_EP_RE = re.compile(r"[-– ]\s*(\d{1,3})(?:v\d+)?\s*(?:\[|\(|$)")

# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #

def normalize_name(text: str) -> str:
    """Make a filename/folder name easy to parse (but keep decimals like 2.0)."""
    s = text.strip()
    s = re.sub(r"(?i)^\s*www\.[a-z0-9.-]+\s*-\s*", "", s)   # www.UIndex.org -
    s = re.sub(r"^\s*\[[^\]]+\]\s*", "", s)                  # [Judas]
    # protect single-digit decimals so "M3GAN 2.0" / "DDP5.1" survive, while
    # still splitting boundaries such as "2024.1080p" or "x265.10bit"
    s = re.sub(r"(?<!\d)(\d)\.(\d)(?!\d)", "\\1\x00\\2", s)
    s = s.replace(".", " ").replace("_", " ")
    s = s.replace("\x00", ".")
    # split bracket/paren groups into separate tokens
    s = re.sub(r"([\[\]{}()])", r" \1 ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def is_marker(token: str) -> bool:
    t = token.lower().strip("[](){}.,;:!?")
    if not t:
        return False
    if t in MARKER_WORDS:
        return True
    head = t.split("-", 1)[0]
    if head in MARKER_WORDS:
        return True
    if re.fullmatch(r"\d{3,4}p", t):
        return True
    if re.fullmatch(r"[xh]\.?26[45]", head) or re.fullmatch(r"x26[45]", head):
        return True
    if re.fullmatch(r"(4k|uhd|hd|sd)", t):
        return True
    if re.fullmatch(r"\d+ch", t):
        return True
    if re.match(r"^(ddp|dd|aac|ac3|eac3|dts|truehd|atmos|flac|opus)\d*", head):
        return True
    if re.search(r"(web|bluray|brrip|hdtv|dvdrip|remux|cam|screener)", t):
        return True
    return False


def cut_at_marker(s: str) -> str:
    tokens = s.split()
    for i, tok in enumerate(tokens):
        if is_marker(tok):
            return " ".join(tokens[:i])
    return " ".join(tokens)


def extract_year(s: str) -> Optional[int]:
    matches = YEAR_RE.findall(s)
    if not matches:
        return None
    try:
        return int(matches[-1])
    except ValueError:
        return None


def cleanup_text(s: str, remove_year: bool = False) -> str:
    s = re.sub(r"[\[\]{}()]", " ", s)
    if remove_year:
        s = YEAR_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" -_.:,;")


def smart_title(s: str) -> str:
    """Title-case only all-lower/all-upper strings; leave mixed case alone."""
    if not s:
        return s
    if s.islower():
        pass
    elif s.isupper() and not re.search(r"[A-Za-z]\d|\d[A-Za-z]", s):
        pass
    else:
        return s
    small = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in",
             "of", "on", "or", "the", "to", "with", "vs"}
    out = []
    for i, w in enumerate(s.split()):
        lw = w.lower()
        if i > 0 and lw in small:
            out.append(lw)
        elif w[:1].isalpha():
            out.append(w[:1].upper() + w[1:].lower())
        else:
            out.append(w)
    return " ".join(out)


def normalize_show(s: str) -> str:
    s = re.sub(r"(?i)\bSeason\s*\d+\b", " ", s)
    s = re.sub(r"(?i)\bS\d{1,2}\b", " ", s)
    s = re.sub(r"(?i)\bCOMPLETE\b", " ", s)
    s = re.sub(r"\s+", " ", s)
    return smart_title(s.strip(" -_.:,;"))


def group_key_text(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def sanitize_component(s: str) -> str:
    s = s.replace("/", "-").replace("\\", "-")
    s = re.sub(r"[\x00-\x1f<>:\"|?*]", "", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s or "Unknown"


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

def parse_movie(name: str) -> Tuple[str, Optional[int]]:
    raw = normalize_name(name)
    year = extract_year(raw)
    title = smart_title(cleanup_text(cut_at_marker(raw), remove_year=True))
    if not title:
        title = cleanup_text(raw, remove_year=True) or name
    return title, year


def parse_tv_episode(name: str):
    """Return (show, year, season, episode, episode_title) or None."""
    raw = normalize_name(name)
    m = TV_EP_RE.search(raw)
    if not m:
        return None
    season, episode = int(m.group(1)), int(m.group(2))
    year = extract_year(raw)
    show = normalize_show(cleanup_text(cut_at_marker(raw[:m.start()]), True))
    ep_title = smart_title(cleanup_text(cut_at_marker(raw[m.end():]), True))
    if not show:
        show = "Unknown Show"
    return show, year, season, episode, ep_title


def parse_season_folder(name: str):
    """Return (show, year, season) for a season pack folder, or None."""
    raw = normalize_name(name)
    year = extract_year(raw)
    m = SEASON_RE.search(raw)
    if not m:
        m = BARE_S_RE.search(raw)
    if not m:
        return None
    season = int(m.group(1))
    remainder = raw[:m.start()] + " " + raw[m.end():]
    show = normalize_show(cleanup_text(cut_at_marker(remainder), True))
    if not show:
        show = "Unknown Show"
    return show, year, season


def anime_episode(stem: str) -> Optional[int]:
    m = ANIME_EP_RE.search(normalize_name(stem))
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------------- #
# Filesystem helpers
# --------------------------------------------------------------------------- #

@dataclass
class Item:
    kind: str                      # "movie" | "tv"
    title: str
    year: Optional[int]
    video: Path
    entry: Path                    # top-level source entry (file or folder)
    nfo: Optional[Path] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    ep_title: str = ""
    size: int = 0
    subtitles: List[Path] = field(default_factory=list)

    def key(self):
        if self.kind == "movie":
            return ("movie", group_key_text(self.title), self.year)
        return ("tv", group_key_text(self.title), self.season, self.episode)


def file_size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def file_mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def is_junk(p: Path) -> bool:
    """True for download markers and scene clutter that is safe to delete."""
    ext = p.suffix.lower()
    if ext in JUNK_EXTS:
        return True
    if ext not in SCENE_JUNK_EXTS:
        return False
    # Protect local Plex/Jellyfin artwork such as poster.jpg / fanart.png.
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".bmp"):
        stem = p.stem.lower()
        if stem in PLEX_ART_STEMS:
            return False
        if stem.startswith("season") and stem.endswith("poster"):
            return False
    return True


def collect_subtitles(root: Path, recursive: bool = True) -> List[Path]:
    base = root.parent if root.is_file() else root
    try:
        iterator = base.rglob("*") if recursive else base.iterdir()
    except OSError:
        return []
    out = [p for p in iterator
           if p.is_file() and p.suffix.lower() in SUBTITLE_EXTS]
    out.sort(key=lambda p: str(p).lower())
    return out


def sub_matches_video(sub: Path, video: Path,
                      season: Optional[int], episode: Optional[int]) -> bool:
    ss, vs = sub.stem.lower(), video.stem.lower()
    if ss == vs or ss.startswith(vs) or vs.startswith(ss):
        return True
    m = TV_EP_RE.search(normalize_name(sub.stem))
    if m and season is not None and episode is not None:
        return int(m.group(1)) == season and int(m.group(2)) == episode
    return False


def detect_language(sub: Path, video: Path) -> str:
    stem = sub.stem
    rest = stem[len(video.stem):] if stem.lower().startswith(video.stem.lower()) else ""
    tokens = [t for t in re.split(r"[._\-\s()\[\]]+", rest) if t]
    if not tokens:
        tokens = [t for t in re.split(r"[._\-\s()\[\]]+", stem) if t]
    # In subtitle names "HI" means hearing-impaired (an SDH marker), not Hindi.
    # Real Hindi uses "hin"/"hindi". Only a bare lowercase "hi", with no other
    # SDH marker nearby, is treated as Hindi.
    has_sdh_context = any(
        t.lower() in ("sdh", "cc") or (t.lower() == "hi" and not t.islower())
        for t in tokens)
    # "English (UK)" / "English (GB)" are English variants; the region code must
    # not be read as Ukrainian (uk).
    english_context = any(
        t.lower() in ("en", "eng", "english") for t in tokens)
    langs: List[str] = []
    flags: List[str] = []
    for tok in tokens:
        key = tok.lower()
        if key in ("uk", "gb") and english_context:
            continue
        if key == "hi":
            if not tok.islower() or has_sdh_context:
                if "sdh" not in flags:
                    flags.append("sdh")
            elif "hi" not in langs:
                langs.append("hi")
        elif key in LANG_MAP:
            if LANG_MAP[key] not in langs:
                langs.append(LANG_MAP[key])
        elif key in ("forced", "foreign") and "forced" not in flags:
            flags.append("forced")
        elif key in ("sdh", "cc") and "sdh" not in flags:
            flags.append("sdh")
    if not langs and not flags:
        stripped = rest.strip("._- ")
        fallback = sanitize_component(stripped).lower() if stripped else ""
        if fallback and len(fallback) <= 24 and not re.search(r"\d{3,4}p", fallback):
            return fallback
        return ""
    return ".".join(langs + flags)


def subtitle_target(dest_video: Path, sub: Path, lang: str,
                    used: set) -> Path:
    ext = sub.suffix.lower()
    base = dest_video.stem + ("." + lang if lang else "")
    candidate = dest_video.parent / (base + ext)
    i = 2
    while candidate in used or candidate.exists():
        candidate = dest_video.parent / ("%s.%d%s" % (base, i, ext))
        i += 1
    used.add(candidate)
    return candidate


def collect_videos(folder: Path) -> List[Path]:
    out: List[Path] = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIR_NAMES]
        for f in files:
            p = Path(root) / f
            if p.suffix.lower() in VIDEO_EXTS and "sample" not in f.lower():
                out.append(p)
    out.sort(key=lambda p: str(p).lower())
    return out


def find_nfo(video: Path, prefer_dir: Optional[Path] = None) -> Optional[Path]:
    exact = video.with_suffix(".nfo")
    if exact.is_file():
        return exact
    siblings = [p for p in video.parent.iterdir()
                if p.is_file() and p.suffix.lower() == ".nfo"]
    same_stem = [p for p in siblings if p.stem.lower() == video.stem.lower()]
    if same_stem:
        return same_stem[0]
    if len(siblings) == 1:
        return siblings[0]
    if prefer_dir is not None:
        all_nfo = [p for p in prefer_dir.rglob("*")
                   if p.is_file() and p.suffix.lower() == ".nfo"]
        if len(all_nfo) == 1:
            return all_nfo[0]
    return None


# --------------------------------------------------------------------------- #
# Building items from the source tree
# --------------------------------------------------------------------------- #

def is_tv_name(name: str) -> bool:
    raw = normalize_name(name)
    return bool(TV_EP_RE.search(raw) or SEASON_RE.search(raw)
                or BARE_S_RE.search(raw) or "complete" in name.lower())


def build_movie_item(video: Path, source_name: str, entry: Path,
                     review: List[str],
                     subtitles: Optional[List[Path]] = None) -> Item:
    title, year = parse_movie(source_name)
    if year is None:
        review.append("No year for: %s  ->  %s" % (video.name, title))
    return Item("movie", title, year, video, entry,
                nfo=find_nfo(video), size=file_size(video),
                subtitles=subtitles or [])


def build_tv_single(video: Path, review: List[str]) -> Item:
    parsed = parse_tv_episode(video.stem)
    show, year, season, episode, ep_title = parsed
    subs = [s for s in collect_subtitles(video, recursive=False)
            if sub_matches_video(s, video, season, episode)]
    return Item("tv", show, year, video, video, nfo=find_nfo(video),
                season=season, episode=episode, ep_title=ep_title,
                size=file_size(video), subtitles=subs)


def build_movie_folder(folder: Path, videos: List[Path],
                       review: List[str]) -> Item:
    if len(videos) > 1:
        main = max(videos, key=file_size)
        extras = [v.name for v in videos if v != main]
        review.append("Extra videos left in %s: %s" % (folder.name, extras))
    else:
        main = videos[0]
    all_subs = collect_subtitles(folder)
    if len(videos) > 1:
        matched = [s for s in all_subs if sub_matches_video(s, main, None, None)]
        subs = matched or all_subs
    else:
        # a single-movie folder owns every subtitle inside it (incl. Subs/)
        subs = all_subs
    return build_movie_item(main, folder.name, folder, review, subtitles=subs)


def build_tv_pack(folder: Path, videos: List[Path],
                  review: List[str]) -> List[Item]:
    parsed = [(v, parse_tv_episode(v.stem)) for v in videos]
    sf = parse_season_folder(folder.name)
    all_subs = collect_subtitles(folder)

    if sf:
        show, year, folder_season = sf
    else:
        show, year, folder_season = None, None, None

    for _, pe in parsed:
        if pe:
            if not show:
                show = pe[0]
            if year is None:
                year = pe[1]
            if folder_season is None:
                folder_season = pe[2]

    show = show or "Unknown Show"
    items: List[Item] = []
    for idx, (video, pe) in enumerate(parsed, start=1):
        if pe:
            _, ep_year, season, episode, ep_title = pe
            ep_year = year if year is not None else ep_year
        else:
            season = folder_season or 1
            episode = anime_episode(video.stem) or idx
            ep_title = ""
            review.append("Guessed episode S%02dE%02d for %s"
                          % (season, episode, video.name))
            ep_year = year
        if len(videos) == 1:
            subs = all_subs
        else:
            subs = [s for s in all_subs
                    if sub_matches_video(s, video, season, episode)]
        items.append(Item("tv", show, ep_year, video, folder,
                          nfo=find_nfo(video, prefer_dir=folder),
                          season=season, episode=episode, ep_title=ep_title,
                          size=file_size(video), subtitles=subs))
    return items


def build_items(source: Path, include_tv: bool, review: List[str],
                skip_names: Optional[set] = None) -> List[Item]:
    items: List[Item] = []
    skip_names = skip_names or set()
    entries = sorted(source.iterdir(), key=lambda p: p.name.lower())
    for entry in entries:
        try:
            is_dir = entry.is_dir()
            is_file = entry.is_file()
        except OSError:
            continue
        if is_dir:
            if entry.name.lower() in SKIP_DIR_NAMES or entry.name.lower() in skip_names:
                continue
            videos = collect_videos(entry)
            if not videos:
                continue
            tv = is_tv_name(entry.name) or any(
                TV_EP_RE.search(normalize_name(v.stem)) for v in videos)
            if tv:
                if not include_tv:
                    review.append("TV left untouched (--no-tv): %s" % entry.name)
                    continue
                items.extend(build_tv_pack(entry, videos, review))
            else:
                items.append(build_movie_folder(entry, videos, review))
        elif is_file:
            if entry.suffix.lower() not in VIDEO_EXTS:
                continue
            if TV_EP_RE.search(normalize_name(entry.stem)):
                if not include_tv:
                    review.append("TV left untouched (--no-tv): %s" % entry.name)
                    continue
                items.append(build_tv_single(entry, review))
            else:
                subs = [s for s in collect_subtitles(entry, recursive=False)
                        if sub_matches_video(s, entry, None, None)]
                items.append(build_movie_item(entry, entry.stem, entry, review,
                                              subtitles=subs))
    return items


# --------------------------------------------------------------------------- #
# Canonical names, destinations, planning
# --------------------------------------------------------------------------- #

def canonicalize(items: List[Item]) -> None:
    """Share the best-known spelling and year across episodes of the same show."""
    year_reg: Dict[str, int] = {}
    name_votes: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for it in items:
        if it.kind != "tv":
            continue
        k = group_key_text(it.title)
        name_votes[k][it.title] += 1
        if it.year is not None:
            year_reg.setdefault(k, it.year)

    canon: Dict[str, str] = {}
    for k, votes in name_votes.items():
        canon[k] = sorted(votes.items(), key=lambda kv: (-kv[1], -len(kv[0])))[0][0]

    for it in items:
        if it.kind != "tv":
            continue
        k = group_key_text(it.title)
        it.title = canon.get(k, it.title)
        if it.year is None:
            it.year = year_reg.get(k)


def compute_dest(item: Item, dest_root: Path, movies_dir: str,
                 tv_dir: str) -> Path:
    if item.kind == "movie":
        folder = "%s (%d)" % (item.title, item.year) if item.year \
            else item.title
        folder = sanitize_component(folder)
        base = "%s (%d)" % (item.title, item.year) if item.year else item.title
        base = sanitize_component(base)
        return dest_root / movies_dir / folder / (base + item.video.suffix.lower())

    show = sanitize_component(item.title)
    show_folder = "%s (%d)" % (show, item.year) if item.year else show
    show_folder = sanitize_component(show_folder)
    season_dir = dest_root / tv_dir / show_folder / ("Season %02d" % item.season)
    name = "%s - S%02dE%02d" % (show, item.season, item.episode)
    if item.ep_title:
        name += " - " + sanitize_component(item.ep_title)
    return season_dir / (name + item.video.suffix.lower())


@dataclass
class Action:
    kind: str                 # MOVE | QUARANTINE | SKIP
    item: Item
    dest: Optional[Path]
    note: str = ""


def unique_quarantine_path(dest_root: Path, video: Path,
                           used: set) -> Path:
    dup_dir = dest_root / "_Duplicates"
    candidate = dup_dir / video.name
    i = 1
    while candidate in used or candidate.exists():
        candidate = dup_dir / ("%s (%d)%s" % (video.stem, i, video.suffix))
        i += 1
    used.add(candidate)
    return candidate


def make_plan(items: List[Item], dest_root: Path, movies_dir: str,
              tv_dir: str, dup_policy: str,
              hardlink: bool = False) -> List[Action]:
    for it in items:
        it.dest = compute_dest(it, dest_root, movies_dir, tv_dir)  # type: ignore

    groups: Dict[tuple, List[Item]] = defaultdict(list)
    for it in items:
        groups[it.key()].append(it)

    used_dest = set()
    used_dup = set()
    actions: List[Action] = []

    for key, group in groups.items():
        if dup_policy == "keep-largest":
            ordered = sorted(group, key=lambda x: (-x.size, str(x.video)))
        elif dup_policy == "keep-newest":
            ordered = sorted(group, key=lambda x: (-file_mtime(x.video), str(x.video)))
        else:
            ordered = sorted(group, key=lambda x: str(x.video))

        for i, it in enumerate(ordered):
            dest = getattr(it, "dest")
            if i > 0:
                note = "duplicate of %s" % ordered[0].video.name
                if dup_policy == "skip":
                    actions.append(Action("SKIP", it, None, note))
                elif hardlink:
                    actions.append(Action(
                        "SKIP", it, None,
                        note + " (left in source; hardlink mode)"))
                else:
                    qpath = unique_quarantine_path(dest_root, it.video, used_dup)
                    actions.append(Action("QUARANTINE", it, qpath, note))
                continue

            if dest in used_dest:
                if hardlink:
                    actions.append(Action(
                        "SKIP", it, None,
                        "destination collision (left in source; hardlink mode)"))
                else:
                    qpath = unique_quarantine_path(dest_root, it.video, used_dup)
                    actions.append(Action("QUARANTINE", it, qpath,
                                          "destination collision"))
                continue

            if dest.exists():
                if dest.is_file() and file_size(dest) == it.size:
                    actions.append(Action("SKIP", it, dest,
                                          "identical file already exists"))
                elif hardlink:
                    actions.append(Action(
                        "SKIP", it, None,
                        "destination already exists (left in source; hardlink mode)"))
                else:
                    qpath = unique_quarantine_path(dest_root, it.video, used_dup)
                    actions.append(Action("QUARANTINE", it, qpath,
                                          "destination already exists"))
                continue

            used_dest.add(dest)
            actions.append(Action("MOVE", it, dest))

    actions.sort(key=lambda a: str(a.item.video).lower())
    return actions


# --------------------------------------------------------------------------- #
# Execution / cleanup
# --------------------------------------------------------------------------- #

def processed_entries(actions: List[Action]) -> List[Path]:
    seen = []
    for a in actions:
        if a.kind in ("MOVE", "QUARANTINE") and a.item.entry not in seen:
            seen.append(a.item.entry)
    return seen


def junk_plan(source: Path, entries: List[Path], moved_videos: set,
              apply: bool = False):
    """Plan junk deletion.

    ``apply=False`` is a dry run: a video counts as gone when it is scheduled to
    move (``moved_videos``).  ``apply=True`` is run *after* the moves, so the
    filesystem state decides.
    """
    deletions: List[Path] = []
    orphans: List[Path] = []
    entries_by_name = {e.name.lower(): e for e in entries}

    def gone(v: Path) -> bool:
        return (not v.exists()) if apply else (v in moved_videos)

    def entry_clear(e: Path) -> bool:
        if e.is_file():
            return gone(e)
        return all(gone(v) for v in collect_videos(e))

    try:
        top = sorted(source.iterdir())
    except OSError:
        top = []
    for p in top:
        if p.is_file() and p.suffix.lower() in JUNK_EXTS:
            base = p.name[: -len(p.suffix)]
            entry = entries_by_name.get(base.lower())
            if entry is None:
                orphans.append(p)
            elif entry_clear(entry):
                deletions.append(p)

    for e in entries:
        if not e.is_dir() or not e.exists():
            continue
        if not entry_clear(e):
            continue
        for j in e.rglob("*"):
            if j.is_file() and is_junk(j):
                deletions.append(j)
    return deletions, orphans


def leftover_notes(entries: List[Path], moved_videos: set,
                   simulate: bool) -> List[str]:
    notes: List[str] = []
    for e in entries:
        if not e.is_dir() or not e.exists():
            continue
        leftovers: List[str] = []
        for p in e.rglob("*"):
            if not p.is_file() or is_junk(p):
                continue
            if p.suffix.lower() == ".nfo":
                continue
            if simulate and p in moved_videos:
                continue
            leftovers.append(str(p.relative_to(e)))
        if leftovers:
            notes.append("Leftover files kept in %s: %s" % (e.name, leftovers))
    return notes


def prune_empty(root: Path, keep: set) -> int:
    removed = 0
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        p = Path(dirpath)
        if p == root:
            continue
        try:
            if str(p.resolve()) in keep:
                continue
            if not any(p.iterdir()):
                p.rmdir()
                removed += 1
        except OSError:
            pass
    return removed


def place(src: Path, dest: Path, hardlink: bool) -> None:
    if hardlink:
        os.link(str(src), str(dest))
    else:
        shutil.move(str(src), str(dest))


def _place_error(exc: OSError, hardlink: bool) -> str:
    if hardlink and getattr(exc, "errno", None) == errno.EXDEV:
        return ("hard link requires source and destination on the same "
                "filesystem (no copy fallback)")
    return str(exc)


def execute(actions: List[Action], apply: bool, review: List[str],
            hardlink: bool = False) -> None:
    used_subs: set = set()
    verb = "link" if hardlink else "move"
    for a in actions:
        src = a.item.video
        if a.kind == "SKIP":
            if apply:
                print("[SKIP] %s  (%s)" % (src, a.note), flush=True)
            continue

        dest = a.dest
        moved = False
        if apply:
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)  # type: ignore
                label = "LINK" if hardlink and a.kind == "MOVE" else a.kind
                print("[%s] %s -> %s" % (label, src, dest), flush=True)
                place(src, dest, hardlink)
                moved = True
            except OSError as exc:
                msg = _place_error(exc, hardlink)
                print("[FAILED] %s: %s" % (src, msg), flush=True)
                review.append("FAILED to %s %s: %s" % (verb, src, msg))
                continue
        else:
            moved = True  # simulated

        if dest is not None and a.item.subtitles:
            for sub in a.item.subtitles:
                if not sub.exists():
                    continue
                lang = detect_language(sub, src)
                target = subtitle_target(dest, sub, lang, used_subs)
                if apply and moved:
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        print("[SUBTITLE] %s -> %s" % (sub, target), flush=True)
                        place(sub, target, hardlink)
                    except OSError as exc:
                        msg = _place_error(exc, hardlink)
                        print("[FAILED] subtitle %s: %s" % (sub, msg), flush=True)
                        review.append("Could not %s subtitle %s: %s"
                                      % (verb, sub, msg))

        if moved and apply and a.item.nfo and a.item.nfo.exists():
            nfo_dest = dest.with_suffix(".nfo")  # type: ignore
            try:
                if not nfo_dest.exists():
                    nfo_dest.parent.mkdir(parents=True, exist_ok=True)
                    print("[NFO] %s -> %s" % (a.item.nfo, nfo_dest), flush=True)
                    place(a.item.nfo, nfo_dest, hardlink)
            except OSError as exc:
                msg = _place_error(exc, hardlink)
                print("[FAILED] nfo %s: %s" % (a.item.nfo, msg), flush=True)
                review.append("Could not %s NFO %s: %s"
                              % (verb, a.item.nfo, msg))


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Organize a flat media dump into Movies/ and TV Shows/.")
    ap.add_argument("--source", default="/mnt/media",
                    help="directory to scan (default: /mnt/media)")
    ap.add_argument("--dest", default=None,
                    help="library root (default: same as --source)")
    ap.add_argument("--movies-dir", default="Movies")
    ap.add_argument("--tv-dir", default="TV Shows")
    ap.add_argument("--duplicates",
                    choices=["keep-newest", "keep-largest", "quarantine", "skip"],
                    default="keep-newest",
                    help="how to resolve duplicates (default: keep-newest)")
    ap.add_argument("--apply", action="store_true",
                    help="actually move files (default is a dry run)")
    ap.add_argument("--hardlink", action="store_true",
                    help="hard-link files into the library instead of moving "
                         "them; source files stay in place for active torrents "
                         "(same filesystem only, no copy fallback)")
    ap.add_argument("--no-prune-empty", dest="prune_empty", action="store_false",
                    default=True,
                    help="keep directories even if they become empty "
                         "(default: prune empty directories)")
    ap.add_argument("--no-tv", action="store_true",
                    help="leave all TV/anime episodes untouched")
    args = ap.parse_args(argv)

    source = Path(args.source).expanduser().resolve()
    if not source.is_dir():
        print("error: source is not a directory: %s" % source, file=sys.stderr)
        return 2
    dest_root = Path(args.dest).expanduser().resolve() if args.dest else source

    review: List[str] = []
    print("Scanning %s ..." % source)
    skip_names = {args.movies_dir.lower(), args.tv_dir.lower(), "_duplicates"}
    items = build_items(source, include_tv=not args.no_tv, review=review,
                        skip_names=skip_names)
    canonicalize(items)
    actions = make_plan(items, dest_root, args.movies_dir, args.tv_dir,
                        args.duplicates, hardlink=args.hardlink)

    moved_paths = set()
    for a in actions:
        if a.kind in ("MOVE", "QUARANTINE"):
            moved_paths.add(a.item.video)
            moved_paths.update(a.item.subtitles)
    entries = processed_entries(actions)
    # Preview what will be cleaned (used for display in both modes; the actual
    # deletion set is recomputed after the moves when applying).  In hardlink
    # mode the source (and its download markers) must stay intact.
    if args.hardlink:
        junk_del, orphans = [], []
    else:
        junk_del, orphans = junk_plan(source, entries, moved_paths, apply=False)

    mode = "APPLY" if args.apply else "DRY RUN"
    if args.hardlink:
        mode += " (hardlink)"
    print("Mode: %s   |   duplicates: %s   |   %d item(s) planned"
          % (mode, args.duplicates, len(items)))
    if not args.apply:
        print("-" * 78)
        used_preview: set = set()
        for a in actions:
            if a.kind == "SKIP":
                print("[SKIP]       %s  (%s)" % (a.item.video, a.note))
                continue
            print("[%-10s] %s"
                  % ("LINK" if args.hardlink and a.kind == "MOVE" else a.kind,
                     a.item.video))
            print("             -> %s%s" % (a.dest, "  (%s)" % a.note if a.note else ""))
            if a.dest is not None and a.item.subtitles:
                for sub in a.item.subtitles:
                    if not sub.exists():
                        continue
                    lang = detect_language(sub, a.item.video)
                    target = subtitle_target(a.dest, sub, lang, used_preview)
                    print("             + subtitle: %s -> %s (lang=%s)"
                          % (sub, target, lang or "?"))
        for j in junk_del:
            print("[DELETE JUNK] %s" % j)

    execute(actions, apply=args.apply, review=review, hardlink=args.hardlink)
    if args.hardlink:
        print("Hard-link mode: source folders left intact.")

    if args.apply and not args.hardlink:
        # Moves are done now; plan junk against the real filesystem so a failed
        # move never causes its download marker to be deleted.
        junk_del, _ = junk_plan(source, entries, moved_paths, apply=True)
        for j in junk_del:
            try:
                print("[DELETE] %s" % j, flush=True)
                j.unlink()
            except OSError as exc:
                print("[FAILED] delete %s: %s" % (j, exc), flush=True)
                review.append("Could not delete junk %s: %s" % (j, exc))
        if args.prune_empty:
            keep = {str((dest_root / args.movies_dir).resolve()),
                    str((dest_root / args.tv_dir).resolve()),
                    str((dest_root / "_Duplicates").resolve())}
            removed = prune_empty(source, keep)
            print("Pruned %d empty director(ies)." % removed)

    for o in orphans:
        review.append("Orphan download file left untouched: %s" % o)

    for note in leftover_notes(entries, moved_paths,
                               simulate=not args.apply or args.hardlink):
        review.append(note)

    counts = defaultdict(int)
    for a in actions:
        counts[a.kind] += 1

    print("-" * 78)
    if args.hardlink:
        print("LINK: %d  SKIP: %d  JUNK: %d  NOTES: %d"
              % (counts["MOVE"], counts["SKIP"],
                 len(junk_del), len(review)))
    else:
        print("MOVE: %d  QUARANTINE: %d  SKIP: %d  JUNK: %d  NOTES: %d"
              % (counts["MOVE"], counts["QUARANTINE"], counts["SKIP"],
                 len(junk_del), len(review)))
    if review:
        print("Notes:")
        for note in review:
            print("  " + note)
    if not args.apply:
        print("\nThis was a DRY RUN. Re-run with --apply to move files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())



