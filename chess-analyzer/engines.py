"""Generic UCI engine discovery, lifecycle and analysis.

Nothing in this module knows about any particular engine. Engines are found
from (in this order of priority):

1. the ``engines`` list in ``engines.json`` (explicit entries, globs allowed)
2. the ``CHESS_ENGINES`` environment variable
3. every ``.exe`` found in the engine folders (``engines/``, ``CHESS_ENGINE_DIRS``,
   ``engine_dirs`` from the config file) and in the project root

Every engine runs as a long-lived child process driven through python-chess'
synchronous ``SimpleEngine`` (which owns a private asyncio loop in a
background thread, so this works the same on Windows as everywhere else).
"""
from __future__ import annotations

import atexit
import concurrent.futures
import fnmatch
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import chess
import chess.engine

from hub import Hub
from positions import pv_to_san

log = logging.getLogger("engines")

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"

STARTUP_TIMEOUT = 15.0   # seconds to wait for "uciok"
COMMAND_TIMEOUT = 30.0   # seconds for setoption/isready round trips
STOP_TIMEOUT = 5.0       # seconds an engine gets to answer "stop"
MAX_MULTIPV = 32

# Options python-chess manages itself, or that only make sense to the
# protocol layer. They are never shown in the UI (MultiPV has its own control).
HIDDEN_OPTIONS = {
    "multipv", "ponder", "uci_chess960", "uci_variant", "uci_analysemode",
    "uci_showcurrline", "uci_showrefutations", "uci_opponent",
}

DEFAULT_IGNORE = [
    "python*.exe", "pythonw*.exe", "pip*.exe", "uv*.exe", "unins*.exe", "setup*.exe",
    "*installer*.exe", "*uninstall*.exe", "vc_redist*.exe", "vcredist*.exe", "node*.exe",
    "chromedriver*.exe", "geckodriver*.exe",
]

_TIMEOUT_ERRORS = (TimeoutError, concurrent.futures.TimeoutError)


class EngineUnavailable(Exception):
    """The engine cannot be used right now (message is user-facing)."""


class OptionError(ValueError):
    """A UCI option value was invalid (message is user-facing)."""


# --------------------------------------------------------------------------
# Option validation
# --------------------------------------------------------------------------

def coerce_option(opt: chess.engine.Option, value: Any) -> Any:
    """Type-check ``value`` against the option declared by the engine and
    clamp numbers to the engine's own min/max. Raises OptionError."""
    t = opt.type
    name = opt.name
    if t == "spin":
        if isinstance(value, bool) or value is None or (isinstance(value, str) and not value.strip()):
            raise OptionError(f"'{name}' needs a whole number.")
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise OptionError(f"'{name}' needs a whole number, got {value!r}.") from None
        if math.isnan(num) or math.isinf(num):
            raise OptionError(f"'{name}' needs a finite number.")
        v = int(round(num))
        if opt.min is not None and v < opt.min:
            v = opt.min
        if opt.max is not None and v > opt.max:
            v = opt.max
        return v
    if t == "check":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            s = value.strip().lower()
            if s in ("true", "1", "on", "yes"):
                return True
            if s in ("false", "0", "off", "no"):
                return False
        raise OptionError(f"'{name}' must be on or off.")
    if t == "combo":
        s = "" if value is None else str(value)
        for v in opt.var:
            if v == s:
                return v
        for v in opt.var:
            if v.lower() == s.strip().lower():
                return v
        raise OptionError(f"'{s}' is not valid for '{name}'. Choose one of: {', '.join(opt.var)}.")
    if t in ("string", "file", "path"):
        s = "" if value is None else str(value)
        if any(c in s for c in "\r\n\x00"):
            raise OptionError(f"'{name}' must be a single line of text.")
        if len(s) > 2048:
            raise OptionError(f"'{name}' is too long.")
        return s
    raise OptionError(f"Option '{name}' (type '{t}') cannot be set.")


def find_option(options: dict, name: str) -> Optional[chess.engine.Option]:
    if name in options:
        return options[name]
    low = str(name).lower()
    for key, opt in options.items():
        if key.lower() == low:
            return opt
    return None


def clean_default(opt: chess.engine.Option) -> Any:
    """Declared default, with UCI's '<empty>' placeholder turned into ''."""
    default = opt.default
    if opt.type in ("string", "file", "path") and (default is None or default == "<empty>"):
        return ""
    return default


def option_to_json(opt: chess.engine.Option, value: Any) -> dict:
    default = clean_default(opt)
    d = {"name": opt.name, "type": opt.type, "default": default}
    if opt.type == "spin":
        d["min"], d["max"] = opt.min, opt.max
    if opt.type == "combo":
        d["var"] = list(opt.var)
    if opt.type != "button":
        d["value"] = default if value is None else value
    return d


