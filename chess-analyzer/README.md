# Chess Analyzer – live analysis for any UCI engine

Python backend (Flask + python-chess) and a dependency-free browser frontend.
Engines stay running between requests; the board, arrows, evaluation and
variation list update live while the engine thinks.

## Run it (Windows, Python 3.10+)

```bat
cd chess-analyzer
py -m pip install -r requirements.txt
py server.py --open
```

(or just double-click `run.bat`, which does the same and creates a virtual environment).

* On the PC: <http://localhost:8000>
* **On a phone on the same Wi-Fi:** the console prints a line like
  `Phone / LAN : http://192.168.1.23:8000`. Open that address in the phone's browser.
  If it does not load, allow Python through Windows Firewall for *Private networks*
  (Windows shows a prompt the first time), and make sure the phone is not on a
  "guest" network that isolates devices. Use `--host 127.0.0.1` to disable LAN access.
  Use `--port 9000` to change the port.

## Add a new engine

1. Drop the engine's `.exe` (plus any files it needs next to it, e.g. net files) into the
   `engines/` folder (sub-folders are fine) – or into the project folder itself.
2. Press **↻ Reload engines** in the *Engines* panel. It appears immediately, no restart.

That's all: any program that speaks UCI works (Stockfish, Berserk, Lc0, Patricia, Reckless…).
The options panel is built from whatever options the engine reports.

Other ways to point at engines anywhere on disk:

* **Environment variables**
  * `CHESS_ENGINE_DIRS` – extra folders to scan (separated by `;` on Windows)
  * `CHESS_ENGINES` – explicit engines, e.g. `Stockfish=D:\chess\stockfish.exe;C:\x\berserk.exe`
  * `CHESS_CONFIG` – use a different config file
  * `PATRICIA_PATH`, `RECKLESS_PATH` – used by the default config entries (`path_env`)
* **`engines.json`** – explicit entries (`name`, `path` with `*` wildcards, `args`, `cwd`, `env`,
  `command` list, default `options`), extra `engine_dirs`, `ignore` patterns and `default_engine`.
  Patricia and Reckless are pre-configured *only* here (`patricia*.exe`, `reckless*.exe`);
  nothing in the code is engine specific. If their files are not present they show as "not found"
  until you drop them into `engines/`.

## How it behaves

* **Live output** – engine `info` lines are streamed over Server-Sent Events (`/api/stream`);
  arrows glide to new moves as the engine changes its mind. Frames are coalesced, so a fast
  engine can never build a backlog.
* **Options** – discovered at runtime (`spin/check/combo/string/button`). Values are type-checked and
  clamped to the engine's min/max before being sent; rejected values are reverted with an error toast.
  Saved in `data/settings.json` and re-applied whenever an engine (re)starts.
* **MultiPV** – the control appears only if the engine declares a `MultiPV` option, with its own maximum.
* **Robustness** – a missing/crashing/non-UCI engine is marked *failed/crashed* with the reason; the other
  engines keep working. An engine that dies is restarted on the next analysis, and one that ignores
  `stop` is killed after 5 s.
* **Free-move mode** – drag any piece anywhere; impossible positions (no king, pawns on the back rank,
  side not to move in check, too many pieces…) snap back with a message. Side to move is automatic
  (opposite of the piece moved) or forced to White/Black. Only the final position of a burst of edits
  is analysed (each edit bumps a sequence number; stale results are discarded and the engine search is
  replaced, never queued).
* **Play mode** – legal moves only, promotion picker, clickable move list, undo.
* **Editor** – spare pieces, castling rights and side to move; applies and analyses the position.

## Files

| file | purpose |
|---|---|
| `server.py` | Flask app, REST + SSE endpoints |
| `engines.py` | discovery, UCI lifecycle, option validation, live analysis workers |
| `hub.py` | SSE channels with latest-wins analysis slot |
| `positions.py` | FEN validation, PV → SAN |
| `static/` | `index.html`, `style.css`, `app.js` |
| `engines.json` | optional configuration |
| `tests/fake_uci_engine.py` | tiny fake UCI engine for testing (`CHESS_CONFIG=tests/engines.test.json`) |
