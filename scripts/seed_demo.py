"""Seed a public demo: three accounts and one retro in each phase, written through the real API.

    DEMO_PASSWORD=... python scripts/seed_demo.py https://retro-room.fly.dev

Everything goes through HTTP and the WebSocket like a browser would (the op path, seq, op log and fan-out
included), never straight into the database. Every id is a uuid5 of a fixed name, so it is safe to run again:
a retro already at its target phase is left alone, and one from a run that died halfway resumes from the phase
it reached (creates are idempotent by their client ids, EDGE I2; vote retries by op_id, EDGE C5).
"""

import argparse
import asyncio
import json
import os
import sys
import uuid
from typing import Any

import httpx
import websockets

NS = uuid.UUID("6f1c2a4e-8b0d-4f5e-9a37-2d6c1b8e4f90")
USERS = ["demo_alex", "demo_sam", "demo_kai"]  # alex facilitates every board


def uid(*name: str) -> str:
    return str(uuid.uuid5(NS, ":".join(name)))


class Demo:
    def __init__(self, base: str, password: str) -> None:
        self.base = base.rstrip("/")
        self.password = password
        self.http: dict[str, httpx.AsyncClient] = {}
        self.ids: dict[str, str] = {}

    async def login_all(self) -> None:
        for name in USERS:
            c = httpx.AsyncClient(base_url=self.base, headers={"Origin": self.base}, timeout=20)
            r = await c.post("/api/auth/login", json={"login": name, "password": self.password})
            if r.status_code == 401:
                r = await c.post("/api/auth/signup", json={"username": name, "email": f"{name}@example.com",
                                                          "password": self.password})
            if r.status_code not in (200, 201):
                sys.exit(f"{name}: {r.status_code} {r.text}  (wrong DEMO_PASSWORD for an existing account?)")
            self.http[name] = c
            self.ids[name] = r.json()["id"]

    async def retro(self, key: str, title: str, template: str, carry_from: str | None = None) -> str:
        rid = uid("retro", key)
        body: dict[str, Any] = {"id": rid, "title": title, "template_id": template}
        if carry_from:
            body["carry_from"] = carry_from
        r = await self.http["demo_alex"].post("/api/retros", json=body)
        if r.status_code != 201:
            sys.exit(f"create {title}: {r.status_code} {r.text}")
        for name in USERS[1:]:
            await self.http["demo_alex"].post(f"/api/retros/{rid}/invites", json={"identifier": name})
        return rid

    async def socket(self, name: str, board: str) -> "Sock":
        ws_base = self.base.replace("http", "ws", 1)
        cookie = "; ".join(f"{k}={v}" for k, v in self.http[name].cookies.items())
        ws = await websockets.connect(f"{ws_base}/ws?board={board}",
                                      additional_headers={"Origin": self.base, "Cookie": cookie})
        snap = json.loads(await ws.recv())
        return Sock(ws, board, snap)

    async def close(self) -> None:
        for c in self.http.values():
            await c.aclose()


class Sock:
    def __init__(self, ws: Any, board: str, snapshot: dict) -> None:
        self.ws, self.board, self.snapshot = ws, board, snapshot

    async def op(self, step: str, type_: str, resuming: bool = False, **fields: Any) -> dict:
        """Send and wait for the reply. When resuming a half-seeded phase, refusals (already done) are expected."""
        op_id = uid(self.board, step)
        await self.ws.send(json.dumps({"type": type_, "op_id": op_id, **fields}))
        while True:
            frame = json.loads(await asyncio.wait_for(self.ws.recv(), 15))
            if frame.get("op_id") != op_id:
                continue
            if frame["type"] == "error" and not resuming:
                raise RuntimeError(f"{self.board} {step}: {frame}")
            return frame

    @property
    def phase(self) -> str:
        return self.snapshot["board"]["phase"]

    async def close(self) -> None:
        await self.ws.close()


PHASES = ["write", "group", "vote", "discuss", "closed"]

BOARDS: list[dict[str, Any]] = [
    {
        "key": "sprint-13", "title": "Sprint 13 retro", "template": "builtin:went-well", "until": "closed",
        "notes": {
            "went_well": [("demo_alex", "Release went out on Thursday with no rollback"),
                          ("demo_sam", "Pairing on the billing migration paid off"),
                          ("demo_kai", "New on-call runbook saved us twice")],
            "to_improve": [("demo_sam", "Flaky integration tests blocked merges for a day"),
                           ("demo_kai", "Flaky CI again"),
                           ("demo_alex", "Too many meetings mid-sprint")],
            "ideas": [("demo_kai", "No-meeting Wednesdays"), ("demo_sam", "Quarantine flaky tests automatically")],
        },
        "group": [("to_improve", 1, 0, "Flaky tests")],
        "actions": [("Quarantine flaky tests in CI", "demo_sam", False),
                    ("Trial no-meeting Wednesdays for two sprints", "demo_alex", False),
                    ("Write the release checklist", "demo_kai", True)],
    },
    {
        "key": "sprint-14", "title": "Sprint 14 retro", "template": "builtin:start-stop-continue",
        "until": "discuss", "carry_from": "sprint-13",
        "notes": {
            "start": [("demo_alex", "Demo work to the support team every Friday"),
                      ("demo_kai", "Writing ADRs for big decisions")],
            "stop": [("demo_sam", "Merging without a second review on Fridays"),
                     ("demo_kai", "Friday merges without review")],
            "continue": [("demo_sam", "No-meeting Wednesdays: focus time is real"),
                         ("demo_alex", "Small PRs")],
        },
        "group": [("stop", 1, 0, "Friday merges")],
        "actions": [("Add a Friday merge freeze after 3pm", "demo_kai", False)],
    },
    {
        "key": "platform-q4", "title": "Platform team: Q4 review", "template": "builtin:4ls", "until": "vote",
        "notes": {
            "liked": [("demo_kai", "Moving to managed Postgres"), ("demo_alex", "On-call load halved")],
            "learned": [("demo_sam", "LISTEN/NOTIFY is enough for our fan-out")],
            "lacked": [("demo_alex", "Load-test numbers before launch"), ("demo_sam", "Staging that matches prod")],
            "longed_for": [("demo_kai", "Preview environments per PR")],
        },
        "group": [],
        "actions": [],
    },
    {
        "key": "launch-postmortem", "title": "Launch post-mortem", "template": "builtin:mad-sad-glad",
        "until": "group",
        "notes": {
            "mad": [("demo_sam", "The status page said green during the outage"),
                    ("demo_kai", "Status page didn't update")],
            "sad": [("demo_alex", "We missed the launch blog post window")],
            "glad": [("demo_kai", "Rollback took four minutes"), ("demo_sam", "Support had answers ready")],
        },
        "group": [("mad", 1, 0, "Status page")],
        "actions": [],
    },
    {
        "key": "sprint-15", "title": "Sprint 15 retro (writing now)", "template": "builtin:went-well",
        "until": "write",
        "notes": {
            "went_well": [("demo_sam", "Merge freeze made Friday calm")],
            "to_improve": [("demo_kai", "ADRs are piling up unreviewed")],
            "ideas": [("demo_alex", "Rotate the facilitator each sprint")],
        },
        "group": [],
        "actions": [],
    },
]


