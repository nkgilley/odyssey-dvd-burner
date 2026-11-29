import os
import json
import time
import subprocess
from pathlib import Path
from flask import Flask, render_template, request, jsonify, Response, send_from_directory

from burner import (
    browse_directory,
    search_media,
    probe_file,
    probe_batch,
    natural_sort_key,
    calculate_metrics,
    burn_manager,
    start_background_indexer,
    load_history,
    delete_history_item,
    clear_history,
    MEDIA_EXTENSIONS,
    DVD_SAFE_CAPACITY_MB,
)

app = Flask(__name__)

ROOT_DIRECTORIES = {
    "Movies": os.getenv("MOVIES_DIR", "/Volumes/video/Movies"),
    "TV Shows": os.getenv("TV_DIR", "/Volumes/video/TV Shows"),
}

# Pre-warm indexing in the background
start_background_indexer(list(ROOT_DIRECTORIES.values()))


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(app.root_path, "static"), "favicon.svg", mimetype="image/svg+xml")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/browse")
def api_browse():
    root_key = request.args.get("root", "Movies")
    sub_path = request.args.get("path", "")
    root_path = ROOT_DIRECTORIES.get(root_key, ROOT_DIRECTORIES["Movies"])

    data = browse_directory(root_path, sub_path)
    data["root_key"] = root_key
    return jsonify(data)


@app.route("/api/search")
def api_search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify([])

    root_key = request.args.get("root")
    limit = request.args.get("limit", default=300, type=int)

    valid_roots = [r for r in ROOT_DIRECTORIES.values() if Path(r).exists()]
    results = search_media(valid_roots, query, root_filter=root_key, limit=limit)
    return jsonify(results)


@app.route("/api/index/status")
def api_index_status():
    from burner import _search_index, _indexing_active
    return jsonify({
        "total_items": len(_search_index),
        "indexing": _indexing_active
    })


@app.route("/api/index/rebuild", methods=["POST"])
def api_index_rebuild():
    start_background_indexer(list(ROOT_DIRECTORIES.values()), force=True)
    return jsonify({"status": "started"})


@app.route("/api/probe", methods=["POST"])
def api_probe():
    payload = request.get_json() or {}
    path = payload.get("path")
    if not path:
        return jsonify({"error": "Path required"}), 400

    try:
        data = probe_file(path)
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500



@app.route("/api/probe_batch", methods=["POST"])
def api_probe_batch():
    payload = request.get_json() or {}
    paths = payload.get("paths", [])
    if not paths:
        return jsonify([])
    data = probe_batch(paths)
    return jsonify(data)


@app.route("/api/folder_videos", methods=["POST"])
def api_folder_videos():
    payload = request.get_json() or {}
    root_key = payload.get("root", "TV Shows")
    sub_path = payload.get("path", "")
    root_path = ROOT_DIRECTORIES.get(root_key, ROOT_DIRECTORIES["TV Shows"])

    full_dir = Path(root_path) / sub_path
    video_files = []
    if full_dir.exists():
        for dirpath, _, filenames in os.walk(str(full_dir)):
            for f in filenames:
                ext = os.path.splitext(f)[1].lower()
                if ext in MEDIA_EXTENSIONS:
                    video_files.append(os.path.join(dirpath, f))

    video_files.sort(key=natural_sort_key)
    probed = probe_batch(video_files)
    return jsonify(probed)

@app.route("/api/calculate", methods=["POST"])
def api_calculate():
    payload = request.get_json() or {}
    items = payload.get("items", [])
    metrics = calculate_metrics(items)
    return jsonify(metrics)


@app.route("/api/drive")
def api_drive():
    try:
        res = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=5)
        out = res.stdout
        is_busy = "busy" in out.lower()
        has_media = "no media" not in out.lower() and not is_busy
        is_blank = "blank" in out.lower() or "overwritable" in out.lower()

        product = "Optical Drive"
        for line in out.splitlines():
            if "Product" in line:
                continue
            if "Optiarc" in line or "DVD" in line:
                product = line.strip()
                break

        return jsonify({
            "product": product,
            "has_media": has_media,
            "is_blank": is_blank,
            "is_busy": is_busy,
            "raw": out.strip()
        })
    except Exception as e:
        return jsonify({"error": str(e), "has_media": False, "is_blank": False, "is_busy": False})


@app.route("/api/burn", methods=["POST"])
def api_burn():
    payload = request.get_json() or {}
    items = payload.get("items", [])
    label = payload.get("label", "ODYSSEY_DVD")
    speed = int(payload.get("speed", 4))

    if not items:
        return jsonify({"error": "No items selected to burn"}), 400

    state = burn_manager.get_state()
    if state["status"] not in ("idle", "completed", "error"):
        return jsonify({"error": "A burn task is already running"}), 409

    try:
        burn_manager.start_burn(items, disc_label=label, burn_speed=speed)
        return jsonify({"success": True, "message": "Burn job started"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/burn/status")
def api_burn_status():
    return jsonify(burn_manager.get_state())


@app.route("/api/burn/events")
def api_burn_events():
    def event_stream():
        while True:
            state = burn_manager.get_state()
            yield f"data: {json.dumps(state)}\n\n"
            if state["status"] in ("completed", "error"):
                break
            time.sleep(1.5)

    return Response(event_stream(), mimetype="text/event-stream")


@app.route("/api/history")
def api_history():
    return jsonify(load_history())


@app.route("/api/history/<burn_id>", methods=["DELETE"])
def api_delete_history(burn_id):
    success = delete_history_item(burn_id)
    if success:
        return jsonify({"success": True, "message": "Burn history item deleted"})
    return jsonify({"error": "Item not found"}), 404


@app.route("/api/history/clear", methods=["POST"])
def api_clear_history():
    clear_history()
    return jsonify({"success": True, "message": "Burn history cleared"})


if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 5055))
    app.run(host=host, port=port, debug=False)
