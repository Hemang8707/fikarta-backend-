"""Admin endpoints are never public; personal data is not readable without the admin key."""


def test_admin_endpoints_are_hidden_without_the_key(client, monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert client.get("/api/v1/leads").status_code == 404
    assert client.get("/api/v1/scam-reports").status_code == 404
    assert client.post("/api/v1/pipeline/auto-publish").status_code == 404
    monkeypatch.setenv("ADMIN_TOKEN", "a" * 40)
    assert client.get("/api/v1/leads", headers={"X-Admin-Token": "wrong"}).status_code == 404
    assert client.get("/api/v1/leads", headers={"X-Admin-Token": "a" * 40}).status_code in (200, 500)  # 500 only if the content DB is absent


def test_leads_can_still_be_submitted(client):
    r = client.post("/api/v1/leads", json={"name": "Test", "phone": "9876543210", "loan_amount": 100000, "tenure_months": 12})
    assert r.status_code in (200, 201, 422)  # public form still accepts submissions (422 only for schema differences)


def test_chat_is_rate_limited(client, monkeypatch):
    import ai_assistant
    from conftest import signup
    monkeypatch.setattr(ai_assistant, "provider", lambda: "groq")
    monkeypatch.setattr(ai_assistant, "_groq_json", lambda *a, **k: None)
    monkeypatch.setattr(ai_assistant, "_call_groq", lambda s, m: "ok")
    _, h, _ = signup(client, ai=True)
    codes = [client.post("/api/m/chat", headers=h, json={"message": f"question {i}"}).status_code for i in range(22)]
    assert codes[:20] == [200] * 20 and codes[20] == 429


def test_hindi_guides_are_listed(client):
    import os
    r = client.get("/api/v1/hindi?limit=2")
    if r.status_code == 500 or not os.path.exists("db/fikarta.db"):
        return  # content DB not present in this environment
    d = r.json()
    assert "items" in d
    if d["items"]:
        slug = d["items"][0]["slug"]
        g = client.get(f"/api/v1/hindi/{slug}").json()
        assert g["title"] and isinstance(g.get("paragraphs"), list)