def describe_error(exc: BaseException, starting: bool = False) -> str:
    if isinstance(exc, FileNotFoundError):
        return "Executable not found (it may have been moved or deleted)."
    if isinstance(exc, PermissionError):
        return "Permission denied - the file is not executable or is blocked (antivirus / Windows 'Unblock')."
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (193, 216):
        return "Not a valid program for this Windows/CPU (wrong architecture or a corrupt download)."
    if isinstance(exc, chess.engine.EngineTerminatedError):
        if starting:
            return (f"The engine exited during start-up ({exc}). It may need a build matching your CPU "
                    "(avx2/bmi2/popcnt), a missing DLL, or a net file next to the executable.")
        return f"The engine process stopped unexpectedly ({exc})."
    if isinstance(exc, _TIMEOUT_ERRORS):
        return "The engine did not answer in time - it may not be a UCI engine, or it is frozen."
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


# --------------------------------------------------------------------------
# Persistent settings (saved option values per engine)
# --------------------------------------------------------------------------

class SettingsStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.data: dict = {"engines": {}}
        try:
            if path.is_file():
                loaded = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict) and isinstance(loaded.get("engines"), dict):
                    self.data = loaded
        except Exception as exc:
            log.warning("Could not read %s: %s (starting with empty settings)", path, exc)

    def options(self, engine_id: str) -> dict:
        with self.lock:
            return dict(self.data["engines"].get(engine_id, {}).get("options", {}))

    def set(self, engine_id: str, name: str, value: Any) -> None:
        with self.lock:
            self.data["engines"].setdefault(engine_id, {}).setdefault("options", {})[name] = value
            self._save()

    def discard(self, engine_id: str, name: str) -> None:
        with self.lock:
            opts = self.data["engines"].get(engine_id, {}).get("options", {})
            if name in opts:
                del opts[name]
                self._save()

    def clear(self, engine_id: str) -> None:
        with self.lock:
            if engine_id in self.data["engines"]:
                self.data["engines"][engine_id]["options"] = {}
                self._save()

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # pragma: no cover
            log.warning("Could not save settings: %s", exc)


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

@dataclass
class EngineSpec:
    key: str
    name: str
    command: Optional[list] = None
    cwd: Optional[str] = None
    env: dict = field(default_factory=dict)
    source: str = "folder"            # config | env | folder
    error: Optional[str] = None       # set when the executable could not be located
    options: dict = field(default_factory=dict)  # default option values from the config file
    display: str = ""


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "engine"


def load_config() -> tuple[dict, Path, Optional[str]]:
    path = Path(os.environ.get("CHESS_CONFIG") or (APP_DIR / "engines.json")).expanduser().resolve()
    cfg: dict = {"engine_dirs": ["engines"], "scan_root": True, "ignore": [], "engines": [], "default_engine": None}
    err = None
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("the top level must be a JSON object")
            cfg.update({k: v for k, v in raw.items() if not str(k).startswith("_")})
        except Exception as exc:
            err = f"Could not read {path.name}: {exc}"
    return cfg, path, err


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [p.strip().strip('"') for p in raw.split(os.pathsep) if p.strip()]


def _has_wildcard(text: str) -> bool:
    return any(c in text for c in "*?[")


def _resolve_file(spec: str, search_dirs: list[Path], base: Path) -> tuple[Optional[Path], list[str]]:
    """Find an executable from a path / glob / bare command name."""
    tried: list[str] = []
    spec = os.path.expandvars(os.path.expanduser(str(spec).strip().strip('"')))
    if not spec:
        return None, tried
    p = Path(spec)
    candidates = [p] if p.is_absolute() else [base / p] + [d / p for d in search_dirs]
    for c in candidates:
        tried.append(str(c))
        try:
            if _has_wildcard(c.name):
                if c.parent.is_dir():
                    matches = sorted(m for m in c.parent.glob(c.name) if m.is_file())
                    if matches:
                        return matches[0], tried
            elif c.is_file():
                return c, tried
        except OSError:
            continue
    if not p.is_absolute() and not _has_wildcard(spec) and os.sep not in spec and "/" not in spec:
        found = shutil.which(spec)  # engines installed on PATH
        if found:
            return Path(found), tried
    return None, tried


