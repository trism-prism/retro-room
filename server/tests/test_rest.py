"""REST: accounts, validation limits and invites (EDGE C11, V2, V3, F2, C10)."""

import uuid

import httpx

from .helpers import PASSWORD, User


async def _post(base: str, path: str, body: dict) -> httpx.Response:
    async with httpx.AsyncClient(base_url=f"http://{base}") as c:
        return await c.post(path, json=body)


async def test_duplicate_signup_is_409_case_insensitive(live_server):
    await User(live_server, "dana").signup()
    body = {"username": "DANA", "email": "x@example.com", "password": PASSWORD}
    r = await _post(live_server, "/api/auth/signup", body)
    assert r.status_code == 409 and "username" in r.json()["detail"]
    body = {"username": "dana2", "email": "DANA@EXAMPLE.COM", "password": PASSWORD}
    r = await _post(live_server, "/api/auth/signup", body)
    assert r.status_code == 409 and "email" in r.json()["detail"]


async def test_signup_limits_are_exact(live_server):
    def body(username: str = "okname", password: str = PASSWORD) -> dict:
        return {"username": username, "email": f"{uuid.uuid4().hex[:8]}@example.com", "password": password}

    assert (await _post(live_server, "/api/auth/signup", body("a" * 32))).status_code == 201
    assert (await _post(live_server, "/api/auth/signup", body("b" * 33))).status_code == 422
    assert (await _post(live_server, "/api/auth/signup", body("abc"))).status_code == 201
    assert (await _post(live_server, "/api/auth/signup", body("ab"))).status_code == 422
    assert (await _post(live_server, "/api/auth/signup", body("bad-name"))).status_code == 422
    assert (await _post(live_server, "/api/auth/signup", body("pw8", "x" * 8))).status_code == 201
    assert (await _post(live_server, "/api/auth/signup", body("pw7", "x" * 7))).status_code == 422
    assert (await _post(live_server, "/api/auth/signup", body("pw128", "x" * 128))).status_code == 201
    assert (await _post(live_server, "/api/auth/signup", body("pw129", "x" * 129))).status_code == 422


async def test_login_logout_me(live_server):
    u = await User(live_server, "erin").signup()
    assert (await u.http.get("/api/auth/me")).json()["username"] == "erin"
    assert (await u.http.post("/api/auth/logout")).status_code == 204
    u.http.cookies.clear()
    assert (await u.http.get("/api/auth/me")).status_code == 401
    r = await u.http.post("/api/auth/login", json={"login": "ERIN@example.com", "password": PASSWORD})
    assert r.status_code == 200
    r = await u.http.post("/api/auth/login", json={"login": "erin", "password": "wrong password"})
    assert r.status_code == 401
    await u.aclose()


async def test_retro_title_trimmed_and_limited(live_server):
    u = await User(live_server, "fred").signup()
    r = await u.http.post("/api/retros", json={"id": str(uuid.uuid4()), "title": "  " + "t" * 120 + "  "})
    assert r.status_code == 201 and r.json()["title"] == "t" * 120
    assert (await u.http.post("/api/retros", json={"id": str(uuid.uuid4()), "title": "t" * 121})).status_code == 422
    assert (await u.http.post("/api/retros", json={"id": str(uuid.uuid4()), "title": "   "})).status_code == 422
    # EDGE I2: a retried create with the same id returns the same retro, not a duplicate.
    rid = str(uuid.uuid4())
    a = await u.http.post("/api/retros", json={"id": rid, "title": "Once"})
    b = await u.http.post("/api/retros", json={"id": rid, "title": "Once"})
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    assert len((await u.http.get("/api/retros")).json()) == 2
    await u.aclose()


async def test_invites(team, live_server):
    board, (gina, hal) = await team.make("gina", "hal")
    r = await gina.invite(board, "HAL@example.com")
    assert r.status_code == 200 and r.json()["added"] is False  # already a member: no-op 200
    r = await gina.invite(board, "gina")
    assert r.status_code == 200 and r.json()["added"] is False  # yourself: no-op 200
    r = await gina.invite(board, "nobody")
    assert r.status_code == 404 and "nobody" in r.json()["detail"]
    outsider = await User(live_server, "ivan").signup()
    team.users.append(outsider)
    assert (await outsider.invite(board, "ivan")).status_code == 404  # non-members can't invite
    assert (await hal.http.get("/api/retros")).json()[0]["id"] == board
