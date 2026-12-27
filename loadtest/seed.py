"""Seed accounts, monitors, and heartbeat URLs for the k6 load tests.

Creates a fresh set of users through the public API (register -> session + CSRF
cookies), creates monitors for them, and writes a JSON data file consumed by the
k6 scripts. Everything is created through HTTP exactly as a real client would.

Usage (from the repository root):

    python loadtest/seed.py --base-url http://localhost:8000 \
        --k6-base-url http://host.docker.internal:8000 \
        --users 4 --monitors-per-user 100 \
        --write-users 4 \
        --out loadtest/data.json

The default per-user monitor cap (100) applies, so `users * monitors-per-user`
cannot exceed 100 per user. Each user gets a unique e-mail based on a timestamp.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import secrets
import string
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ALPHABET = string.ascii_lowercase + string.digits


def _suffix(length: int = 8) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


class ApiClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, method=method
        )
        if data is not None:
            request.add_header("Content-Type", "application/json")
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with self.opener.open(request, timeout=30) as response:
                body = response.read()
                return response.status, json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            body = exc.read()[:300]
            raise SystemExit(f"{method} {path} -> HTTP {exc.code}: {body!r}") from exc

    def cookie(self, name_suffix: str) -> str:
        for cookie in self.jar:
            if cookie.name.endswith(name_suffix):
                return cookie.value
        raise SystemExit(f"cookie ending with {name_suffix!r} was not set")

    def csrf_header(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.cookie("cronpulse_csrf")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument(
        "--k6-base-url",
        default="http://host.docker.internal:8000",
        help="Base URL rewritten into heartbeat URLs for k6 running in Docker",
    )
    parser.add_argument("--users", type=int, default=4)
    parser.add_argument("--monitors-per-user", type=int, default=100)
    parser.add_argument("--write-users", type=int, default=4)
    parser.add_argument("--out", default="loadtest/data.json")
    args = parser.parse_args()

    if not 1 <= args.monitors_per_user <= 100:
        parser.error("--monitors-per-user must be 1..100 (default per-user cap)")

    run_id = f"{datetime.now(UTC):%Y%m%d%H%M%S}-{_suffix(4)}"
    password = f"loadtest-{_suffix(24)}"
    heartbeat_urls: list[str] = []
    monitor_ids: list[str] = []
    read_user: dict[str, Any] | None = None
    write_users: list[dict[str, Any]] = []

    for index in range(args.users):
        client = ApiClient(args.base_url)
        email = f"load-{run_id}-{index}@example.com"
        client.request("POST", "/api/v1/auth/register", {"email": email, "password": password})
        user_monitors: list[str] = []
        for monitor_index in range(args.monitors_per_user):
            status, created = client.request(
                "POST",
                "/api/v1/monitors",
                {
                    "name": f"load-{run_id}-{index}-{monitor_index}",
                    "interval_seconds": 300,
                    "grace_seconds": 60,
                },
                headers=client.csrf_header(),
            )
            if status != 201:
                raise SystemExit(f"monitor create returned {status}: {created!r}")
            url = created["heartbeat_url"]
            if args.k6_base_url:
                url = f"{args.k6_base_url.rstrip('/')}/{url.split('/', 3)[3]}"
            heartbeat_urls.append(url)
            monitor_ids.append(str(created["id"]))
            user_monitors.append(str(created["id"]))
        if index == 0:
            read_user = {
                "email": email,
                "session_cookie": client.cookie("cronpulse_session"),
                "csrf_cookie": client.cookie("cronpulse_csrf"),
                "monitor_id": user_monitors[0],
            }
        print(f"seeded user {index + 1}/{args.users}: {len(user_monitors)} monitors")

    for index in range(args.write_users):
        client = ApiClient(args.base_url)
        email = f"load-write-{run_id}-{index}@example.com"
        client.request("POST", "/api/v1/auth/register", {"email": email, "password": password})
        write_users.append(
            {
                "email": email,
                "session_cookie": client.cookie("cronpulse_session"),
                "csrf_cookie": client.cookie("cronpulse_csrf"),
            }
        )

    data = {
        "generated_at": datetime.now(UTC).isoformat(),
        "run_id": run_id,
        "k6_base_url": args.k6_base_url.rstrip("/"),
        "password": password,
        "heartbeat_urls": heartbeat_urls,
        "monitor_ids": monitor_ids[:20],
        "read_user": read_user,
        "write_users": write_users,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(
        f"wrote {out_path}: {len(heartbeat_urls)} heartbeat URLs, "
        f"{len(write_users)} write users, run {run_id}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