async def seed_board(demo: Demo, spec: dict[str, Any], retro_ids: dict[str, str]) -> None:
    carry = retro_ids.get(spec.get("carry_from", ""))
    rid = await demo.retro(spec["key"], spec["title"], spec["template"], carry)
    retro_ids[spec["key"]] = rid
    socks = {n: await demo.socket(n, rid) for n in USERS}
    fac = socks["demo_alex"]
    now, target = PHASES.index(fac.phase), PHASES.index(spec["until"])
    try:
        if now >= target and spec["until"] != "write":
            print(f"  {spec['title']}: already {fac.phase}")
            return
        for p in range(now, target + 1):
            resuming = p == now  # this phase may be half done by an earlier run
            if p > now:
                await fac.op(f"phase:{PHASES[p]}", "phase.set", to=PHASES[p])
            await CONTENT[PHASES[p]](demo, spec, rid, socks, resuming)
    finally:
        for s in socks.values():
            await s.close()
    print(f"  {spec['title']}: {spec['until']}")


async def _write(demo: Demo, spec: dict, rid: str, socks: dict[str, Sock], resuming: bool) -> None:
    for col, notes in spec["notes"].items():
        for i, (author, text) in enumerate(notes):
            await socks[author].op(f"note:{col}:{i}", "note.create", resuming, note_id=uid(rid, "note", col, str(i)),
                                   column_key=col, text=text)


async def _group(demo: Demo, spec: dict, rid: str, socks: dict[str, Sock], resuming: bool) -> None:
    fac = socks["demo_alex"]
    for col, a, b, title in spec["group"]:
        gid = uid(rid, "group", col, str(a))
        await fac.op(f"group:{col}:{a}", "note.move", resuming, note_id=uid(rid, "note", col, str(a)),
                     column_key=col, onto_note_id=uid(rid, "note", col, str(b)), new_group_id=gid)
        await fac.op(f"group-title:{col}:{a}", "group.rename", resuming, group_id=gid, title=title)


async def _vote(demo: Demo, spec: dict, rid: str, socks: dict[str, Sock], resuming: bool) -> None:
    grouped = {(col, a) for col, a, _, _ in spec["group"]} | {(col, b) for col, _, b, _ in spec["group"]}
    targets = [uid(rid, "group", col, str(a)) for col, a, _, _ in spec["group"]]
    targets += [uid(rid, "note", col, str(i)) for col, notes in spec["notes"].items()
                for i in range(len(notes)) if (col, i) not in grouped]
    for n, name in enumerate(USERS):
        for k in range(3):  # a retried vote is absorbed by its op_id (EDGE C5)
            target = targets[(n + k * 2) % len(targets)]
            await socks[name].op(f"vote:{name}:{k}", "vote.add", resuming, target_id=target)


async def _discuss(demo: Demo, spec: dict, rid: str, socks: dict[str, Sock], resuming: bool) -> None:
    fac = socks["demo_alex"]
    for i, (text, owner, done) in enumerate(spec["actions"]):
        aid = uid(rid, "action", str(i))
        await fac.op(f"action:{i}", "action.create", resuming, action_id=aid, text=text, owner_id=demo.ids[owner])
        if done:
            await fac.op(f"action-done:{i}", "action.update", resuming, action_id=aid, done=True)


async def _closed(*_: Any) -> None:
    return None


CONTENT = {"write": _write, "group": _group, "vote": _vote, "discuss": _discuss, "closed": _closed}


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("base", nargs="?", default="http://127.0.0.1:5173", help="the app's public URL")
    args = ap.parse_args()
    password = os.environ.get("DEMO_PASSWORD")
    if not password or len(password) < 8:
        sys.exit("Set DEMO_PASSWORD (8+ characters). It's the password for demo_alex, demo_sam and demo_kai.")
    demo = Demo(args.base, password)
    try:
        await demo.login_all()
        retro_ids: dict[str, str] = {}
        for spec in BOARDS:
            await seed_board(demo, spec, retro_ids)
    finally:
        await demo.close()
    print(f"seeded {len(BOARDS)} retros for {', '.join(USERS)}")


if __name__ == "__main__":
    asyncio.run(main())
