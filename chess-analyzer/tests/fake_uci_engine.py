"""A tiny fake UCI engine used to test the app without a real engine.

It declares every UCI option type, supports MultiPV, streams "info" lines that
change their mind as depth grows, honours stop/movetime/depth/nodes, and has a
"Crash Now" button to simulate a crash. Not meant to play well!
"""
import random
import sys
import threading
import time

import chess

board = chess.Board()
opts = {"MultiPV": 1, "Skill Level": 20, "Hash": 16}
stop_flag = threading.Event()
worker = None
lock = threading.Lock()


def out(line):
    with lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def search(limits):
    stop_flag.clear()
    moves = list(board.legal_moves)
    if not moves:
        out("bestmove 0000")
        return
    mp = max(1, min(int(opts["MultiPV"]), len(moves)))
    rng = random.Random(board.fen())
    base = {m: rng.randint(-60, 60) for m in moves}
    start = time.time()
    depth = 0
    nodes = 0
    best = moves[0]
    while not stop_flag.is_set():
        depth += 1
        nodes += 20000 * depth
        scored = []
        for m in moves:
            wobble = rng.randint(-40, 40) // max(1, depth // 3)
            mat = 100 if board.is_capture(m) else 0
            scored.append((base[m] + wobble + mat, m))
        scored.sort(key=lambda x: -x[0])
        for i, (sc, m) in enumerate(scored[:mp]):
            b = board.copy()
            pv = [m]
            b.push(m)
            for _ in range(min(depth, 5)):
                reply = list(b.legal_moves)
                if not reply:
                    break
                r = rng.choice(reply)
                pv.append(r)
                b.push(r)
            ms = int((time.time() - start) * 1000)
            out(f"info depth {depth} seldepth {depth + 2} multipv {i + 1} score cp {sc} nodes {nodes} "
                f"nps {int(nodes / max(0.001, ms / 1000))} time {ms} pv {' '.join(x.uci() for x in pv)}")
        best = scored[0][1]
        if limits.get("depth") and depth >= limits["depth"]:
            break
        if limits.get("movetime") and (time.time() - start) * 1000 >= limits["movetime"]:
            break
        if limits.get("nodes") and nodes >= limits["nodes"]:
            break
        if depth >= 60:
            break
        stop_flag.wait(0.08)
        while limits.get("infinite") and depth >= 40 and not stop_flag.is_set():
            stop_flag.wait(0.1)
    out(f"bestmove {best.uci()}")


def main():
    global worker
    for raw in sys.stdin:
        parts = raw.strip().split()
        if not parts:
            continue
        cmd = parts[0]
        if cmd == "uci":
            out("id name FakeFish 1.0")
            out("id author nobody")
            out("option name Threads type spin default 1 min 1 max 64")
            out("option name Hash type spin default 16 min 1 max 1024")
            out("option name MultiPV type spin default 1 min 1 max 5")
            out("option name Skill Level type spin default 20 min 0 max 20")
            out("option name UCI_LimitStrength type check default false")
            out("option name UCI_Elo type spin default 1320 min 1320 max 3190")
            out("option name Style type combo default Normal var Solid var Normal var Risky")
            out("option name Debug Log File type string default <empty>")
            out("option name Clear Hash type button")
            out("option name Crash Now type button")
            out("option name Ponder type check default false")
            out("uciok")
        elif cmd == "isready":
            out("readyok")
        elif cmd == "setoption":
            try:
                n = parts.index("name")
                v = parts.index("value") if "value" in parts else len(parts)
                name = " ".join(parts[n + 1:v])
                value = " ".join(parts[v + 1:]) if v < len(parts) else None
            except ValueError:
                continue
            if name == "Crash Now":
                sys.exit(3)
            opts[name] = int(value) if value and value.isdigit() else value
        elif cmd == "ucinewgame":
            pass
        elif cmd == "position":
            if parts[1] == "startpos":
                board.set_fen(chess.STARTING_FEN)
                rest = parts[3:] if len(parts) > 2 and parts[2] == "moves" else []
            else:
                i = parts.index("moves") if "moves" in parts else len(parts)
                board.set_fen(" ".join(parts[2:i]))
                rest = parts[i + 1:]
            for m in rest:
                board.push_uci(m)
        elif cmd == "go":
            limits = {}
            i = 1
            while i < len(parts):
                if parts[i] in ("depth", "movetime", "nodes") and i + 1 < len(parts):
                    limits[parts[i]] = int(parts[i + 1])
                    i += 2
                else:
                    if parts[i] == "infinite":
                        limits["infinite"] = True
                    i += 1
            if not limits:
                limits["movetime"] = 1000
            worker = threading.Thread(target=search, args=(limits,), daemon=True)
            worker.start()
        elif cmd == "stop":
            stop_flag.set()
        elif cmd == "quit":
            stop_flag.set()
            return


if __name__ == "__main__":
    main()
