"""Chess analysis server.

    python server.py                 # http://localhost:8000
    python server.py --port 9000
    python server.py --open          # also open the browser

Backend = Flask (threaded) + python-chess.  Live engine output is pushed to the
browser over Server-Sent Events (/api/stream); everything else is plain JSON.
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path

import chess
import chess.engine
from flask import Flask, Response, jsonify, request, send_from_directory

from engines import AnalysisRequest, EngineManager, OptionError
from hub import Hub, sse_stream
from positions import parse_position, position_info

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

log = logging.getLogger("server")

hub = Hub()
manager = EngineManager(hub)
hub.on_disconnect = manager.stop_client  # a closed tab must not leave an engine thinking forever

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config["JSON_SORT_KEYS"] = False


def fail(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def body() -> dict:
    data = request.get_json(force=True, silent=True)
    return data if isinstance(data, dict) else {}


def clamp_num(value, lo, hi, default):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:
        return default
    return max(lo, min(hi, v))


@app.after_request
def no_cache(resp):
    if request.path.startswith("/api/") or request.path.endswith((".js", ".css", ".html", "/")):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ------------------------------------------------------------------ pages
@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "clients": hub.client_count()})


# ------------------------------------------------------------------ live stream
@app.get("/api/stream")
def stream():
    client = (request.args.get("client") or "").strip()[:64]
    if not client:
        return fail("missing client id")
    resp = Response(
        sse_stream(hub, client, lambda: {"type": "hello", **manager.payload()}),
        mimetype="text/event-stream",
    )
    resp.headers["Cache-Control"] = "no-cache, no-transform"
    resp.headers["X-Accel-Buffering"] = "no"
    resp.headers["Connection"] = "keep-alive"
    return resp


# ------------------------------------------------------------------ engines
@app.get("/api/engines")
def list_engines():
    return jsonify({"ok": True, **manager.payload()})


@app.post("/api/engines/reload")
def reload_engines():
    result = manager.reload()
    return jsonify({"ok": True, **result, **manager.payload()})


@app.post("/api/engines/<engine_id>/restart")
def restart_engine(engine_id):
    h = manager.get(engine_id)
    if h is None:
        return fail("Unknown engine.", 404)
    h.restart()
    return jsonify({"ok": True})


@app.get("/api/engines/<engine_id>/options")
def engine_options(engine_id):
    h = manager.get(engine_id)
    if h is None:
        return fail("Unknown engine.", 404)
    return jsonify({"ok": True, **h.options_payload()})


@app.post("/api/engines/<engine_id>/options")
def set_engine_option(engine_id):
    h = manager.get(engine_id)
    if h is None:
        return fail("Unknown engine.", 404)
    data = body()
    if "name" not in data or "value" not in data:
        return fail("Expected {name, value}.")
    try:
        result = h.set_option(str(data["name"]), data["value"])
    except OptionError as exc:
        return fail(str(exc), 422)
    return jsonify({"ok": True, **result})


@app.post("/api/engines/<engine_id>/options/reset")
def reset_engine_options(engine_id):
    h = manager.get(engine_id)
    if h is None:
        return fail("Unknown engine.", 404)
    h.reset_options()
    return jsonify({"ok": True, **h.options_payload()})


@app.post("/api/engines/<engine_id>/button")
def press_engine_button(engine_id):
    h = manager.get(engine_id)
    if h is None:
        return fail("Unknown engine.", 404)
    try:
        name = h.press_button(str(body().get("name", "")))
    except OptionError as exc:
        return fail(str(exc), 422)
    return jsonify({"ok": True, "name": name})


# ------------------------------------------------------------------ positions
@app.post("/api/position")
def validate_position():
    board, err = parse_position(body().get("fen"))
    if board is None:
        return jsonify({"ok": False, "error": err})
    return jsonify(position_info(board))


@app.post("/api/move")
def make_move():
    data = body()
    board, err = parse_position(data.get("fen"))
    if board is None:
        return fail(err or "Invalid position.")
    try:
        move = chess.Move.from_uci(str(data.get("uci", "")))
    except ValueError:
        return fail("Malformed move.")
    if move not in board.legal_moves:
        return fail("Illegal move.")
    san = board.san(move)
    board.push(move)
    return jsonify({**position_info(board), "san": san, "uci": move.uci()})


# ------------------------------------------------------------------ analysis
def parse_limit(data) -> tuple[chess.engine.Limit | None, dict]:
    data = data if isinstance(data, dict) else {}
    mode = str(data.get("mode") or "infinite")
    if mode == "time":
        secs = clamp_num(data.get("value"), 0.05, 3600, 5)
        return chess.engine.Limit(time=secs), {"mode": mode, "value": secs}
    if mode == "depth":
        d = int(clamp_num(data.get("value"), 1, 99, 20))
        return chess.engine.Limit(depth=d), {"mode": mode, "value": d}
    if mode == "nodes":
        n = int(clamp_num(data.get("value"), 1000, 10**12, 1_000_000))
        return chess.engine.Limit(nodes=n), {"mode": mode, "value": n}
    return None, {"mode": "infinite", "value": None}


@app.post("/api/analyze")
def analyze():
    """Start (or replace) the analysis for one browser tab.

    The newest request always wins: any search in progress for that tab is
    stopped, so rapid edits never queue up or produce stale results.
    """
    data = body()
    client = str(data.get("client") or "").strip()[:64]
    if not client:
        return fail("missing client id")
    try:
        seq = int(data.get("seq") or 0)
    except (TypeError, ValueError):
        seq = 0

    handle = manager.get(str(data.get("engine") or ""))
    if handle is None:
        return fail("Unknown engine.", 404)

    board, err = parse_position(data.get("fen"))
    if board is None:
        manager.stop_client(client)
        return fail(err or "Invalid position.")

    if handle.status in ("failed", "missing"):
        manager.stop_client(client)
        return fail(f"{handle.name} is unavailable: {handle.error}", 409)

    info = position_info(board, legal=False)
    if info["terminal"]:
        manager.stop_client(client)
        hub.push(client, {
            "type": "analysis", "seq": seq, "engine": handle.id, "fen": info["fen"],
            "turn": info["turn"], "state": "terminal", "terminal": info["terminal"],
            "lines": [], "stats": {}, "best": None, "elapsed": 0})
        return jsonify({"ok": True, "terminal": info["terminal"]})

    limit, norm_limit = parse_limit(data.get("limit"))
    try:
        multipv = int(data.get("multipv") or 1)
    except (TypeError, ValueError):
        multipv = 1

    req = AnalysisRequest(client=client, seq=seq, board=board, limit=limit, multipv=max(1, multipv))
    manager.analyze(handle, req)
    return jsonify({"ok": True, "seq": seq, "multipv": min(req.multipv, handle.multipv_max), "limit": norm_limit})


@app.post("/api/stop")
def stop():
    client = str(body().get("client") or "").strip()[:64]
    if client:
        manager.stop_client(client)
    return jsonify({"ok": True})


# ------------------------------------------------------------------ main
def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Chess analysis server (any UCI engine)")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"),
                        help="interface to bind (default 0.0.0.0 = reachable from your LAN/phone)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--open", action="store_true", help="open the browser")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    result = manager.reload()
    found = manager.payload()["engines"]
    print()
    print("  Chess analysis server")
    print(f"  This computer : http://localhost:{args.port}")
    if args.host in ("0.0.0.0", "::"):
        print(f"  Phone / LAN   : http://{lan_ip()}:{args.port}   (same Wi-Fi)")
    print(f"  Engines found : {len(found)}" + ("" if found else "  -> drop an .exe into the 'engines' folder and press 'Reload engines'"))
    for e in found:
        print(f"      - {e['name']}  [{e['source']}]  {e['path']}")
    print()

    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{args.port}")).start()

    from werkzeug.serving import make_server
    server = make_server(args.host, args.port, app, threaded=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        manager.shutdown_all()


if __name__ == "__main__":
    main()