def _norm(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _split_args(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    import shlex
    return shlex.split(str(value), posix=(os.name != "nt"))


def discover_specs() -> tuple[list[EngineSpec], dict]:
    cfg, cfg_path, cfg_err = load_config()
    base = cfg_path.parent if cfg_path.parent.exists() else APP_DIR

    def as_dir(d: str) -> Path:
        p = Path(os.path.expandvars(os.path.expanduser(str(d))))
        return p if p.is_absolute() else (base / p)

    dirs: list[Path] = []
    for d in list(cfg.get("engine_dirs") or []) + _env_list("CHESS_ENGINE_DIRS"):
        p = as_dir(d)
        if p not in dirs:
            dirs.append(p)
    scan_root = bool(cfg.get("scan_root", True))
    search_dirs = dirs + ([APP_DIR] if scan_root else [])
    ignore = [s.lower() for s in DEFAULT_IGNORE + list(cfg.get("ignore") or [])]

    specs: list[EngineSpec] = []
    claimed: set[str] = set()

    def add_found(name: str, path: Path, source: str, args=None, cwd=None, env=None, options=None) -> None:
        claimed.add(_norm(path))
        command = [str(path)] + _split_args(args)
        cwd_s = str(cwd) if cwd else str(path.parent)
        specs.append(EngineSpec(
            key="|".join(command) + "|" + cwd_s, name=name, command=command, cwd=cwd_s,
            env=dict(env or {}), source=source, options=dict(options or {}), display=" ".join(command)))

    def add_missing(name: str, source: str, tried: list[str], options=None) -> None:
        shown = ", ".join(tried[:4]) + ("..." if len(tried) > 4 else "")
        specs.append(EngineSpec(
            key="missing:" + name.lower(), name=name, source=source, options=dict(options or {}),
            error=f"Executable not found. Drop it into '{dirs[0] if dirs else 'engines'}' or fix the path. Looked in: {shown}",
            display=tried[0] if tried else ""))

    # 1. explicit config entries -------------------------------------------------
    for entry in cfg.get("engines") or []:
        if not isinstance(entry, dict) or entry.get("enabled") is False:
            continue
        try:
            name = str(entry.get("name") or "").strip()
            options = entry.get("options") if isinstance(entry.get("options"), dict) else {}
            env = {str(k): str(v) for k, v in (entry.get("env") or {}).items()}
            cwd = entry.get("cwd")
            cwd_p = as_dir(cwd) if cwd else None
            command = entry.get("command")
            if isinstance(command, list) and command:
                first = str(command[0]).replace("{python}", sys.executable)
                path, tried = _resolve_file(first, search_dirs, base)
                rest = [str(c).replace("{python}", sys.executable) for c in command[1:]]
                if path is None:
                    add_missing(name or first, "config", tried, options)
                else:
                    add_found(name or path.stem, path, "config", args=rest, cwd=cwd_p or base, env=env, options=options)
                continue
            candidates: list[str] = []
            if entry.get("path_env"):
                v = os.environ.get(str(entry["path_env"]))
                if v:
                    candidates.append(v)
            if entry.get("path"):
                candidates.append(str(entry["path"]))
            found, all_tried = None, []
            for cand in candidates:
                found, tried = _resolve_file(cand, search_dirs, base)
                all_tried += tried
                if found:
                    break
            label = name or (Path(candidates[0]).stem if candidates else "engine")
            if found:
                add_found(name or found.stem, found, "config", args=entry.get("args"), cwd=cwd_p, env=env, options=options)
            else:
                add_missing(label, "config", all_tried or ["(no path configured)"], options)
        except Exception as exc:  # a bad entry must never break discovery
            log.warning("Bad engine entry %r: %s", entry, exc)

    # 2. CHESS_ENGINES environment variable --------------------------------------
    for item in _env_list("CHESS_ENGINES"):
        name, _, path_s = item.partition("=") if "=" in item else ("", "", item)
        path, tried = _resolve_file(path_s, search_dirs, base)
        if path is None:
            add_missing(name.strip() or Path(path_s).stem or "engine", "env", tried)
        elif _norm(path) not in claimed:
            add_found(name.strip() or path.stem, path, "env")

    # 3. folder scan --------------------------------------------------------------
    def is_candidate(p: Path, in_root: bool) -> bool:
        low = p.name.lower()
        if any(fnmatch.fnmatch(low, pat) for pat in ignore):
            return False
        if low.endswith(".exe"):
            return True
        if os.name != "nt" and not in_root and p.suffix == "" and os.access(p, os.X_OK):
            return True
        return False

    def scan(folder: Path, depth: int, in_root: bool) -> None:
        try:
            entries = sorted(folder.iterdir(), key=lambda e: e.name.lower())
        except OSError:
            return
        for e in entries:
            try:
                if e.is_file():
                    if is_candidate(e, in_root) and _norm(e) not in claimed:
                        add_found(e.stem, e, "folder")
                elif e.is_dir() and depth > 0 and not e.name.startswith((".", "__")):
                    scan(e, depth - 1, False)
            except OSError:
                continue

    for d in dirs:
        if d.is_dir():
            scan(d, 2, False)
    if scan_root:
        scan(APP_DIR, 0, True)

    info = {
        "config_file": str(cfg_path) if cfg_path.is_file() else None,
        "config_error": cfg_err,
        "engine_dirs": [str(d) for d in dirs] + ([str(APP_DIR)] if scan_root else []),
        "default_engine": cfg.get("default_engine"),
    }
    return specs, info


# --------------------------------------------------------------------------
# Analysis request + live state
# --------------------------------------------------------------------------

@dataclass
class AnalysisRequest:
    client: str
    seq: int
    board: chess.Board
    limit: Optional[chess.engine.Limit]
    multipv: int = 1
    engine_id: str = ""
    cancelled: bool = False
    got_output: bool = False


class LiveAnalysis:
    """Latest engine opinion for one request. ``snapshot`` is called from the
    SSE thread whenever it is ready to send, so it is always current."""

    _LINE_KEYS = ("depth", "seldepth", "nodes", "nps", "time", "tbhits", "score", "wdl")

    def __init__(self, req: AnalysisRequest, engine_id: str):
        self.req = req
        self.engine_id = engine_id
        self.lock = threading.Lock()
        self.lines: dict[int, dict] = {}
        self.stats: dict[str, Any] = {}
        self.state = "thinking"
        self.best: Optional[str] = None
        self.started = time.time()

    def update(self, info: chess.engine.InfoDict) -> bool:
        changed = False
        with self.lock:
            for key in ("depth", "seldepth", "nodes", "nps", "time", "hashfull", "tbhits"):
                if key in info:
                    self.stats[key] = info[key]
                    changed = True
            pv = info.get("pv")
            if pv:
                mp = int(info.get("multipv", 1) or 1)
                if 1 <= mp <= self.req.multipv:
                    cur = self.lines.setdefault(mp, {})
                    for key in self._LINE_KEYS:
                        if key in info:
                            cur[key] = info[key]
                    if "score" in info:
                        cur["bound"] = "lower" if info.get("lowerbound") else "upper" if info.get("upperbound") else None
                    cur["pv"] = list(pv)
                    changed = True
        return changed

    def finish(self, best: Optional[chess.engine.PlayResult]) -> None:
        with self.lock:
            self.state = "done"
            self.best = best.move.uci() if best is not None and best.move is not None else None

    def snapshot(self) -> dict:
        with self.lock:
            lines = {k: dict(v) for k, v in self.lines.items()}
            stats = dict(self.stats)
            state, best = self.state, self.best
        out = []
        board = self.req.board
        for mp in sorted(lines):
            l = lines[mp]
            ucis, sans, text = pv_to_san(board, l.get("pv", []))
            if not ucis:
                continue
            cp = mate = None
            score = l.get("score")
            if score is not None:
                w = score.white()
                if w.is_mate():
                    mate = w.mate()
                else:
                    cp = w.score()
            wdl = None
            if l.get("wdl") is not None:
                try:
                    x = l["wdl"].white()
                    wdl = [x.wins, x.draws, x.losses]
                except Exception:
                    wdl = None
            out.append({
                "multipv": mp, "depth": l.get("depth"), "seldepth": l.get("seldepth"),
                "cp": cp, "mate": mate, "bound": l.get("bound"), "wdl": wdl,
                "nodes": l.get("nodes"), "nps": l.get("nps"), "time": l.get("time"),
                "pv": ucis, "san": sans, "text": text,
            })
        return {
            "type": "analysis", "seq": self.req.seq, "engine": self.engine_id,
            "fen": board.fen(), "turn": "w" if board.turn == chess.WHITE else "b",
            "state": state, "lines": out, "stats": stats, "best": best,
            "elapsed": round(time.time() - self.started, 2),
        }


# --------------------------------------------------------------------------
# One engine
# --------------------------------------------------------------------------

def _hard_kill(eng: chess.engine.SimpleEngine) -> None:
    try:
        eng.transport.kill()  # type: ignore[attr-defined]
    except Exception:
        pass


def _dispose(eng: chess.engine.SimpleEngine, graceful: bool) -> None:
    """Shut an engine process down in the background (never blocks callers)."""
    def run() -> None:
        try:
            if graceful:
                timer = threading.Timer(3.0, _hard_kill, args=(eng,))
                timer.daemon = True
                timer.start()
                try:
                    eng.quit()
                except Exception:
                    pass
                timer.cancel()
            else:
                _hard_kill(eng)
        finally:
            try:
                eng.close()
            except Exception:
                pass
    threading.Thread(target=run, daemon=True, name="engine-dispose").start()


class EngineHandle:
    def __init__(self, engine_id: str, spec: EngineSpec, manager: "EngineManager"):
        self.id = engine_id
        self.spec = spec
        self.manager = manager
        self.status = "missing" if spec.error else "idle"
        self.error: Optional[str] = spec.error
        self.engine: Optional[chess.engine.SimpleEngine] = None
        self.options: dict = {}
        self.engine_info: dict = {}
        self.applied: dict = {}
        self.options_rev = 0
        self.button_queue: list[str] = []

        self.start_lock = threading.RLock()
        self.cv = threading.Condition()
        self.pending: Optional[AnalysisRequest] = None
        self.current: Any = None
        self.current_req: Optional[AnalysisRequest] = None
        self.closed = False
        self.worker = threading.Thread(target=self._worker, daemon=True, name=f"engine-{engine_id}")
        self.worker.start()

    # ---- public info ---------------------------------------------------
    @property
    def name(self) -> str:
        return self.spec.name

    def _multipv_option(self) -> Optional[chess.engine.Option]:
        opt = find_option(self.options, "MultiPV")
        return opt if opt is not None and opt.type == "spin" else None

    @property
    def multipv_max(self) -> int:
        opt = self._multipv_option()
        if opt is None:
            return 1
        return max(1, min(int(opt.max or 1), MAX_MULTIPV))

    def summary(self) -> dict:
        return {
            "id": self.id, "name": self.name,
            "engine_name": self.engine_info.get("name"), "author": self.engine_info.get("author"),
            "path": self.spec.display, "source": self.spec.source,
            "status": self.status, "error": self.error,
            "multipv_max": self.multipv_max,
            "options_rev": self.options_rev,
        }

    def _desired_options(self) -> dict:
        desired: dict = {}
        for src in (self.spec.options, self.manager.store.options(self.id)):
            for k, v in src.items():
                opt = find_option(self.options, k)
                if opt is not None:
                    desired[opt.name] = v
        return desired

    def options_payload(self) -> dict:
        desired = self._desired_options()
        items = []
        for name, opt in self.options.items():
            if name.lower() in HIDDEN_OPTIONS:
                continue
            value = desired.get(name)
            if value is not None and opt.type != "button":
                try:
                    value = coerce_option(opt, value)
                except OptionError:
                    value = None
            items.append(option_to_json(opt, value))
        return {
            "engine": self.id, "status": self.status, "options_rev": self.options_rev,
            "multipv": {"supported": self._multipv_option() is not None, "max": self.multipv_max},
            "options": items,
        }

    # ---- status ----------------------------------------------------------
    def _set_status(self, status: str, error: Optional[str] = None) -> None:
        with self.cv:
            changed = (self.status, self.error) != (status, error)
            self.status, self.error = status, error
        if changed:
            self.manager.on_change()

    def _alive(self) -> bool:
        eng = self.engine
        if eng is None:
            return False
        try:
            return not eng.protocol.returncode.done()
        except Exception:
            return True

    def check_alive(self) -> None:
        """Called periodically: notice an idle engine that died."""
        eng = self.engine
        if eng is not None and self.status == "ready" and not self._alive():
            self._crashed(eng, "The engine process exited unexpectedly. It will be restarted on the next analysis.", notify=True)

    # ---- lifecycle -------------------------------------------------------
    def start_async(self, force: bool = False) -> None:
        def boot() -> None:
            try:
                self._ensure_started(force=force)
            except EngineUnavailable:
                pass
            except Exception:  # pragma: no cover
                log.exception("unexpected start failure for %s", self.id)
        threading.Thread(target=boot, daemon=True, name=f"boot-{self.id}").start()

    def _drop_engine(self, graceful: bool = False) -> None:
        eng, self.engine = self.engine, None
        self.applied = {}
        if eng is not None:
            _dispose(eng, graceful)

    def _crashed(self, eng: Optional[chess.engine.SimpleEngine], message: str, notify: bool = False) -> None:
        with self.start_lock:
            if eng is not None and self.engine is not eng:
                return  # already replaced / restarted
            self._drop_engine(graceful=False)
        log.warning("engine %s crashed: %s", self.id, message)
        self._set_status("crashed", message)
        if notify:
            self.manager.hub.broadcast({"type": "toast", "level": "error", "message": f"{self.name}: {message}"})

    def _ensure_started(self, force: bool = False) -> None:
        with self.start_lock:
            if self.spec.error:
                self._set_status("missing", self.spec.error)
                raise EngineUnavailable(self.spec.error)
            if force and self.engine is not None:
                self._drop_engine(graceful=True)
            if self.engine is not None and self._alive():
                return
            if self.engine is not None:
                self._drop_engine(graceful=False)
            if self.status == "failed" and not force:
                raise EngineUnavailable(self.error or "Engine failed to start.")
            self._start_locked()

    def _start_locked(self) -> None:
        spec = self.spec
        self._set_status("starting")
        kwargs: dict = {}
        if spec.cwd:
            kwargs["cwd"] = spec.cwd
        if spec.env:
            kwargs["env"] = {**os.environ, **spec.env}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW  # no console flash
        try:
            eng = chess.engine.SimpleEngine.popen_uci(spec.command, timeout=STARTUP_TIMEOUT, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - any failure must be contained
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            msg = describe_error(exc, starting=True)
            log.warning("engine %s failed to start: %s", self.id, msg)
            self._set_status("failed", msg)
            raise EngineUnavailable(msg) from None
        try:
            eng.timeout = COMMAND_TIMEOUT
        except Exception:
            pass
        self.engine = eng
        self.options = dict(eng.options)
        self.engine_info = {"name": eng.id.get("name"), "author": eng.id.get("author")}
        self.applied = {}
        self.options_rev += 1
        try:
            self._apply_options(eng, None)
        except Exception as exc:  # engine died while applying saved options
            self._drop_engine(graceful=False)
            msg = "Engine died while applying saved options: " + describe_error(exc)
            self._set_status("failed", msg)
            raise EngineUnavailable(msg) from None
        self._set_status("ready")

    def restart(self) -> None:
        with self.cv:
            self.button_queue.clear()
        self.start_async(force=True)

    def shutdown(self) -> None:
        with self.cv:
            self.closed = True
            self.pending = None
            self.cv.notify_all()
        with self.start_lock:
            self._drop_engine(graceful=True)

    # ---- options ---------------------------------------------------------
    def set_option(self, name: str, value: Any) -> dict:
        if not self.options:
            raise OptionError(f"{self.name} is not available, so its options are unknown.")
        opt = find_option(self.options, name)
        if opt is None or opt.name.lower() in HIDDEN_OPTIONS:
            raise OptionError(f"{self.name} has no option called '{name}'.")
        if opt.type == "button":
            raise OptionError(f"'{opt.name}' is a button, not a value.")
        v = coerce_option(opt, value)
        self.manager.store.set(self.id, opt.name, v)
        clamped = False
        if opt.type == "spin":
            try:
                clamped = int(round(float(value))) != v
            except (TypeError, ValueError):
                clamped = False
        return {"name": opt.name, "value": v, "clamped": clamped}

    def press_button(self, name: str) -> str:
        opt = find_option(self.options, name) if self.options else None
        if opt is None or opt.type != "button":
            raise OptionError(f"{self.name} has no button called '{name}'.")
        with self.cv:
            self.button_queue.append(opt.name)
        return opt.name

    def reset_options(self) -> None:
        self.manager.store.clear(self.id)

    def _configure_one(self, eng, opt, value, errors: list, revert: bool) -> bool:
        try:
            eng.configure({opt.name: value})
            self.applied[opt.name] = value
            return True
        except chess.engine.EngineTerminatedError:
            raise
        except _TIMEOUT_ERRORS:
            raise
        except (chess.engine.EngineError, ValueError, TypeError) as exc:
            errors.append(f"{self.name} rejected {opt.name} = {value!r}: {exc}")
            if revert:
                if opt.name in self.applied:
                    self.manager.store.set(self.id, opt.name, self.applied[opt.name])
                else:
                    self.manager.store.discard(self.id, opt.name)
            return False

    def _apply_options(self, eng, req: Optional[AnalysisRequest]) -> None:
        """Send only the options that differ from what the process already has.
        A fresh process starts with ``applied == {}`` so saved options are
        re-applied automatically after every (re)start."""
        errors: list[str] = []
        reverted = False
        desired = self._desired_options()
        with self.cv:
            buttons, self.button_queue = self.button_queue, []

        # options the user reset to default
        for name in list(self.applied):
            if name not in desired:
                opt = eng.options.get(name)
                if opt is not None and opt.type != "button":
                    dflt = clean_default(opt)
                    if dflt is not None:
                        self._configure_one(eng, opt, dflt, errors, revert=False)
                self.applied.pop(name, None)

        for name, raw in desired.items():
            opt = find_option(eng.options, name)
            if opt is None or opt.type == "button":
                continue
            try:
                value = coerce_option(opt, raw)
            except OptionError as exc:
                errors.append(str(exc))
                self.manager.store.discard(self.id, opt.name)
                reverted = True
                continue
            if opt.name in self.applied and self.applied[opt.name] == value:
                continue
            if not self._configure_one(eng, opt, value, errors, revert=True):
                reverted = True

        for bname in buttons:
            opt = find_option(eng.options, bname)
            if opt is None:
                continue
            try:
                eng.configure({opt.name: None})
            except (chess.engine.EngineTerminatedError, *_TIMEOUT_ERRORS):
                raise
            except (chess.engine.EngineError, ValueError, TypeError) as exc:
                errors.append(f"{self.name} rejected button '{opt.name}': {exc}")

        if reverted:
            self.manager.hub.broadcast({"type": "options", "engine": self.id})
        for msg in errors:
            self._emit_error(req, msg, fatal=False)

    # ---- analysis ----------------------------------------------------------
    def request(self, req: AnalysisRequest) -> None:
        req.engine_id = self.id
        req.multipv = max(1, min(req.multipv, self.multipv_max))
        preempted: Optional[str] = None
        with self.cv:
            owner = self.pending or self.current_req
            if owner is not None and owner.client != req.client and not owner.cancelled:
                preempted = owner.client
            self.pending = req
            self.cv.notify_all()
        if preempted:
            self.manager.hub.push(preempted, {
                "type": "preempted", "engine": self.id,
                "message": f"{self.name} is now being used by another device."})
        self._stop_current()

    def cancel(self, client: str) -> None:
        stop = False
        with self.cv:
            if self.pending is not None and self.pending.client == client:
                self.pending.cancelled = True
                self.pending = None
            if self.current_req is not None and self.current_req.client == client:
                self.current_req.cancelled = True
                stop = True
        if stop:
            self._stop_current()

    def _should_stop(self, req: AnalysisRequest) -> bool:
        with self.cv:
            return self.closed or req.cancelled or self.pending is not None

    def _stop_current(self) -> None:
        with self.cv:
            an = self.current
        if an is None:
            return
        try:
            an.stop()
        except Exception:
            pass
        timer = threading.Timer(STOP_TIMEOUT, self._watchdog, args=(an,))
        timer.daemon = True
        timer.start()

    def _watchdog(self, an) -> None:
        with self.cv:
            stuck = self.current is an
            eng = self.engine
        if stuck and eng is not None:
            log.warning("engine %s ignored 'stop'; killing it", self.id)
            _hard_kill(eng)

    def _emit_error(self, req: Optional[AnalysisRequest], message: str, fatal: bool = True) -> None:
        if req is None:
            self.manager.hub.broadcast({"type": "toast", "level": "error", "message": f"{self.name}: {message}"})
            return
        self.manager.hub.push(req.client, {
            "type": "error", "engine": self.id, "seq": req.seq, "message": f"{self.name}: {message}", "fatal": fatal})

    def _worker(self) -> None:
        while True:
            with self.cv:
                while self.pending is None and not self.closed:
                    self.cv.wait()
                if self.closed:
                    return
                req, self.pending = self.pending, None
            if req.cancelled:
                continue
            try:
                self._run(req)
            except Exception:  # pragma: no cover - the worker must never die
                log.exception("engine worker error (%s)", self.id)
                self._emit_error(req, "internal error while analysing (see server log).")

    def _run(self, req: AnalysisRequest) -> None:
        for attempt in (0, 1):
            eng = None
            try:
                self._ensure_started()
                eng = self.engine
                if eng is None:
                    raise EngineUnavailable("The engine is not running.")
                if self._should_stop(req):
                    return
                self._apply_options(eng, req)
                if self._should_stop(req):
                    return
                self._analyse(eng, req)
                return
            except EngineUnavailable as exc:
                if not self._should_stop(req):
                    self._emit_error(req, str(exc))
                return
            except chess.engine.EngineTerminatedError as exc:
                self._crashed(eng, describe_error(exc))
            except Exception as exc:  # timeouts, protocol errors, ...
                log.exception("analysis failed on %s", self.id)
                if eng is not None:
                    _hard_kill(eng)
                self._crashed(eng, describe_error(exc))
            if self._should_stop(req):
                return
            if attempt == 0 and not req.got_output:
                continue  # one silent restart + retry
            self._emit_error(req, self.error or "The engine stopped responding.")
            return

    def _wait_result(self, eng, an) -> Optional[chess.engine.PlayResult]:
        box: dict = {}

        def waiter() -> None:
            try:
                box["r"] = an.wait()
            except BaseException as exc:  # noqa: BLE001
                box["e"] = exc

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        t.join(STOP_TIMEOUT)
        if t.is_alive():
            _hard_kill(eng)
            raise chess.engine.EngineTerminatedError("the engine did not finish its search")
        if isinstance(box.get("e"), chess.engine.EngineTerminatedError):
            raise box["e"]
        return box.get("r")

    def _analyse(self, eng, req: AnalysisRequest) -> None:
        hub = self.manager.hub
        live = LiveAnalysis(req, self.id)
        kwargs: dict = {}
        mp_opt = find_option(eng.options, "MultiPV")
        if mp_opt is not None and mp_opt.type == "spin":
            kwargs["multipv"] = req.multipv
        an = eng.analysis(req.board, req.limit, info=chess.engine.INFO_ALL, **kwargs)
        with self.cv:
            self.current, self.current_req = an, req
        if self._should_stop(req):
            self._stop_current()
        hub.set_latest(req.client, live.snapshot)
        try:
            for info in an:
                req.got_output = True
                if self._should_stop(req):
                    self._stop_current()
                    break
                if live.update(info):
                    hub.set_latest(req.client, live.snapshot)
            result = self._wait_result(eng, an)
            if not self._should_stop(req):
                live.finish(result)
                hub.set_latest(req.client, live.snapshot)
        finally:
            with self.cv:
                if self.current is an:
                    self.current, self.current_req = None, None


# --------------------------------------------------------------------------
# Manager
# --------------------------------------------------------------------------

class EngineManager:
    def __init__(self, hub: Hub):
        self.hub = hub
        self.store = SettingsStore(DATA_DIR / "settings.json")
        self.lock = threading.RLock()
        self.handles: dict[str, EngineHandle] = {}
        self.order: list[EngineHandle] = []
        self.config_info: dict = {}
        self.client_engine: dict[str, str] = {}
        self._monitor = threading.Thread(target=self._monitor_loop, daemon=True, name="engine-monitor")
        self._monitor.start()
        atexit.register(self.shutdown_all)

    def _monitor_loop(self) -> None:
        while True:
            time.sleep(2.0)
            with self.lock:
                handles = list(self.order)
            for h in handles:
                try:
                    h.check_alive()
                except Exception:  # pragma: no cover
                    log.exception("monitor error")

    def reload(self) -> dict:
        """Rescan folders/config/env. Running engines are kept, new ones are
        started, vanished ones are shut down, failed ones are retried."""
        specs, info = discover_specs()
        added: list[EngineHandle] = []
        retry: list[EngineHandle] = []
        with self.lock:
            by_key = {h.spec.key: h for h in self.order}
            matched = [(spec, by_key.pop(spec.key, None)) for spec in specs]
            used = {h.id for _, h in matched if h is not None}
            handles: dict[str, EngineHandle] = {}
            order: list[EngineHandle] = []
            for spec, h in matched:
                if h is not None:
                    h.spec = spec
                    if h.status in ("failed", "crashed"):
                        retry.append(h)
                else:
                    base_id = _slug(spec.name)
                    eid, n = base_id, 2
                    while eid in used:
                        eid, n = f"{base_id}-{n}", n + 1
                    used.add(eid)
                    h = EngineHandle(eid, spec, self)
                    added.append(h)
                handles[h.id] = h
                order.append(h)
            removed = list(by_key.values())
            self.handles, self.order, self.config_info = handles, order, info
        for h in removed:
            h.shutdown()
        for h in added:
            h.start_async()
        for h in retry:
            h.start_async(force=True)
        self.on_change()
        return {"added": [h.name for h in added], "removed": [h.name for h in removed], "retried": [h.name for h in retry]}

    def get(self, engine_id: str) -> Optional[EngineHandle]:
        with self.lock:
            return self.handles.get(engine_id)

    def default_id(self) -> Optional[str]:
        with self.lock:
            order = list(self.order)
            wanted = str(self.config_info.get("default_engine") or "").strip().lower()
        if wanted:
            for h in order:
                if wanted in (h.id, h.name.lower()) and h.status != "missing":
                    return h.id
        for h in order:
            if h.status == "ready":
                return h.id
        for h in order:
            if h.status in ("starting", "idle"):
                return h.id
        return order[0].id if order else None

    def payload(self) -> dict:
        with self.lock:
            engines = [h.summary() for h in self.order]
            info = dict(self.config_info)
        return {"engines": engines, "default": self.default_id(), "config": info}

    def on_change(self) -> None:
        self.hub.broadcast({"type": "engines", **self.payload()})

    def analyze(self, handle: EngineHandle, req: AnalysisRequest) -> None:
        with self.lock:
            prev = self.client_engine.get(req.client)
            self.client_engine[req.client] = handle.id
            prev_handle = self.handles.get(prev) if prev and prev != handle.id else None
        if prev_handle is not None:
            prev_handle.cancel(req.client)
        handle.request(req)

    def stop_client(self, client: str) -> None:
        with self.lock:
            handles = list(self.order)
            self.client_engine.pop(client, None)
        for h in handles:
            h.cancel(client)
        self.hub.clear_latest(client)

    def shutdown_all(self) -> None:
        with self.lock:
            handles = list(self.order)
        for h in handles:
            try:
                h.shutdown()
            except Exception:
                pass
        time.sleep(0.3)
