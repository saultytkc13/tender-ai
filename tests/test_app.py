import html
import re
from types import SimpleNamespace

import pytest

import analyzer
import app as web

PROFILE = {"id": "p1", "domain": "IT", "company_name": "Acme", "pan_number": "ABCDE1234F"}


@pytest.fixture
def client(monkeypatch):
    web.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    web.limiter.reset()
    monkeypatch.setattr(web, "get_company_profile", lambda user_id: PROFILE)
    return web.app.test_client()


def login(client, user_id="u1"):
    with client.session_transaction() as session:
        session["user_id"] = user_id


def test_reset_link_is_emailed_and_never_shown_to_the_requester(client, monkeypatch):
    class Inline:  # run the background send straight away
        def __init__(self, target, args, daemon):
            self.start = lambda: target(*args)

    sent = []
    monkeypatch.setattr(web, "threading", SimpleNamespace(Thread=Inline))
    monkeypatch.setattr(web.mailer, "is_configured", lambda: True)
    monkeypatch.setattr(web.mailer, "send_email", lambda *args: sent.append(args))
    monkeypatch.setattr(web, "create_reset_token", lambda email: (email, "SECRET-TOKEN"))
    monkeypatch.setattr(web, "save_password_reset", lambda email, token: {"success": True})
    monkeypatch.setenv("APP_BASE_URL", "https://tenderai.example")

    response = client.post("/forgot-password", data={"email": "victim@example.com"},
                           headers={"Host": "evil.example"})

    assert "SECRET-TOKEN" not in response.get_data(as_text=True)
    with client.session_transaction(base_url="http://evil.example") as session:
        assert "SECRET-TOKEN" not in str(dict(session))
    assert sent[0][0] == "victim@example.com"
    assert "https://tenderai.example/reset-password/SECRET-TOKEN" in sent[0][2]


@pytest.mark.parametrize("target", ["//evil.example", "/\\evil.example", "https://evil.example"])
def test_next_parameter_cannot_leave_the_site(target):
    assert web.safe_next(target) is None


def test_upload_questions_and_report(client, monkeypatch):
    tenders, analyses = {}, []

    def save_tender(user_id, data):
        tenders[("t1", user_id)] = {"id": "t1", **data}
        return {"success": True, "tender_id": "t1"}

    def fake_ai(prompt, max_tokens):
        if '"questions"' in prompt:
            return {"questions": [{"question": "Do you hold ISO 9001?", "input_type": "yes_no"}]}
        assert "Q: Do you hold ISO 9001?\n  A: Yes" in prompt
        return {"eligibility_match": [{"criterion": "ISO 9001", "status": "PASS",
                                       "quote": "Bidders must hold ISO 9001"}]}

    monkeypatch.setattr(web, "save_tender", save_tender)
    monkeypatch.setattr(web, "get_tender", lambda tid, uid: tenders.get((tid, uid)))
    monkeypatch.setattr(web, "save_analysis",
                        lambda user_id, data, **kw: analyses.append(data) or {"analysis_id": "a1"})
    monkeypatch.setattr(analyzer, "call_ai_json", fake_ai)
    login(client)

    page = client.post("/analyze", data={
        "step": "upload", "pasted_tender_text": "Bidders must hold ISO 9001. " * 3}).get_data(as_text=True)
    form = {name: html.unescape(value) for name, value in
            re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', page)}
    form["answer_q1"] = "Yes"

    with client.session_transaction() as session:
        assert "ABCDE1234F" not in str(dict(session))  # no profile data in the cookie

    login(client, "someone-else")
    other = client.post("/analyze", data=form).get_data(as_text=True)
    assert "find that tender" in other and not analyses

    login(client)
    report = client.post("/analyze", data=form).get_data(as_text=True)
    assert "Analysis Complete" in report
    assert analyses[0]["bid_decision"]["decision"] == "Bid"
    assert analyses[0]["eligibility_match"][0]["citation"]["found"]


def test_history_prints_the_report_and_links_the_booking_page(client, monkeypatch):
    monkeypatch.setattr(web, "get_analysis_history", lambda user_id: [{"id": "a1"}])
    monkeypatch.setattr(web, "get_analysis", lambda aid, uid: {"id": aid, "full_report_json": {}})
    monkeypatch.setattr(web, "CALENDLY_URL", "https://calendly.example/expert")
    login(client)

    history = client.get("/history").get_data(as_text=True)
    assert 'href="/report/a1?print=1"' in history
    assert 'href="https://calendly.example/expert"' in history
    assert "window.print();" in client.get("/report/a1?print=1").get_data(as_text=True)
    assert "setTimeout(function () { window.print" not in client.get("/report/a1").get_data(as_text=True)


def test_health_checks_are_never_rate_limited(client):
    assert {client.get("/ping").status_code for _ in range(200)} == {200}
