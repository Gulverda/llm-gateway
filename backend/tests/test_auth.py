from app.core.security import hash_secret


async def test_v1_requires_a_key(client):
    r = await client.get("/v1/models")
    assert r.status_code == 401
    body = r.json()
    assert body["error"]["type"] == "authentication_error"
    assert body["error"]["code"] == "missing_api_key"


async def test_v1_rejects_unknown_key(client):
    r = await client.get("/v1/models", headers={"Authorization": "Bearer gw-nope"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_api_key"


async def test_v1_accepts_valid_key(client, api_key):
    r = await client.get("/v1/models", headers={"Authorization": f"Bearer {api_key}"})
    assert r.status_code == 200
    assert {m["id"] for m in r.json()["data"]} >= {"smart-chat", "fast-chat"}


async def test_admin_requires_admin_token(client, api_key):
    assert (await client.get("/admin/keys")).status_code == 401
    r = await client.get("/admin/keys", headers={"Authorization": f"Bearer {api_key}"})
    assert r.status_code == 401


async def test_key_lifecycle(client, admin_headers):
    r = await client.post("/admin/keys", json={"name": "ci"}, headers=admin_headers)
    assert r.status_code == 201
    created = r.json()
    secret = created["key"]
    assert secret.startswith("gw-") and created["prefix"] == secret[:10]

    # The secret is shown once: the list never contains it, nor its hash.
    listed = (await client.get("/admin/keys", headers=admin_headers)).json()["data"]
    entry = next(k for k in listed if k["id"] == created["id"])
    assert "key" not in entry
    assert secret not in str(listed) and hash_secret(secret) not in str(listed)
    assert entry["last_used_at"] is None

    auth = {"Authorization": f"Bearer {secret}"}
    assert (await client.get("/v1/models", headers=auth)).status_code == 200
    listed = (await client.get("/admin/keys", headers=admin_headers)).json()["data"]
    assert next(k for k in listed if k["id"] == created["id"])["last_used_at"] is not None

    r = await client.delete(f"/admin/keys/{created['id']}", headers=admin_headers)
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    assert (await client.get("/v1/models", headers=auth)).status_code == 401


async def test_revoke_unknown_key_is_404(client, admin_headers):
    r = await client.delete(
        "/admin/keys/00000000-0000-0000-0000-000000000000", headers=admin_headers
    )
    assert r.status_code == 404
    assert r.json()["error"]["type"] == "not_found_error"


async def test_create_key_validates_name(client, admin_headers):
    r = await client.post("/admin/keys", json={"name": ""}, headers=admin_headers)
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "name"
