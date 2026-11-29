import os
import re
import json
import time
import uuid
import shutil
import logging
import threading
import subprocess
from datetime import datetime
from pathlib import Path


from concurrent.futures import ThreadPoolExecutor

def natural_sort_key(s):
    if not isinstance(s, str):
        return [0]
    cleaned = re.sub(r"[\(\)\[\]_\.\-]+", " ", s)
    cleaned = " ".join(cleaned.split()).lower()
    return [int(text) if text.isdigit() else text for text in re.split(r"(\d+)", cleaned)]

def probe_batch(paths: list[str]) -> list[dict]:
    with ThreadPoolExecutor(max_workers=8) as executor:
        return list(executor.map(probe_file, paths))

logger = logging.getLogger("burner")
logging.basicConfig(level=logging.INFO)

MEDIA_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".mpg", ".mpeg", ".wmv", ".webm", ".flv"}
DVD_SAFE_CAPACITY_MB = 4400.0  # Safe DVD-5 target (4.38 GiB)
DEFAULT_SCRATCH_DIR = Path(os.getenv("SCRATCH_DIR", "/tmp/odyssey_burner"))
INDEX_CACHE_FILE = Path(__file__).resolve().parent / ".library_cache.json"
HISTORY_FILE = Path(__file__).resolve().parent / "burn_history.json"
_history_lock = threading.Lock()


def init_history_from_logs_if_empty() -> list[dict]:
    """Parse server.log to populate initial burn history if burn_history.json does not exist."""
    log_path = Path(__file__).resolve().parent / "server.log"
    if not log_path.exists():
        return []

    # Map filename -> path from library cache if available
    name_to_path = {}
    if INDEX_CACHE_FILE.exists():
        try:
            with open(INDEX_CACHE_FILE, "r", encoding="utf-8") as f:
                for item in json.load(f):
                    name_to_path[Path(item["path"]).name] = item["path"]
        except Exception:
            pass

    try:
        lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception as e:
        logger.error(f"Could not read server.log: {e}")
        return []

    date_pat = re.compile(r"\[(\d{1,2}/\w{3}/\d{4})")
    current_date_str = None
    burns = []
    curr = None

    for line in lines:
        dm = date_pat.search(line)
        if dm:
            current_date_str = dm.group(1)

        if "Starting DVD creation" in line:
            tm = re.search(r"\[(\d{2}:\d{2}:\d{2})\]", line)
            time_str = tm.group(1) if tm else "00:00:00"
            dt = None
            if current_date_str:
                try:
                    dt = datetime.strptime(f"{current_date_str} {time_str}", "%d/%b/%Y %H:%M:%S")
                except Exception:
                    pass
            if not dt:
                dt = datetime.now()

            curr = {
                "id": f"burn_{dt.strftime('%Y%m%d_%H%M%S')}_{len(burns)+1:02d}",
                "timestamp": dt.isoformat(),
                "formatted_date": dt.strftime("%b %d, %Y, %I:%M %p"),
                "disc_label": "ODYSSEY_DVD",
                "speed": 4,
                "status": "interrupted",
                "iso_size_mb": 0,
                "duration_seconds": 0,
                "titles": [],
                "error": None,
            }
            burns.append(curr)

        elif curr:
            if "Processing Title" in line:
                m = re.search(r"Processing Title \d+/\d+: (.+)", line)
                if m:
                    fname = m.group(1).strip()
                    curr["titles"].append({
                        "name": fname,
                        "path": name_to_path.get(fname, "")
                    })
            elif "Title " in line and "audio: mapping Stream" in line:
                m = re.search(r"Title (\d+) audio: mapping (Stream #[^\]]+\])", line)
                if m:
                    t_idx = int(m.group(1)) - 1
                    if 0 <= t_idx < len(curr["titles"]):
                        curr["titles"][t_idx]["audio_track"] = m.group(2)
            elif "Compliant ISO mastered successfully:" in line:
                m = re.search(r"Compliant ISO mastered successfully: (\d+) MB", line)
                if m:
                    curr["iso_size_mb"] = int(m.group(1))
            elif "Burn completed successfully" in line or "DVD is ready" in line:
                curr["status"] = "completed"
            elif "ERROR:" in line or "failed" in line:
                if curr["status"] != "completed":
                    curr["status"] = "failed"
                    m = re.search(r"(?:ERROR:|failed:?)\s*(.+)", line)
                    if m:
                        curr["error"] = m.group(1).strip()

    # Determine better labels from titles if available
    for b in burns:
        if b["titles"]:
            first_title = b["titles"][0]["name"]
            stem = Path(first_title).stem
            clean = re.sub(r"(\.1080p|\.720p|\.BluRay|\.WEB|\.x264|\.DD5|\.AAC).*$", "", stem, flags=re.IGNORECASE)
            clean = clean.replace(".", " ").strip()[:24]
            b["disc_label"] = clean or stem[:24]

    # Newest burns first
    burns.reverse()

    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(burns, f, indent=2, ensure_ascii=False)
        logger.info(f"Initialized {len(burns)} past burns from server.log into {HISTORY_FILE.name}")
    except Exception as e:
        logger.error(f"Could not write initial history file: {e}")

    return burns


