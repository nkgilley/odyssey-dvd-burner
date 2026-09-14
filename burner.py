import os
import re
import json
import time
import shutil
import logging
import threading
import subprocess
from pathlib import Path


from concurrent.futures import ThreadPoolExecutor

def natural_sort_key(s):
    if not isinstance(s, str):
        return [0]
    return [int(text) if text.isdigit() else text.lower() for text in re.split(r"(\d+)", s)]

def probe_batch(paths: list[str]) -> list[dict]:
    with ThreadPoolExecutor(max_workers=8) as executor:
        return list(executor.map(probe_file, paths))

logger = logging.getLogger("burner")
logging.basicConfig(level=logging.INFO)

MEDIA_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".mpg", ".mpeg", ".wmv", ".webm", ".flv"}
DVD_SAFE_CAPACITY_MB = 4400.0  # Safe DVD-5 target (4.38 GiB)
DEFAULT_SCRATCH_DIR = Path(os.getenv("SCRATCH_DIR", "/tmp/odyssey_burner"))
INDEX_CACHE_FILE = Path(__file__).resolve().parent / ".library_cache.json"

_probe_cache = {}
_dir_cache = {}
_dir_cache_ttl = 600  # 10 minutes

_search_index = []
_indexing_active = False


def probe_file(file_path: str) -> dict:
    """Probes a video file with ffprobe and returns metadata."""
    if file_path in _probe_cache:
        return _probe_cache[file_path]

    p = Path(file_path)
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")

    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,r_frame_rate,channels",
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
        }

    duration = float(data.get("format", {}).get("duration", 0.0))
    size = int(data.get("format", {}).get("size", p.stat().st_size))

    width = 0
    height = 0
    for s in data.get("streams", []):
        if s.get("codec_type") == "video":
            width = s.get("width", 0)
            height = s.get("height", 0)
            break

    result = {
        "path": file_path,
        "filename": p.name,
        "duration": duration,
        "size": size,
        "width": width,
        "height": height,
        "display_name": p.stem,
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


def load_index_from_disk():
    """Loads search index from disk cache if available."""
    global _search_index
    if INDEX_CACHE_FILE.exists():
        try:
            with open(INDEX_CACHE_FILE, "r") as f:
                _search_index = json.load(f)
            logger.info(f"Loaded {len(_search_index)} media items from disk cache.")
        except Exception as e:
            logger.error(f"Failed loading index cache: {e}")


def save_index_to_disk():
    """Saves current search index to disk cache."""
    try:
        with open(INDEX_CACHE_FILE, "w") as f:
            json.dump(_search_index, f)
        logger.info(f"Saved {len(_search_index)} media items to disk cache.")
    except Exception as e:
        logger.error(f"Failed saving index cache: {e}")


def start_background_indexer(root_dirs: list[str]):
    """Background thread to index media files without blocking the server."""
    global _indexing_active
    if _indexing_active:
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

                        new_index.append({
                            "name": f,
                            "path": full_p,
                            "rel_path": rel_p,
                            "folder": folder_name,
                            "size": size
                        })

        _search_index = new_index
        _indexing_active = False
        save_index_to_disk()
        logger.info(f"Background indexing complete! {len(_search_index)} items indexed.")

    t = threading.Thread(target=index_worker, daemon=True)
    t.start()


def search_media(root_dirs: list[str], query: str, limit: int = 50) -> list[dict]:
    """Ultra-fast (<1ms) in-memory search across indexed media."""
    query = query.strip().lower()
    if not query:
        return []

    if not _search_index and not _indexing_active:
        start_background_indexer(root_dirs)

    matches = []
    # Search in-memory index
    tokens = query.split()
    for item in _search_index:
        full_text = f"{item.get("folder", "")} {item.get("name", "")} {item.get("path", "")}".lower()
        if all(token in full_text for token in tokens):
            matches.append(item)
            if len(matches) >= limit:
                break

    # If index is still empty on cold start, do a quick find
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
                        matches.append({
                            "name": p.name,
                            "path": str(p),
                            "size": p.stat().st_size,
                            "rel_path": str(p.relative_to(root_path)),
                            "folder": p.parent.name
                        })
                        if len(matches) >= limit:
                            break
            except Exception:
                pass

    matches.sort(key=lambda m: (natural_sort_key(m.get("folder", "")), natural_sort_key(m.get("name", ""))))
    return matches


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

                ffmpeg_cmd = [
                    "ffmpeg", "-y",
                    "-i", str(local_src),
                    "-map", "0:v:0", "-map", "0:a:0",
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
                subprocess.run(ffmpeg_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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

            self._set_status("completed", "Burn completed successfully! Disc ejected.", 100)
            self.log("🎉 DVD is ready for your Honda Odyssey!")

        except Exception as e:
            logger.exception("Burn pipeline failed")
            with self.lock:
                self.status = "error"
                self.error_message = str(e)
                self.current_step = f"Failed: {e}"
            self.log(f"ERROR: {e}")
            shutil.rmtree(scratch, ignore_errors=True)


burn_manager = BurnManager()
