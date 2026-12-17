#!/usr/bin/env python3
r"""Control a QEMU guest that runs guest-service.ps1.

The server keeps a job queue, serves a directory read-only to the guest and
accepts uploads from it, all on 127.0.0.1 (the guest reaches it as 10.0.2.2).

    vmctl.py serve --share DIR --inbox DIR [--port 8767] &
    vmctl.py ping
    vmctl.py run 'dir C:\lab'              # wait for the exit code
    vmctl.py start javaw.exe '<arguments>' # detached GUI process
    vmctl.py ps script.ps1                 # run a PowerShell script in the guest
    vmctl.py upload log.txt 'C:\lab\work\log.txt'
"""
import argparse
import json
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCK, CHANGED = threading.Lock(), threading.Condition()
QUEUE, RESULTS = {}, {}
STATE = {"polls": 0, "last_poll": 0.0}


class Handler(BaseHTTPRequestHandler):
    share = inbox = Path(".")

    def log_message(self, *_):
        return

    def send_body(self, code, body=b"", content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def parts(self):
        return urllib.parse.urlparse(self.path).path.strip("/").split("/"), urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    def do_GET(self):
        parts, query = self.parts()
        if parts == ["ping"]:
            return self.send_body(200, f"pong service-polls={STATE['polls']} last-poll={time.time() - STATE['last_poll']:.0f}s ago".encode(), "text/plain")
        if parts == ["job"]:
            STATE["polls"] += 1
            STATE["last_poll"] = time.time()
            channel = query.get("channel", ["main"])[0]
            with LOCK:
                queue = QUEUE.get(channel)
                job = queue.popleft() if queue else None
            return self.send_body(200, json.dumps(job).encode()) if job else self.send_body(204)
        if parts[:1] == ["result"]:
            with CHANGED:
                deadline = time.monotonic() + (float(query["wait"][0]) if "wait" in query else 0.0)
                while parts[1] not in RESULTS:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    CHANGED.wait(remaining)
                result = RESULTS.get(parts[1])
            return self.send_body(200, json.dumps(result).encode()) if result else self.send_body(204)
        if parts[:1] == ["files"]:
            target = (self.share / urllib.parse.unquote("/".join(parts[1:]))).resolve()
            if self.share not in target.parents or not target.is_file():
                return self.send_body(404)
            size = target.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with open(target, "rb") as source:
                while True:
                    block = source.read(1 << 20)
                    if not block:
                        break
                    self.wfile.write(block)
            return
        self.send_body(404)

    def do_POST(self):
        parts, query = self.parts()
        length = int(self.headers.get("Content-Length", 0))
        if parts == ["submit"]:
            job = json.loads(self.rfile.read(length))
            job.setdefault("id", uuid.uuid4().hex[:12])
            with LOCK:
                QUEUE.setdefault(job.get("channel", "main"), deque()).append(job)
            return self.send_body(200, json.dumps({"id": job["id"]}).encode())
        if parts == ["result"]:
            result = json.loads(self.rfile.read(length))
            with CHANGED:
                RESULTS[result.get("id")] = result
                CHANGED.notify_all()
            return self.send_body(200)
        if parts[:1] == ["upload"]:
            name = re.sub(r"[^A-Za-z0-9._-]", "_", query.get("name", ["upload.bin"])[0])
            self.inbox.mkdir(parents=True, exist_ok=True)
            remaining = length
            with open(self.inbox / name, "wb") as target:
                while remaining:
                    block = self.rfile.read(min(1 << 20, remaining))
                    if not block:
                        break
                    target.write(block)
                    remaining -= len(block)
            return self.send_body(200)
        self.send_body(404)


def call(base, path, data=None, timeout=60):
    request = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8767)
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--share", type=Path, required=True)
    serve.add_argument("--inbox", type=Path, required=True)
    for name in ("ping", "run", "start", "ps", "upload"):
        item = sub.add_parser(name)
        item.add_argument("--wait", type=float, default=3600)
        item.add_argument("--background", action="store_true", help="submit and print the job id")
        if name in ("run", "ps", "upload"):
            item.add_argument("arg", nargs="+" if name == "run" else 1)
        if name == "start":
            item.add_argument("exe")
            item.add_argument("arguments")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"

    if args.command == "serve":
        Handler.share, Handler.inbox = args.share.resolve(), args.inbox
        ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
        return 0
    if args.command == "ping":
        try:
            print(call(base, "/ping", timeout=5)[1].decode())
            return 0
        except OSError as error:
            sys.exit(f"server not reachable: {error}")

    job = {"id": uuid.uuid4().hex[:12]}
    if args.command == "run":
        job.update(type="cmd", cmd=" ".join(args.arg))
    elif args.command == "ps":
        job.update(type="ps", ps1=Path(args.arg[0]).read_text())
    elif args.command == "start":
        job.update(type="start", exe=args.exe, args=args.arguments)
    elif args.command == "upload":
        job.update(type="upload", name=Path(args.arg[0]).name, path=args.arg[0])
    call(base, "/submit", json.dumps(job).encode())
    if args.background:
        print(job["id"])
        return 0
    status, body = call(base, f"/result/{job['id']}?wait={args.wait}", timeout=args.wait + 30)
    if status != 200:
        sys.exit(f"no result within {args.wait:g} s (job {job['id']})")
    result = json.loads(body)
    sys.stdout.write(result.get("out") or "")
    if result.get("error"):
        sys.stdout.write(result["error"])
    print(f"[exit {result.get('exit')}]")
    return 0 if result.get("exit") in (0, None) and not result.get("error") else 1


if __name__ == "__main__":
    sys.exit(main())
