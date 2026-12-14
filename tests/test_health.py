def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}

def test_ids_are_strictly_increasing():
    from drop.common.ids import new_id
    ids = [new_id() for _ in range(5000)]
    assert ids == sorted(ids) and len(set(ids)) == 5000 and all(len(i) == 26 for i in ids)

def test_prod_refuses_dev_auth():
    import pytest

    from drop.server.config import Settings
    with pytest.raises(ValueError, match="DROP_AUTH_MODE"):
        Settings.from_env({"DROP_ENV": "prod", "DROP_AUTH_MODE": "dev",
                           "DROP_DATA_DIR": "/tmp/x", "DROP_PUBLIC_ORIGIN": "https://d"})

def test_prod_requires_access_settings():
    import pytest

    from drop.server.config import Settings
    with pytest.raises(ValueError, match="DROP_ACCESS_AUD"):
        Settings.from_env({"DROP_ENV": "prod", "DROP_AUTH_MODE": "access",
                           "DROP_DATA_DIR": "/tmp/x", "DROP_PUBLIC_ORIGIN": "https://d",
                           "DROP_ACCESS_TEAM_DOMAIN": "t.cloudflareaccess.com",
                           "DROP_OWNER_EMAILS": "a@b.c"})
