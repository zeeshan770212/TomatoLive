"""With several API processes, one scrape must answer for all of them."""

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = """
import os, sys
from app.observability import HTTP_REQUESTS
from app.modules.tracking.stream import ACTIVE
from app.api.metrics import metrics
if sys.argv[1] == "serve":
    HTTP_REQUESTS.labels("GET", "/x", "200").inc(3)
    ACTIVE.inc(int(sys.argv[2]))
    if sys.argv[3] == "stay":
        print("up", flush=True)
        sys.stdin.read()
else:
    print(metrics().body.decode())
"""


def test_a_scrape_adds_up_all_processes_and_forgets_dead_streams(tmp_path: Path) -> None:
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}

    def start(*args: str) -> subprocess.Popen[str]:
        command = [sys.executable, "-c", SCRIPT, *args]
        return subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    alive = start("serve", "2", "stay")
    try:
        assert alive.stdout and alive.stdout.readline() == "up\n"
        crashed = start("serve", "5", "exit")
        crashed.communicate(timeout=20)
        body, _ = start("scrape").communicate(timeout=20)
    finally:
        alive.communicate("", timeout=20)

    assert 'http_requests_total{method="GET",route="/x",status="200"} 6.0' in body
    assert "tracking_sse_connections_active 2.0" in body  # not 7: the other process is gone
    assert "outbox_pending_events 0.0" in body
