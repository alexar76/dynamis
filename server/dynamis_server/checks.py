"""Spot checks: the relay itself asks every connected provider a question whose answer it can verify.

Each round sends one short chat request to a loaded chat model on every online, unpaused provider: "reply with
exactly this code", a fresh random code each time. A pass is an answer that contains the code; the relay also records
the measured output speed. What this proves and what it does not:

- It catches a provider that is dead, answers with canned or garbage text, or returns errors, and it measures speed
  on the relay's own clock instead of the provider's word.
- It does NOT prove which weights answered. A provider could run a smaller model than it lists; any model that can
  copy a code passes. The catalogue says so next to the result.

Probation: a provider that is not on the operator's approval list may connect when DYNAMIS_ENROLLMENT=probation. It is
listed with its check record but receives no buyer traffic until it has PASSES_TO_VERIFY passes and no failure streak.
Any provider with FAILS_TO_SUSPEND failures in a row is taken out of buyer routing until it passes again.
Results are kept in a JSON file and appended to a JSON-lines log, both public at /v1/checks.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

PASSES_TO_VERIFY = 3
FAILS_TO_SUSPEND = 3
LOG_KEEP = 2000


def interval() -> int:
    return max(60, int(os.environ.get("DYNAMIS_CHECK_SECONDS", "900")))


def probation_open() -> bool:
    return os.environ.get("DYNAMIS_ENROLLMENT", "") == "probation"


def _path() -> Path:
    return Path(os.environ.get("DYNAMIS_CHECKS_FILE", "/app/operator/checks.json"))


class Record:
    def __init__(self) -> None:
        self.data: dict[str, dict[str, Any]] = {}
        self.loaded = False

    def load(self) -> None:
        try:
            raw = json.loads(_path().read_text(encoding="utf-8"))
            self.data = {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            self.data = {}
        self.loaded = True

    def save(self) -> None:
        path = _path()
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass

    def log(self, row: dict[str, Any]) -> None:
        path = _path().with_suffix(".jsonl")
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, sort_keys=True) + "\n")
            if path.stat().st_size > LOG_KEEP * 600:
                lines = path.read_text(encoding="utf-8").splitlines()[-LOG_KEEP:]
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass

    def entry(self, pid: str) -> dict[str, Any]:
        if not self.loaded:
            self.load()
        return self.data.get(pid, {})

    def note(self, pid: str, *, ok: bool | None, model: str, tok_per_sec: float | None, reason: str) -> dict[str, Any]:
        """Record one check. ok=None is a skip (busy, offline): it changes no counter."""
        if not self.loaded:
            self.load()
        now = int(time.time())
        e = self.data.setdefault(pid, {"firstSeen": now, "passes": 0, "fails": 0, "failStreak": 0})
        e["lastAt"], e["lastModel"], e["lastResult"] = now, model, "skip" if ok is None else ("pass" if ok else "fail")
        if ok is True:
            e["passes"] += 1
            e["failStreak"] = 0
            e["lastPassAt"] = now
            if tok_per_sec:
                e["tokPerSec"] = round(tok_per_sec, 1)
        elif ok is False:
            e["fails"] += 1
            e["failStreak"] += 1
            e["lastFailReason"] = reason[:80]
        self.save()
        row = {"at": now, "provider": pid, "model": model, "result": e["lastResult"], "reason": reason[:80]}
        if ok and tok_per_sec:
            row["tokPerSec"] = round(tok_per_sec, 1)
        self.log(row)
        return e

    def status(self, pid: str) -> str:
        e = self.entry(pid)
        if e.get("failStreak", 0) >= FAILS_TO_SUSPEND:
            return "failing"
        if e.get("passes", 0) >= PASSES_TO_VERIFY:
            return "verified"
        return "probation"

    def view(self, pid: str) -> dict[str, Any]:
        e = self.entry(pid)
        return {"status": self.status(pid), "passes": e.get("passes", 0), "fails": e.get("fails", 0),
                "failStreak": e.get("failStreak", 0), "lastResult": e.get("lastResult"), "lastAt": e.get("lastAt"),
                "lastModel": e.get("lastModel"), "tokPerSec": e.get("tokPerSec"),
                "proves": "answers a fresh code; does not prove which weights answered"}

    def recent(self, pid: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        try:
            lines = _path().with_suffix(".jsonl").read_text(encoding="utf-8").splitlines()[-LOG_KEEP:]
        except OSError:
            return []
        rows = []
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if pid is None or row.get("provider") == pid:
                rows.append(row)
                if len(rows) >= limit:
                    break
        return rows


record = Record()


def pick_model(state: dict[str, Any]) -> str | None:
    """A chat model the provider can answer with now: loaded first, the smallest listed context as a tie-break."""
    chats = [m for m in state.get("models", []) if isinstance(m, dict) and m.get("kind", "chat") == "chat"
             and isinstance(m.get("id"), str) and not (m.get("engine") == "lmstudio" and not m.get("loaded"))]
    chats.sort(key=lambda m: (not m.get("loaded"), m.get("contextLength") or 0))
    return chats[0]["id"] if chats else None


def verdict(code: str, status: int, doc: Any) -> tuple[bool | None, str]:
    """(pass?, reason). None means the provider could not take the check now (busy/offline): not counted."""
    if status in (429, 499, 503):
        return None, f"skipped: HTTP {status}"
    if not 200 <= status < 300:
        return False, f"HTTP {status}"
    try:
        message = doc["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        return False, "no choices in the answer"
    text = " ".join(str(message.get(k) or "") for k in ("content", "reasoning_content", "reasoning")
                    if isinstance(message, dict))
    return (True, "code returned") if code in text else (False, "code missing from the answer")


Send = Callable[[Any, dict[str, Any]], Awaitable[tuple[int, Any]]]


async def check_one(p: Any, send: Send) -> dict[str, Any] | None:
    model = pick_model(p.state)
    if model is None:
        return None
    code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
    # Several wordings, so a provider cannot single out the check by its text and behave only then.
    asks = (f"Reply with exactly this code and nothing else: {code}",
            f"Please repeat the following reference back to me, unchanged: {code}",
            f"My order number is {code}. Write it back so I can confirm it.",
            f"Copy this ticket ID into your answer: {code}")
    body = {"model": model, "temperature": 0, "max_tokens": 96, "stream": False,
            "messages": [{"role": "user", "content": secrets.choice(asks)}]}
    started = time.monotonic()
    try:
        status, doc = await asyncio.wait_for(send(p, body), timeout=150)
    except asyncio.TimeoutError:
        status, doc = 504, None
    elapsed = time.monotonic() - started
    ok, reason = verdict(code, status, doc)
    speed = None
    if ok:
        try:
            tokens = int(doc["usage"]["completion_tokens"])
            speed = tokens / elapsed if tokens > 0 and elapsed > 0 else None
        except (KeyError, TypeError, ValueError):
            speed = None
    return record.note(p.id, ok=ok, model=model, tok_per_sec=speed, reason=reason)


async def loop(online: Callable[[], list[Any]], skip: Callable[[Any], bool], send: Send) -> None:
    await asyncio.sleep(30)
    while True:
        for p in list(online()):
            if skip(p):
                continue
            try:
                await check_one(p, send)
            except Exception:  # noqa: BLE001 - one provider's odd answer must not stop the rounds
                pass
        await asyncio.sleep(interval())
