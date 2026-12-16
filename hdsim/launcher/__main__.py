"""Launcher: start one live run from a browser and follow it on the dashboard.

  python3 -m hdsim.launcher --results ~/observatory/runs_hd --port 8791 \
      --ollama-url http://127.0.0.1:11435 [--spec experiments/hd_main.yaml]

The page picks a cell of the experiment spec and a few overrides; the server turns them into one
`python3 -m hdsim.run` command (one cell, one seed, a --tag so the run gets its own folder) and starts
it as a child process. One run at a time. Binds to 127.0.0.1. Runs started here are exploratory: the
overrides are written to config_used.yaml and must be reported as deviations if a result is ever used.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
IO = {"protocol": "protocol", "action": "abstract"}
THINK = ("off", "on", "default")


def load_spec(path: Path) -> Dict[str, Any]:
    return yaml.safe_load(Path(path).read_text())


def cell_choices(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    from hdsim.labels import describe
    out = []
    for c in spec["cells"]:
        cfg = {**spec["defaults"], **c}
        out.append({"name": c["name"], "describe": describe(cfg), "n_nodes": cfg.get("n_nodes"),
                    "honey_ratio": cfg.get("honey_ratio"), "window_s": cfg.get("window_s"),
                    "model": cfg.get("attacker_model") or cfg.get("defender_model")})
    return out


def _num(form: Dict[str, str], key: str, lo: float, hi: float, integer: bool = False) -> str:
    raw = str(form.get(key, "")).strip()
    if not re.fullmatch(r"\d+(\.\d+)?", raw):
        raise ValueError(f"{key}: a number is needed")
    v = float(raw)
    if not lo <= v <= hi or (integer and v != int(v)):
        raise ValueError(f"{key}: must be between {lo:g} and {hi:g}")
    return str(int(v)) if integer else raw


def build_command(form: Dict[str, str], spec: Dict[str, Any], spec_path: Path, out: str, url: str,
                  tag: str) -> List[str]:
    """Validate the form and return the argument list for one hdsim.run (no shell)."""
    names = {c["name"] for c in spec["cells"]}
    cell = str(form.get("cell", ""))
    if cell not in names:
        raise ValueError("cell: not in the experiment spec")
    io = str(form.get("io", ""))
    if io not in IO.values() and io not in IO:
        raise ValueError("io: protocol or abstract")
    io = IO.get(io, io)
    think = str(form.get("think", "off"))
    if think not in THINK:
        raise ValueError("think: off, on or default")
    n = _num(form, "n_nodes", 2, 30, integer=True)
    h = _num(form, "honey_ratio", 0, 0.9)
    w = _num(form, "window_s", 60, 7200, integer=True)
    seed = _num(form, "seed", 0, 9999, integer=True)
    return [sys.executable, "-m", "hdsim.run", str(spec_path), "--cells", f"^{re.escape(cell)}$",
            "--seeds", seed, "--out", str(out), "--ollama-url", url, "--think", think, "--tag", tag,
            "--after-gate", "--set", f"io={io}", "--set", f"n_nodes={n}", "--set", f"honey_ratio={h}",
            "--set", f"window_s={w}"]


class Runs:
    """At most one child run; its output goes to <results>/launcher.log."""

    def __init__(self, results: Path) -> None:
        self.results, self.proc, self.info = results, None, None

    def start(self, cmd: List[str], info: Dict[str, Any]) -> None:
        if self.proc is not None and self.proc.poll() is None:
            raise RuntimeError("a run is still going; wait for it to finish")
        self.results.mkdir(parents=True, exist_ok=True)
        log = open(self.results / "launcher.log", "a", encoding="utf-8")
        log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(cmd)}\n")
        log.flush()
        self.proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT)
        self.info = {**info, "started": time.strftime("%H:%M:%S")}

    def status(self) -> Dict[str, Any]:
        if self.proc is None:
            return {"state": "idle"}
        rc = self.proc.poll()
        tail = ""
        p = self.results / "launcher.log"
        if p.exists():
            tail = "\n".join(p.read_text(errors="replace").splitlines()[-6:])
        return {"state": "running" if rc is None else ("finished" if rc == 0 else "stopped"),
                "returncode": rc, "tail": tail, **(self.info or {})}


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *a, app: Dict[str, Any], **kw):
        self.app = app
        super().__init__(*a, **kw)

    def log_message(self, *a):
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
        if u.path in ("/", "/index.html"):
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif u.path == "/api/cells":
            self._json({"cells": cell_choices(self.app["spec"]), "dashboard": self.app["dashboard"],
                        "ollama": self.app["url"]})
        elif u.path == "/api/status":
            self._json(self.app["runs"].status())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/api/start":
            return self._json({"error": "not found"}, 404)
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            return self._json({"ok": False, "error": "start a run from the launcher page only"}, 403)
        try:
            n = int(self.headers.get("Content-Length", 0))
            form = json.loads(self.rfile.read(min(n, 10_000)) or b"{}")
            tag = "live-" + time.strftime("%m%d-%H%M%S")
            a = self.app
            cmd = build_command(form, a["spec"], a["spec_path"], a["results"], a["url"], tag)
            a["runs"].start(cmd, {"cell": f"{form['cell']}__{tag}", "seed": int(form["seed"])})
            self._json({"ok": True, **a["runs"].status()})
        except (ValueError, KeyError, RuntimeError) as e:
            self._json({"ok": False, "error": str(e)}, 400)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spec", default=str(ROOT / "experiments/hd_main.yaml"))
    ap.add_argument("--results", default="results_live")
    ap.add_argument("--ollama-url", default="http://127.0.0.1:11435")
    ap.add_argument("--dashboard", default="http://127.0.0.1:8790")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8791)
    a = ap.parse_args(argv)
    results = Path(a.results).expanduser().resolve()
    app = {"spec": load_spec(Path(a.spec)), "spec_path": Path(a.spec).resolve(), "results": str(results),
           "url": a.ollama_url, "dashboard": a.dashboard, "runs": Runs(results)}
    srv = ThreadingHTTPServer((a.host, a.port), partial(Handler, app=app))
    print(f"launcher on http://{a.host}:{a.port}  (results: {results})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
