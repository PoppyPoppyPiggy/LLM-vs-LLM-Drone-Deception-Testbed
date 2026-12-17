"""Observatory server: follow hdsim runs live or replay them, in a browser.

  python3 -m hdsim.dashboard --results results_hd [--port 8765] [--link "DVD sim=http://127.0.0.1:8000"]

Reads results/<cell>/events/s<seed>.jsonl only; it never writes, never starts a run and never talks
to an agent, so watching cannot change an experiment. Binds to 127.0.0.1 by default.
"""
from __future__ import annotations

import argparse
import json
import sys
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
DEFAULT_LINKS = [
    ["DVD simulator console", "http://127.0.0.1:8000"],
    ["DVD companion computer", "http://127.0.0.1:3000"],
    ["ARTEX console", "http://127.0.0.1:8787"],
]
MAX_CHUNK = 2_000_000


def list_runs(root: Path) -> List[Dict[str, Any]]:
    out = []
    for ev_dir in sorted(root.glob("*/events")):
        seeds = sorted(int(p.stem[1:]) for p in ev_dir.glob("s*.jsonl") if p.stem[1:].isdigit())
        if seeds:
            done = {s: (ev_dir.parent / "traces" / f"s{s}.json").exists() for s in seeds}
            mtime = max((ev_dir / f"s{x}.jsonl").stat().st_mtime for x in seeds)
            out.append({"cell": ev_dir.parent.name, "seeds": seeds, "done": done, "mtime": round(mtime, 1)})
    return sorted(out, key=lambda r: -r["mtime"])      # newest run first


def read_events(root: Path, cell: str, seed: int, offset: int) -> Dict[str, Any]:
    """Complete lines from byte offset on. cell must be one of the listed runs (no path tricks)."""
    if cell not in {r["cell"] for r in list_runs(root)}:
        raise KeyError(cell)
    p = root / cell / "events" / f"s{int(seed)}.jsonl"
    if not p.exists():
        raise KeyError(seed)
    with open(p, "rb") as fh:
        fh.seek(max(0, int(offset)))
        chunk = fh.read(MAX_CHUNK)
    end = chunk.rfind(b"\n") + 1                    # only whole lines; the rest is still being written
    events = []
    for line in chunk[:end].splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    finished = (root / cell / "traces" / f"s{int(seed)}.json").exists()
    return {"events": events, "offset": int(offset) + end, "done": finished and end == len(chunk)}


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *a, root: Path, links: List[List[str]], **kw):
        self.root, self.links = root, links
        super().__init__(*a, **kw)

    def log_message(self, *a):          # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self) -> None:
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/runs":
                self._json({"runs": list_runs(self.root), "links": self.links})
            elif u.path == "/api/events":
                self._json(read_events(self.root, q["cell"], int(q["seed"]), int(q.get("offset", 0))))
            else:
                self._json({"error": "not found"}, 404)
        except (KeyError, ValueError) as e:
            self._json({"error": f"bad request: {e}"}, 400)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--results", default="results_hd")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--link", action="append", default=[], metavar="NAME=URL",
                    help="control-point link shown in the side panel (repeatable; replaces the defaults)")
    a = ap.parse_args(argv)
    links = [l.split("=", 1) for l in a.link] or DEFAULT_LINKS
    srv = ThreadingHTTPServer((a.host, a.port), partial(Handler, root=Path(a.results), links=links))
    print(f"observatory on http://{a.host}:{a.port}  (results: {a.results})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