def load_history() -> list[dict]:
    """Load burn history from burn_history.json, initializing from server.log if empty."""
    with _history_lock:
        if not HISTORY_FILE.exists():
            return init_history_from_logs_if_empty()
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                history = json.load(f)
                if not isinstance(history, list):
                    return []
                return history
        except Exception as e:
            logger.error(f"Failed to load burn history: {e}")
            return []


def save_history(history: list[dict]):
    """Save burn history to burn_history.json."""
    with _history_lock:
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(history, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to save burn history: {e}")


def delete_history_item(burn_id: str) -> bool:
    """Delete a single history entry by burn_id."""
    with _history_lock:
        try:
            if not HISTORY_FILE.exists():
                return False
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                history = json.load(f)
            new_history = [b for b in history if b.get("id") != burn_id]
            if len(new_history) != len(history):
                with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                    json.dump(new_history, f, indent=2, ensure_ascii=False)
                return True
            return False
        except Exception as e:
            logger.error(f"Failed to delete history item: {e}")
            return False


def clear_history() -> bool:
    """Clear all burn history."""
    with _history_lock:
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump([], f, indent=2)
            return True
        except Exception as e:
            logger.error(f"Failed to clear history: {e}")
            return False


def record_burn_history(
    items: list[dict],
    disc_label: str,
    speed: int,
    status: str,
    iso_size_mb: int = 0,
    error: str = None,
    duration_seconds: int = 0,
    titles_info: list[dict] = None
) -> dict:
    """Record a completed or failed burn to history."""
    now = datetime.now()
    burn_id = f"burn_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    if not titles_info:
        titles_info = []
        for it in items:
            p = it.get("path", "")
            titles_info.append({
                "name": Path(p).name if p else it.get("name", "Unknown Title"),
                "path": p,
                "audio_track": it.get("selected_audio_label") or it.get("audio_label")
            })

    entry = {
        "id": burn_id,
        "timestamp": now.isoformat(),
        "formatted_date": now.strftime("%b %d, %Y, %I:%M %p"),
        "disc_label": disc_label or "ODYSSEY_DVD",
        "speed": speed,
        "status": status,
        "iso_size_mb": iso_size_mb,
        "duration_seconds": duration_seconds,
        "titles": titles_info,
        "error": error,
    }

    with _history_lock:
        try:
            history = []
            if HISTORY_FILE.exists():
                try:
                    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                        history = json.load(f)
                except Exception:
                    history = []
            history.insert(0, entry)
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(history, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to record burn history: {e}")

    return entry

_probe_cache = {}
_dir_cache = {}
_dir_cache_ttl = 600  # 10 minutes

_search_index = []
_indexing_active = False


LANGUAGE_MAP = {
    "eng": "English", "en": "English", "en-us": "English (US)", "en-gb": "English (UK)",
    "fra": "French", "fre": "French", "fr": "French",
    "spa": "Spanish", "es": "Spanish",
    "deu": "German", "ger": "German", "de": "German",
    "ita": "Italian", "it": "Italian",
    "jpn": "Japanese", "ja": "Japanese",
    "kor": "Korean", "ko": "Korean",
    "zho": "Chinese", "chi": "Chinese", "zh": "Chinese",
    "por": "Portuguese", "pt": "Portuguese",
    "rus": "Russian", "ru": "Russian",
    "und": "Unknown"
}


def format_audio_label(s: dict) -> str:
    """Formats a human-readable audio stream label with language, title, and channels."""
    lang_code = s.get("language", "und").lower()
    lang_name = LANGUAGE_MAP.get(lang_code, lang_code.upper() if lang_code else "Unknown")
    channels = s.get("channels", 2) or 2
    ch_label = "5.1" if channels == 6 else ("7.1" if channels == 8 else ("Stereo" if channels == 2 else f"{channels}ch"))
    title = s.get("title", "").strip()

    parts = [lang_name]
    if title and title.lower() != lang_name.lower():
        parts.append(f"({title})")
    parts.append(ch_label)
    if s.get("is_commentary"):
        parts.append("[Commentary]")
    elif s.get("is_default"):
        parts.append("[Default]")
    return " ".join(parts)


def select_best_audio_stream(audio_streams: list[dict]) -> dict | None:
    """Selects the best audio stream defaulting strictly to English, prioritizing main tracks over commentary."""
    if not audio_streams:
        return None

    def score_stream(s, audio_idx):
        score = 0
        lang = s.get("language", "und").lower().strip()
        title = s.get("title", "").lower().strip()

        is_comm = s.get("is_commentary", False) or any(
            w in title for w in ["commentary", "director", "descriptive", "dvs", "description"]
        )
        if is_comm:
            score -= 50000

        is_eng = (
            lang in ("eng", "en", "en-us", "en-gb", "english")
            or any(w in title for w in ["english", "eng", "original"])
        )

        if is_eng:
            score += 10000
        elif lang in ("und", ""):
            score += 2000
        else:
            # Foreign language (French, Spanish, etc.)
            score += 1000

        if s.get("is_default"):
            score += 200

        channels = s.get("channels", 2) or 2
        if channels >= 6:
            score += 100
        elif channels >= 2:
            score += 50

        # Tie-breaker: earlier track preferred
        score -= audio_idx
        return score

    scored = []
    for idx, s in enumerate(audio_streams):
        scored.append((score_stream(s, idx), idx, s))

    scored.sort(key=lambda x: -x[0])
    return scored[0][2]


def probe_file(file_path: str) -> dict:
    """Probes a video file with ffprobe and returns metadata including audio streams."""
    if file_path in _probe_cache and "audio_streams" in _probe_cache[file_path]:
        return _probe_cache[file_path]

    p = Path(file_path)
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")

    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,r_frame_rate,channels:stream_tags=language,title:stream_disposition=default,comment,forced,dub,visual_impaired",
        "-of", "json",
        file_path
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
    except Exception as e:
        logger.error(f"Failed to probe {file_path}: {e}")
        return {
            "path": file_path,
            "filename": p.name,
            "duration": 0.0,
            "size": p.stat().st_size if p.exists() else 0,
            "width": 0,
            "height": 0,
            "display_name": p.stem,
            "audio_streams": [],
            "selected_audio_stream_index": None,
            "selected_audio_label": "",
        }

    duration = float(data.get("format", {}).get("duration", 0.0))
    size = int(data.get("format", {}).get("size", p.stat().st_size))

    width = 0
    height = 0
    audio_streams = []
    audio_idx = 0
    for s in data.get("streams", []):
        c_type = s.get("codec_type")
        if c_type == "video" and width == 0:
            width = s.get("width", 0)
            height = s.get("height", 0)
        elif c_type == "audio":
            tags = s.get("tags") or {}
            disp = s.get("disposition") or {}
            lang = str(tags.get("language", "und")).lower().strip()
            title = str(tags.get("title", "")).strip()
            is_comm = (
                disp.get("comment", 0) == 1
                or disp.get("visual_impaired", 0) == 1
                or any(w in title.lower() for w in ["commentary", "director", "descriptive", "dvs", "description"])
            )
            st_info = {
                "stream_index": s.get("index"),
                "audio_index": audio_idx,
                "codec": s.get("codec_name"),
                "channels": s.get("channels", 2) or 2,
                "language": lang,
                "title": title,
                "is_default": disp.get("default", 0) == 1,
                "is_commentary": is_comm,
            }
            st_info["label"] = format_audio_label(st_info)
            audio_streams.append(st_info)
            audio_idx += 1

    best_audio = select_best_audio_stream(audio_streams)
    selected_stream_idx = best_audio["stream_index"] if best_audio else None
    selected_label = best_audio["label"] if best_audio else "No audio"

    result = {
        "path": file_path,
        "filename": p.name,
        "duration": duration,
        "size": size,
        "width": width,
        "height": height,
        "display_name": p.stem,
        "audio_streams": audio_streams,
        "selected_audio_stream_index": selected_stream_idx,
        "selected_audio_label": selected_label,
    }
    _probe_cache[file_path] = result
    return result


def browse_directory(root_dir: str, sub_path: str = "") -> dict:
    """Ultra-fast directory browser using os.scandir with in-memory caching."""
    cache_key = f"{root_dir}::{sub_path}"
    now = time.time()

    if cache_key in _dir_cache:
        cached_time, cached_data = _dir_cache[cache_key]
        if now - cached_time < _dir_cache_ttl:
            return cached_data

    base = Path(root_dir) / sub_path
    base = base.resolve()

    if not base.exists() or not base.is_dir():
        return {"current_path": str(base), "directories": [], "files": []}

    directories = []
    files = []

    try:
        with os.scandir(str(base)) as it:
            for entry in it:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        directories.append({
                            "name": entry.name,
                            "path": entry.path,
                            "rel_path": str(Path(entry.path).relative_to(root_dir))
                        })
                    elif entry.is_file(follow_symlinks=False):
                        ext = os.path.splitext(entry.name)[1].lower()
                        if ext in MEDIA_EXTENSIONS:
                            try:
                                size = entry.stat().st_size
                            except Exception:
                                size = 0
                            files.append({
                                "name": entry.name,
                                "path": entry.path,
                                "size": size,
                                "rel_path": str(Path(entry.path).relative_to(root_dir))
                            })
                except Exception:
                    continue
    except PermissionError:
        pass

    directories.sort(key=lambda d: natural_sort_key(d["name"]))
    files.sort(key=lambda f: natural_sort_key(f["name"]))

    result = {
        "current_path": str(base),
        "root_dir": root_dir,
        "directories": directories,
        "files": files,
    }

    _dir_cache[cache_key] = (now, result)
    return result


ROMAN_TO_ARABIC = {
    "i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5",
    "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"
}
ARABIC_TO_ROMAN = {v: k for k, v in ROMAN_TO_ARABIC.items()}

SCENE_TAGS = {
    "1080p", "720p", "2160p", "4k", "x264", "x265", "h264", "h265", "hevc",
    "bluray", "web-dl", "webrip", "dvdrip", "remux", "ddp5", "ddp2", "dts",
    "aac", "aac2", "repack", "proper", "amzn", "dsnp", "nf", "btn", "hone",
    "mkv", "mp4", "avi"
}


def clean_text(s: str) -> str:
    """Normalizes text: lowercase, strip apostrophes, replace non-alphanumeric with spaces."""
    if not s:
        return ""
    s = s.lower()
    s = re.sub(r"['\’]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def normalize_numerals(text: str) -> str:
    """Replaces Roman numerals with Arabic numerals in a text string."""
    if not text:
        return ""
    words = text.split()
    return " ".join(ROMAN_TO_ARABIC.get(w, w) for w in words)


def enrich_index_item(item: dict) -> dict:
    """Enriches an index item with parsed media metadata, series, season, episode, and search words."""
    path = item.get("path", "")
    rel_p = item.get("rel_path", "")
    rel_parts = Path(rel_p).parts if rel_p else ()
    name = item.get("name", "")
    folder = item.get("folder", "")

    path_lower = path.lower()
    is_tv = (
        "/tv shows/" in path_lower
        or "/tv/" in path_lower
        or "/shows/" in path_lower
        or "season" in folder.lower()
        or bool(re.search(r"[sS]\d+[eE]\d+", name))
    )
    is_movie = not is_tv and (
        "/movies/" in path_lower
        or "/movie/" in path_lower
        or not folder.lower().startswith("season")
    )
    media_type = "TV" if is_tv else "Movie"

    if is_tv:
        series = rel_parts[0] if len(rel_parts) >= 1 else folder
        season = rel_parts[1] if len(rel_parts) >= 3 else (folder if "season" in folder.lower() else "")
    elif is_movie:
        series = rel_parts[0] if len(rel_parts) >= 2 else folder
        season = ""
    else:
        series = folder
        season = ""

    year = None
    year_match = re.search(r"\b(19\d\d|20\d\d)\b", series if is_movie else folder)
    if not year_match and is_movie:
        year_match = re.search(r"\b(19\d\d|20\d\d)\b", name)
    if year_match:
        year = int(year_match.group(1))

    if is_movie and year:
        series_title = re.sub(r"\s*\(\s*(?:19|20)\d\d\s*\)\s*", "", series).strip()
    else:
        series_title = series

    s_num, e_num = None, None
    se = re.search(r"[sS](\d+)[eE](\d+)", name)
    if se:
        s_num, e_num = int(se.group(1)), int(se.group(2))
    else:
        x_match = re.search(r"\b(\d+)x(\d+)\b", name)
        if x_match:
            s_num, e_num = int(x_match.group(1)), int(x_match.group(2))
        else:
            ep_match = re.search(r"\b(?:episode|ep|\be)(\d+)\b", name, re.IGNORECASE)
            if ep_match:
                e_num = int(ep_match.group(1))

    if s_num is None and season:
        sm = re.search(r"(\d+)", season)
        if sm:
            s_num = int(sm.group(1))

    words = set()
    for text_part in [series_title, name, folder]:
        words.update(clean_text(text_part).split())
        for piece in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|\W|$)|\d+", text_part):
            clean_piece = clean_text(piece)
            if clean_piece:
                words.add(clean_piece)

    words.difference_update(SCENE_TAGS)

    for w in list(words):
        if w in ROMAN_TO_ARABIC:
            words.add(ROMAN_TO_ARABIC[w])
        elif w in ARABIC_TO_ROMAN:
            words.add(ARABIC_TO_ROMAN[w])

    clean_words_list = clean_text(series_title).split()
    if len(clean_words_list) >= 2:
        for i in range(len(clean_words_list) - 1):
            words.add(clean_words_list[i] + clean_words_list[i + 1])

    item["media_type"] = media_type
    item["series"] = series_title
    item["season"] = season
    item["year"] = year
    item["s_num"] = s_num
    item["e_num"] = e_num
    item["clean_title"] = clean_text(series_title)
    item["clean_title_num"] = normalize_numerals(clean_text(series_title))
    item["clean_name"] = clean_text(name)
    item["words"] = words
    return item


def load_index_from_disk():
    """Loads search index from disk cache if available and enriches items."""
    global _search_index
    if INDEX_CACHE_FILE.exists():
        try:
            with open(INDEX_CACHE_FILE, "r") as f:
                _search_index = json.load(f)
            for it in _search_index:
                enrich_index_item(it)
            logger.info(f"Loaded {len(_search_index)} media items from disk cache.")
        except Exception as e:
            logger.error(f"Failed loading index cache: {e}")


def save_index_to_disk():
    """Saves current search index to disk cache (omitting non-serializable set fields)."""
    try:
        clean_save = []
        for it in _search_index:
            c = dict(it)
            c.pop("words", None)
            clean_save.append(c)
        with open(INDEX_CACHE_FILE, "w") as f:
            json.dump(clean_save, f)
        logger.info(f"Saved {len(_search_index)} media items to disk cache.")
    except Exception as e:
        logger.error(f"Failed saving index cache: {e}")


def start_background_indexer(root_dirs: list[str], force: bool = False):
    """Background thread to index media files without blocking the server."""
    global _indexing_active
    if _indexing_active and not force:
        return

    def index_worker():
        global _indexing_active, _search_index
        _indexing_active = True
        logger.info("Starting background library indexing...")
        new_index = []

        for root in root_dirs:
            root_path = Path(root)
            if not root_path.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(str(root_path)):
                # Ignore hidden folders
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                folder_name = os.path.basename(dirpath)
                for f in filenames:
                    if f.startswith("."):
                        continue
                    ext = os.path.splitext(f)[1].lower()
                    if ext in MEDIA_EXTENSIONS:
                        full_p = os.path.join(dirpath, f)
                        try:
                            rel_p = str(Path(full_p).relative_to(root))
                            size = os.path.getsize(full_p)
                        except Exception:
                            rel_p = f
                            size = 0

                        item = {
                            "name": f,
                            "path": full_p,
                            "rel_path": rel_p,
                            "folder": folder_name,
                            "size": size
                        }
                        enrich_index_item(item)
                        new_index.append(item)

        _search_index = new_index
        _indexing_active = False
        save_index_to_disk()
        logger.info(f"Background indexing complete! {len(_search_index)} items indexed.")

    t = threading.Thread(target=index_worker, daemon=True)
    t.start()


def search_media(root_dirs: list[str], query: str, root_filter: str = None, limit: int = 300) -> list[dict]:
    """Ultra-fast, relevance-ranked, natural-sorted search across indexed media."""
    query = query.strip()
    if not query:
        return []

    if not _search_index and not _indexing_active:
        start_background_indexer(root_dirs)

    if _search_index and "words" not in _search_index[0]:
        for it in _search_index:
            enrich_index_item(it)

    # 1. Parse structured season/episode/year patterns from query
    q_season, q_episode = None, None
    clean_q_str = query

    se_match = re.search(r"\b[sS](\d+)[eE](\d+)\b", clean_q_str)
    if se_match:
        q_season, q_episode = int(se_match.group(1)), int(se_match.group(2))
        clean_q_str = re.sub(r"\b[sS]\d+[eE]\d+\b", "", clean_q_str)
    else:
        s_match = re.search(r"\b(?:season\s*|s)(\d+)\b", clean_q_str, re.IGNORECASE)
        if s_match:
            q_season = int(s_match.group(1))
            clean_q_str = re.sub(r"\b(?:season\s*|s)\d+\b", "", clean_q_str, flags=re.IGNORECASE)

        ep_match = re.search(r"\b(?:episode\s*|ep\s*|e)(\d+)\b", clean_q_str, re.IGNORECASE)
        if ep_match:
            q_episode = int(ep_match.group(1))
            clean_q_str = re.sub(r"\b(?:episode\s*|ep\s*|e)\d+\b", "", clean_q_str, flags=re.IGNORECASE)

    q_year = None
    year_match = re.search(r"\b(19\d\d|20\d\d)\b", clean_q_str)
    if year_match:
        q_year = int(year_match.group(1))

    norm_q = clean_text(clean_q_str)
    norm_q_num = normalize_numerals(norm_q)
    q_words = norm_q.split()

    matches = []
    for item in _search_index:
        if q_season is not None and item.get("s_num") != q_season:
            continue
        if q_episode is not None and item.get("e_num") != q_episode:
            continue
        if q_year is not None and item.get("year") != q_year and str(q_year) not in item.get("words", set()):
            continue

        item_words = item.get("words", set())
        full_path_lower = item.get("path", "").lower()

        matched_all = True
        for qw in q_words:
            if qw in item_words:
                continue
            if (qw in ROMAN_TO_ARABIC and ROMAN_TO_ARABIC[qw] in item_words) or (qw in ARABIC_TO_ROMAN and ARABIC_TO_ROMAN[qw] in item_words):
                continue
            # Prefix match for alphabetical tokens >= 3 letters
            if not qw.isdigit() and len(qw) >= 3 and any(w.startswith(qw) for w in item_words):
                continue
            # Fallback for alphabetical tokens >= 3 letters in full path
            if not qw.isdigit() and len(qw) >= 3 and qw in full_path_lower:
                continue
            matched_all = False
            break

        if not matched_all:
            continue

        score = 0
        ct = item.get("clean_title", "")
        ct_num = item.get("clean_title_num", "")
        cn = item.get("clean_name", "")

        # Prefer active tab (Movies vs TV Shows)
        if root_filter:
            rf = root_filter.lower().replace(" ", "")
            if rf in item.get("path", "").lower().replace(" ", ""):
                score += 2000

        # Exact / prefix title matches
        if norm_q:
            if norm_q == ct or norm_q_num == ct_num:
                score += 5000
            elif ct.startswith(norm_q) or ct_num.startswith(norm_q_num):
                score += 2500
            elif norm_q in ct or norm_q_num in ct_num:
                score += 1500
            elif norm_q in cn:
                score += 500

            for qw in q_words:
                if qw in ct.split() or qw in ct_num.split():
                    score += 400
                elif qw in cn.split():
                    score += 100

        if q_season is not None:
            score += 1000
        if q_episode is not None:
            score += 1000
        if q_year is not None and item.get("year") == q_year:
            score += 800

        if item.get("media_type") == "Movie":
            score -= min(50, len(item.get("name", "")) // 4)

        matches.append((score, item))

    # Fallback to disk find if library was empty on cold start
    if not matches and len(_search_index) == 0:
        for r in root_dirs:
            root_path = Path(r)
            if not root_path.exists():
                continue
            try:
                cmd = ["find", str(root_path), "-maxdepth", "4", "-iname", f"*{query}*"]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                for line in res.stdout.splitlines():
                    p = Path(line.strip())
                    if p.is_file() and p.suffix.lower() in MEDIA_EXTENSIONS:
                        it = {
                            "name": p.name,
                            "path": str(p),
                            "size": p.stat().st_size,
                            "rel_path": str(p.relative_to(root_path)),
                            "folder": p.parent.name
                        }
                        enrich_index_item(it)
                        matches.append((100, it))
            except Exception:
                pass

    # Sort by score DESC, then series/title, year, season, episode, name
    matches.sort(key=lambda x: (
        -x[0],
        natural_sort_key(x[1].get("series", "")),
        x[1].get("year") or 0,
        x[1].get("s_num") if x[1].get("s_num") is not None else 9999,
        x[1].get("e_num") if x[1].get("e_num") is not None else 9999,
        natural_sort_key(x[1].get("name", ""))
    ))

    # Strip non-serializable fields before returning
    clean_results = []
    for m in matches:
        c = dict(m[1])
        c.pop("words", None)
        clean_results.append(c)

    if limit and limit > 0:
        clean_results = clean_results[:limit]

    return clean_results


# Load cache on module import
load_index_from_disk()


def calculate_metrics(items: list[dict]) -> dict:
    """Calculates total duration, bitrate, estimated ISO size, and Odyssey compatibility."""
    total_seconds = sum(item.get("duration", 0.0) for item in items)
    count = len(items)

    if total_seconds <= 0:
        return {
            "count": count,
            "total_seconds": 0,
            "duration_formatted": "0m 0s",
            "video_bitrate_kbps": 0,
            "estimated_size_mb": 0,
            "percentage_used": 0.0,
            "quality_tier": "None",
            "quality_color": "gray",
            "can_fit": True,
            "warning": None,
        }

    hours = int(total_seconds // 3600)
    minutes = int((total_seconds % 3600) // 60)
    seconds = int(total_seconds % 60)
    dur_str = f"{hours}h {minutes}m {seconds}s" if hours > 0 else f"{minutes}m {seconds}s"

    total_available_bits = DVD_SAFE_CAPACITY_MB * 1024 * 1024 * 8
    audio_and_mux_bits = total_seconds * (192000 + 150000)
    video_available_bits = total_available_bits - audio_and_mux_bits

    target_video_kbps = int((video_available_bits / total_seconds) / 1000)
    target_video_kbps = max(1500, min(7500, target_video_kbps))

    total_rate_kbps = target_video_kbps + 192 + 150
    estimated_size_mb = round((total_seconds * total_rate_kbps * 1000) / 8 / (1024 * 1024), 1)

    if estimated_size_mb > DVD_SAFE_CAPACITY_MB:
        estimated_size_mb = DVD_SAFE_CAPACITY_MB

    percentage_used = round((estimated_size_mb / DVD_SAFE_CAPACITY_MB) * 100.0, 1)

    if total_seconds <= 7500:  # <= 125 mins
        quality_tier = "Pristine Retail DVD Quality"
        quality_color = "#28a745"
        warning = None
        can_fit = True
    elif total_seconds <= 10800:  # <= 180 mins
        quality_tier = "High Quality (Great for Car Screen)"
        quality_color = "#17a2b8"
        warning = None
        can_fit = True
    elif total_seconds <= 13500:  # <= 225 mins (~3h 45m)
        quality_tier = "Medium Quality (Noticeable compression in fast/snow scenes)"
        quality_color = "#ffc107"
        warning = "Higher compression required to fit on single disc."
        can_fit = True
    else:
        quality_tier = "Low Quality (Exceeds recommended DVD-5 runtime)"
        quality_color = "#dc3545"
        warning = "Runtime exceeds 3.5 hours. Video will have heavy compression artifacts."
        can_fit = False

    return {
        "count": count,
        "total_seconds": round(total_seconds, 1),
        "duration_formatted": dur_str,
        "video_bitrate_kbps": target_video_kbps,
        "estimated_size_mb": estimated_size_mb,
        "percentage_used": min(100.0, percentage_used),
        "quality_tier": quality_tier,
        "quality_color": quality_color,
        "can_fit": can_fit,
        "warning": warning,
    }


class BurnManager:
    """Manages the lifecycle of copying, transcoding, authoring, and burning a DVD."""

    def __init__(self):
        self.lock = threading.Lock()
        self.status = "idle"
        self.progress = 0
        self.current_step = ""
        self.logs = []
        self.error_message = None
        self._cancel_flag = False
        self._thread = None

    def log(self, message: str):
        timestamp = time.strftime("%H:%M:%S")
        entry = f"[{timestamp}] {message}"
        logger.info(entry)
        with self.lock:
            self.logs.append(entry)

    def get_state(self) -> dict:
        with self.lock:
            return {
                "status": self.status,
                "progress": self.progress,
                "current_step": self.current_step,
                "logs": self.logs[-50:],
                "error_message": self.error_message,
            }

    def start_burn(self, items: list[dict], disc_label: str = "ODYSSEY_DVD", burn_speed: int = 4):
        with self.lock:
            if self.status not in ("idle", "completed", "error"):
                raise RuntimeError("A burn job is already in progress.")
            self.status = "starting"
            self.progress = 0
            self.current_step = "Initializing pipeline..."
            self.logs = []
            self.error_message = None
            self._cancel_flag = False
            self._burn_start_time = time.time()

        self._thread = threading.Thread(
            target=self._run_pipeline,
            args=(items, disc_label, burn_speed),
            daemon=True
        )
        self._thread.start()

    def _set_status(self, status: str, step: str, progress: int):
        with self.lock:
            self.status = status
            self.current_step = step
            self.progress = progress
        self.log(f"{step} ({progress}%)")

    def _run_pipeline(self, items: list[dict], disc_label: str, burn_speed: int):
        scratch = DEFAULT_SCRATCH_DIR
        try:
            if scratch.exists():
                shutil.rmtree(scratch)
            scratch.mkdir(parents=True, exist_ok=True)

            metrics = calculate_metrics(items)
            video_bitrate = metrics["video_bitrate_kbps"]
            num_titles = len(items)

            self.log(f"Starting DVD creation for {num_titles} title(s). Target bitrate: {video_bitrate} kbps")

            title_mpg_paths = []
            titles_info = []

            for idx, item in enumerate(items, start=1):
                src_path = Path(item["path"])
                self.log(f"Processing Title {idx}/{num_titles}: {src_path.name}")

                self._set_status(
                    "copying",
                    f"Copying {idx}/{num_titles}: {src_path.name} to Mac SSD",
                    int(5 + (idx - 1) * 30 / num_titles)
                )

                local_src = scratch / f"input_{idx}{src_path.suffix}"
                with open(src_path, "rb") as fsrc, open(local_src, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst, length=16 * 1024 * 1024)
                self.log(f"Copied to local SSD: {local_src.name}")

                self._set_status(
                    "transcoding",
                    f"Transcoding {idx}/{num_titles}: {src_path.stem} (DVD NTSC 16:9)",
                    int(10 + (idx - 0.5) * 40 / num_titles)
                )

                out_mpg = scratch / f"title_{idx}.mpg"
                vf = "scale=720:480:force_original_aspect_ratio=decrease,pad=720:480:(ow-iw)/2:(oh-ih)/2,setsar=32/27,setdar=16/9"

                # Audio stream selection: default to English
                target_audio_idx = item.get("selected_audio_stream_index")
                if target_audio_idx is None:
                    target_audio_idx = item.get("audio_stream_index")

                selected_audio = None
                try:
                    local_probe = probe_file(str(local_src))
                    audio_streams = local_probe.get("audio_streams", [])
                    if target_audio_idx is not None:
                        for a in audio_streams:
                            if a.get("stream_index") == target_audio_idx:
                                selected_audio = a
                                break
                    if not selected_audio:
                        selected_audio = select_best_audio_stream(audio_streams)
                except Exception as e:
                    self.log(f"Notice: ffprobe on {local_src.name} encountered error: {e}")
                    selected_audio = None

                if selected_audio:
                    a_idx = selected_audio["stream_index"]
                    a_label = selected_audio.get("label", "Audio")
                    self.log(f"Title {idx} audio: mapping Stream #{a_idx} [{a_label}]")
                    ffmpeg_audio_inputs = []
                    audio_map_args = ["-map", f"0:{a_idx}"]
                    audio_track_desc = f"Stream #{a_idx} [{a_label}]"
                else:
                    self.log(f"Warning: No audio stream found for Title {idx}. Generating silent stereo AC-3 track.")
                    ffmpeg_audio_inputs = ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
                    audio_map_args = ["-map", "1:a:0"]
                    audio_track_desc = "AC-3 (Stereo, Synthesized)"

                titles_info.append({
                    "name": src_path.name,
                    "path": str(src_path),
                    "audio_track": audio_track_desc
                })

                ffmpeg_cmd = [
                    "ffmpeg", "-y",
                    "-i", str(local_src),
                    *ffmpeg_audio_inputs,
                    "-map", "0:v:0",
                    *audio_map_args,
                    "-vf", vf,
                    "-target", "ntsc-dvd",
                    "-b:v", f"{video_bitrate}k",
                    "-maxrate", "8000k",
                    "-bufsize", "1835k",
                    "-c:a", "ac3",
                    "-b:a", "192k",
                    "-ac", "2",
                    "-ar", "48000",
                    str(out_mpg)
                ]
                res = subprocess.run(ffmpeg_cmd, capture_output=True, text=True)
                if res.returncode != 0:
                    self.log(f"Transcoding failed for Title {idx}: {res.stderr}")
                    raise RuntimeError(f"FFmpeg transcode failed for Title {idx}:\n{res.stderr[-500:]}")
                self.log(f"Transcoded Title {idx} successfully ({out_mpg.stat().st_size // (1024*1024)} MB)")

                local_src.unlink(missing_ok=True)
                title_mpg_paths.append(out_mpg)

            self._set_status("authoring", "Authoring DVD-Video structure with First Play JumpTT 1 and chapter points", 55)
            dvd_root = scratch / "dvd_root"
            dvd_root.mkdir(parents=True, exist_ok=True)

            xml_path = scratch / "dvdauthor.xml"
            xml_lines = [
                f'<dvdauthor dest="{dvd_root}">',
                '  <vmgm>',
                '    <menus>',
                '      <video format="ntsc" aspect="16:9" />',
                '    </menus>',
                '    <fpc>jump title 1;</fpc>',
                '  </vmgm>',
                '  <titleset>',
                '    <titles>',
            ]

            for idx, mpg_path in enumerate(title_mpg_paths, start=1):
                next_title = idx + 1 if idx < num_titles else 1
                chap_list = ["0"] + [f"{m}:00" for m in range(5, 200, 5)]
                chaps_str = ",".join(chap_list)

                xml_lines.append('      <pgc>')
                xml_lines.append(f'        <vob file="{mpg_path}" chapters="{chaps_str}" />')
                xml_lines.append(f'        <post>jump title {next_title};</post>')
                xml_lines.append('      </pgc>')

            xml_lines.extend([
                '    </titles>',
                '  </titleset>',
                '</dvdauthor>'
            ])

            with open(xml_path, "w") as f:
                f.write("\n".join(xml_lines))

            env = os.environ.copy()
            env["VIDEO_FORMAT"] = "NTSC"
            subprocess.run(["dvdauthor", "-x", str(xml_path)], check=True, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            (dvd_root / "AUDIO_TS").mkdir(exist_ok=True)
            self.log("DVD-Video filesystem authored with compliant First Play JumpTT 1.")

            for p in title_mpg_paths:
                p.unlink(missing_ok=True)

            self._set_status("mastering", "Creating strict DVD-Video UDF 1.02 ISO with mkisofs", 65)
            clean_label = re.sub(r'[^A-Z0-9_]', '_', disc_label.upper())[:30] or "ODYSSEY_DVD"
            iso_path = scratch / "disc.iso"

            mkisofs_cmd = [
                "mkisofs",
                "-dvd-video",
                "-V", clean_label,
                "-o", str(iso_path),
                str(dvd_root)
            ]
            subprocess.run(mkisofs_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            shutil.rmtree(dvd_root, ignore_errors=True)
            iso_size_mb = iso_path.stat().st_size // (1024 * 1024)
            self.log(f"Compliant ISO mastered successfully: {iso_size_mb} MB")

            self._set_status("waiting_disc", "Checking optical drive for blank DVD-R...", 70)
            while True:
                status_res = subprocess.run(["drutil", "status"], capture_output=True, text=True)
                if "blank" in status_res.stdout.lower() or "overwritable" in status_res.stdout.lower():
                    self.log("Blank optical media confirmed in burner!")
                    break
                self.log("Waiting for blank DVD to be inserted in drive...")
                time.sleep(3)

            self._set_status("burning", f"Burning DVD at {burn_speed}x write speed...", 75)
            burn_cmd = ["hdiutil", "burn", str(iso_path), "-speed", str(burn_speed), "-puppetstrings"]

            proc = subprocess.Popen(burn_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                if "PERCENT:" in line:
                    match = re.search(r"PERCENT:\s*([\d\.]+)", line)
                    if match:
                        pct = float(match.group(1))
                        overall = int(75 + (pct / 100.0) * 20)
                        self._set_status("burning", f"Burning DVD: {pct:.1f}%", overall)
                elif "Verifying" in line:
                    self._set_status("verifying", "Verifying burned sectors on optical disc...", 95)
                elif line:
                    self.log(f"[burn] {line}")

            proc.wait()
            if proc.returncode != 0:
                raise RuntimeError(f"hdiutil burn failed with exit code {proc.returncode}")

            iso_path.unlink(missing_ok=True)
            shutil.rmtree(scratch, ignore_errors=True)

            duration = int(time.time() - getattr(self, "_burn_start_time", time.time()))
            try:
                record_burn_history(
                    items=items,
                    disc_label=clean_label,
                    speed=burn_speed,
                    status="completed",
                    iso_size_mb=iso_size_mb,
                    duration_seconds=duration,
                    titles_info=titles_info
                )
            except Exception as hist_err:
                logger.error(f"Failed to record completed burn in history: {hist_err}")

            self._set_status("completed", "Burn completed successfully! Disc ejected.", 100)
            self.log("🎉 DVD is ready for your Honda Odyssey!")

        except Exception as e:
            logger.exception("Burn pipeline failed")
            duration = int(time.time() - getattr(self, "_burn_start_time", time.time()))
            try:
                record_burn_history(
                    items=items,
                    disc_label=disc_label,
                    speed=burn_speed,
                    status="failed",
                    error=str(e),
                    duration_seconds=duration,
                    titles_info=titles_info if "titles_info" in locals() and titles_info else None
                )
            except Exception as hist_err:
                logger.error(f"Failed to record failed burn in history: {hist_err}")

            with self.lock:
                self.status = "error"
                self.error_message = str(e)
                self.current_step = f"Failed: {e}"
            self.log(f"ERROR: {e}")
            shutil.rmtree(scratch, ignore_errors=True)


burn_manager = BurnManager()

# Pre-populate history from server.log if burn_history.json does not exist yet
try:
    load_history()
except Exception as e:
    logger.error(f"Failed to initialize burn history: {e}")
