"""Single-page two-run comparison with the first divergence highlighted."""

from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .diff import first_divergence
from .store import CassetteStore, Event


def _describe(event: Event) -> str:
    if event.kind == "model":
        message = (event.response or {}).get("choices", [{}])[0].get("message", {})
        calls = message.get("tool_calls") or []
        if calls:
            call = calls[0]
            return f"model -> {call['function']['name']}({call['function'].get('arguments')})"
        return f"model -> {message.get('content') or ''}"
    return f"tool {event.request.get('tool')}({json.dumps(event.request.get('arguments'), sort_keys=True)})"


def render_comparison(store: CassetteStore, left_id: str, right_id: str) -> str:
    left = store.get_events(left_id)
    right = store.get_events(right_id)
    divergence = first_divergence(store, left_id, right_id)
    highlight = divergence["seq"] if divergence else -1
    rows = []
    for index in range(max(len(left), len(right))):
        a = _describe(left[index]) if index < len(left) else ""
        b = _describe(right[index]) if index < len(right) else ""
        css = ' class="divergence"' if index == highlight else ""
        rows.append(
            f"<tr{css}><td>{index}</td><td>{html.escape(a)}</td><td>{html.escape(b)}</td></tr>"
        )
    summary = (
        f"<p class='first'>First divergence at step {highlight}: {html.escape(divergence['description'])}</p>"
        if divergence
        else "<p class='same'>Runs are identical.</p>"
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Agent Replay: {html.escape(left_id)} vs {html.escape(right_id)}</title>
<style>
body {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin: 2rem; color: #1d1d1f; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border: 1px solid #d2d2d7; padding: .4rem .6rem; text-align: left; vertical-align: top; }}
th {{ background: #f5f5f7; }}
tr.divergence td {{ background: #ffe5e5; font-weight: 600; }}
.first {{ color: #b00020; }}
.same {{ color: #0a7d32; }}
</style>
</head>
<body>
<h1>Agent Replay</h1>
<p>left: {html.escape(left_id)} &nbsp; right: {html.escape(right_id)}</p>
{summary}
<table>
<thead><tr><th>step</th><th>left run</th><th>right run</th></tr></thead>
<tbody>
{''.join(rows)}
</tbody>
</table>
</body>
</html>"""


def make_web_handler(store: CassetteStore, default_left: str, default_right: str) -> type[BaseHTTPRequestHandler]:
    class WebHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path not in {"/", "/compare"}:
                self.send_response(404)
                self.end_headers()
                return
            query = parse_qs(parsed.query)
            left = (query.get("left") or [default_left])[0]
            right = (query.get("right") or [default_right])[0]
            body = render_comparison(store, left, right).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return WebHandler


def serve(store: CassetteStore, left: str, right: str, host: str = "127.0.0.1", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), make_web_handler(store, left, right))
    print(f"serving http://{host}:{port}/?left={left}&right={right}")
    server.serve_forever()
