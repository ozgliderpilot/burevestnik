from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from burevestnik.main import forecast_page_url, should_post_outlook
from burevestnik.models import ForecastDay, ForecastDayKind, forecast_day
from burevestnik.parse import extract

_TZ = ZoneInfo("Australia/Melbourne")
_FIXTURE = (Path(__file__).parent / "fixtures" / "meteoblue.html").read_text(encoding="utf-8")
_SOURCE = "https://example.com/week"


# Fixture confirms 2026-05-05 is a Tuesday → 05-04 Mon, 05-07 Thu, 05-05 Tue.


def test_should_post_outlook_true_monday_morning():
    assert should_post_outlook(datetime(2026, 5, 4, 4, 17, tzinfo=_TZ)) is True


def test_should_post_outlook_true_thursday_morning():
    assert should_post_outlook(datetime(2026, 5, 7, 4, 17, tzinfo=_TZ)) is True


def test_should_post_outlook_false_monday_after_cutoff():
    assert should_post_outlook(datetime(2026, 5, 4, 16, 0, tzinfo=_TZ)) is False


def test_should_post_outlook_false_thursday_after_cutoff():
    assert should_post_outlook(datetime(2026, 5, 7, 16, 0, tzinfo=_TZ)) is False


def test_should_post_outlook_false_other_weekday_morning():
    assert should_post_outlook(datetime(2026, 5, 5, 4, 17, tzinfo=_TZ)) is False  # Tue


def test_forecast_page_url_today_leaves_source_unmodified():
    day = ForecastDay.today(date(2026, 5, 10))
    assert forecast_page_url(_SOURCE, day) == _SOURCE


def test_forecast_page_url_tomorrow_appends_day_query():
    day = ForecastDay.tomorrow(date(2026, 5, 11))
    assert forecast_page_url(_SOURCE, day) == f"{_SOURCE}?day=2"


def test_forecast_page_url_tomorrow_uses_ampersand_when_query_exists():
    day = ForecastDay.tomorrow(date(2026, 5, 11))
    assert forecast_page_url(f"{_SOURCE}?x=1", day) == f"{_SOURCE}?x=1&day=2"


def test_page_url_and_extract_share_the_same_forecast_day():
    # The missing wiring test: URL shaping and extract receive one Forecast day.
    now = datetime(2026, 5, 10, 18, 0, tzinfo=_TZ)
    day = forecast_day(now)
    assert day.kind is ForecastDayKind.TOMORROW
    assert forecast_page_url(_SOURCE, day) == f"{_SOURCE}?day={day.page_index}"
    forecast = extract(_FIXTURE, day=day)
    assert forecast.day == day
    assert forecast.next_day_preview is None
    assert forecast.primary.label == "Tomorrow"


def test_post_outlook_parses_renders_and_sends(monkeypatch):
    from burevestnik import main, scrape, telegram

    captured = {}
    monkeypatch.setattr(scrape, "fetch_meteogram", lambda url: (_FIXTURE, b"jpeg-bytes"))

    def fake_send(token, chat_id, image, caption):
        captured.update(token=token, chat_id=chat_id, image=image, caption=caption)

    monkeypatch.setattr(telegram, "send_photo", fake_send)

    now = datetime(2026, 5, 7, 4, 17, tzinfo=_TZ)
    main._post_outlook("tok", "@chan", "https://example.com/week", now)

    assert captured["token"] == "tok"
    assert captured["chat_id"] == "@chan"
    assert captured["image"] == b"jpeg-bytes"
    # Caption is the rendered 5-day outlook for the fixture days.
    assert "⛅ Tue 15°/12° no rain ☀ 2h" in captured["caption"]
    assert "🌧 Thu 10°/8° ☔ 5–10mm ☀ 0h" in captured["caption"]
    assert '<a href="https://example.com/week">meteoblue</a>' in captured["caption"]


def test_handler_posts_daily_forecast(monkeypatch):
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.delenv("SSM_TELEGRAM_BOT_TOKEN_PARAM", raising=False)
    monkeypatch.delenv("SSM_TELEGRAM_CHAT_ID_PARAM", raising=False)

    requested_params = []

    def fake_fetch_ssm(names):
        requested_params.append(names)
        return {
            main.DEFAULT_SSM_TOKEN_PARAM: "ssm-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@ssm-chan",
        }

    monkeypatch.setattr(main, "_fetch_ssm_parameters", fake_fetch_ssm)
    monkeypatch.setattr(main, "should_post_outlook", lambda now: False)
    monkeypatch.setattr(scrape, "fetch", lambda url: (_FIXTURE, b"daily-jpeg"))

    sent = []
    monkeypatch.setattr(telegram, "send_photo", lambda *a, **k: sent.append(a))

    resp = main.handler({}, None)

    assert resp == {"statusCode": 200, "body": "ok"}
    assert requested_params == [
        [main.DEFAULT_SSM_TOKEN_PARAM, main.DEFAULT_SSM_CHAT_ID_PARAM]
    ]
    assert len(sent) == 1
    assert sent[0][:3] == ("ssm-tok", "@ssm-chan", b"daily-jpeg")


def test_handler_posts_outlook_before_daily_forecast(monkeypatch):
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.setattr(
        main,
        "_fetch_ssm_parameters",
        lambda names: {
            main.DEFAULT_SSM_TOKEN_PARAM: "ssm-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@ssm-chan",
        },
    )
    monkeypatch.setattr(main, "should_post_outlook", lambda now: True)
    monkeypatch.setattr(
        scrape, "fetch_meteogram", lambda url: (_FIXTURE, b"outlook-jpeg")
    )
    monkeypatch.setattr(scrape, "fetch", lambda url: (_FIXTURE, b"daily-jpeg"))

    sent = []
    monkeypatch.setattr(telegram, "send_photo", lambda *a, **k: sent.append(a))

    resp = main.handler({}, None)

    assert resp == {"statusCode": 200, "body": "ok"}
    assert len(sent) == 2
    assert sent[0][:3] == ("ssm-tok", "@ssm-chan", b"outlook-jpeg")
    assert sent[1][:3] == ("ssm-tok", "@ssm-chan", b"daily-jpeg")


def test_handler_continues_to_daily_when_outlook_fails(monkeypatch):
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.setattr(
        main,
        "_fetch_ssm_parameters",
        lambda names: {
            main.DEFAULT_SSM_TOKEN_PARAM: "ssm-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@ssm-chan",
        },
    )
    monkeypatch.setattr(main, "should_post_outlook", lambda now: True)

    def boom(url):
        raise RuntimeError("meteogram boom")

    monkeypatch.setattr(scrape, "fetch_meteogram", boom)
    monkeypatch.setattr(scrape, "fetch", lambda url: (_FIXTURE, b"daily-jpeg"))

    sent = []
    monkeypatch.setattr(telegram, "send_photo", lambda *a, **k: sent.append(a))

    resp = main.handler({}, None)

    assert resp == {"statusCode": 200, "body": "ok"}
    assert len(sent) == 1
    assert sent[0][:3] == ("ssm-tok", "@ssm-chan", b"daily-jpeg")


def test_handler_caches_secrets_across_warm_invocations(monkeypatch):
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)

    ssm_calls = 0

    def fake_fetch_ssm(names):
        nonlocal ssm_calls
        ssm_calls += 1
        return {
            main.DEFAULT_SSM_TOKEN_PARAM: "cached-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@cached-chan",
        }

    monkeypatch.setattr(main, "_fetch_ssm_parameters", fake_fetch_ssm)
    monkeypatch.setattr(main, "should_post_outlook", lambda now: False)
    monkeypatch.setattr(scrape, "fetch", lambda url: (_FIXTURE, b"daily-jpeg"))

    sent = []
    monkeypatch.setattr(telegram, "send_photo", lambda *a, **k: sent.append(a))

    assert main.handler({}, None) == {"statusCode": 200, "body": "ok"}
    assert main.handler({}, None) == {"statusCode": 200, "body": "ok"}

    assert ssm_calls == 1
    assert len(sent) == 2
    assert sent[0][:2] == ("cached-tok", "@cached-chan")
    assert sent[1][:2] == ("cached-tok", "@cached-chan")


def test_handler_uses_custom_ssm_param_env_vars(monkeypatch):
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.setenv("SSM_TELEGRAM_BOT_TOKEN_PARAM", "/custom/token")
    monkeypatch.setenv("SSM_TELEGRAM_CHAT_ID_PARAM", "/custom/chat-id")

    seen = []

    def fake_fetch_ssm(names):
        seen.append(names)
        return {"/custom/token": "custom-tok", "/custom/chat-id": "@custom-chan"}

    monkeypatch.setattr(main, "_fetch_ssm_parameters", fake_fetch_ssm)
    monkeypatch.setattr(main, "should_post_outlook", lambda now: False)
    monkeypatch.setattr(scrape, "fetch", lambda url: (_FIXTURE, b"daily-jpeg"))

    sent = []
    monkeypatch.setattr(telegram, "send_photo", lambda *a, **k: sent.append(a))

    assert main.handler({}, None) == {"statusCode": 200, "body": "ok"}
    assert seen == [["/custom/token", "/custom/chat-id"]]
    assert sent[0][:2] == ("custom-tok", "@custom-chan")


def test_handler_raises_when_ssm_param_missing_or_empty(monkeypatch):
    import pytest
    from burevestnik import main

    cases = [
        ({main.DEFAULT_SSM_TOKEN_PARAM: "tok"}, main.DEFAULT_SSM_CHAT_ID_PARAM),
        ({main.DEFAULT_SSM_CHAT_ID_PARAM: "@chan"}, main.DEFAULT_SSM_TOKEN_PARAM),
        (
            {
                main.DEFAULT_SSM_TOKEN_PARAM: "",
                main.DEFAULT_SSM_CHAT_ID_PARAM: "@chan",
            },
            main.DEFAULT_SSM_TOKEN_PARAM,
        ),
        (
            {
                main.DEFAULT_SSM_TOKEN_PARAM: "tok",
                main.DEFAULT_SSM_CHAT_ID_PARAM: "",
            },
            main.DEFAULT_SSM_CHAT_ID_PARAM,
        ),
    ]

    for returned_params, expected_missing in cases:
        monkeypatch.setattr(main, "_SECRET_CACHE", None)
        monkeypatch.setattr(
            main, "_fetch_ssm_parameters", lambda names, p=returned_params: p
        )
        with pytest.raises(RuntimeError, match=expected_missing):
            main.handler({}, None)
        assert main._SECRET_CACHE is None


def test_handler_force_outlook_dry_run_skips_telegram_and_returns_artifacts(
    monkeypatch,
):
    import base64
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.setattr(
        main,
        "_fetch_ssm_parameters",
        lambda names: {
            main.DEFAULT_SSM_TOKEN_PARAM: "ssm-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@ssm-chan",
        },
    )
    monkeypatch.setattr(main, "should_post_outlook", lambda now: False)
    monkeypatch.setattr(
        scrape, "fetch_meteogram", lambda url: (_FIXTURE, b"outlook-jpeg")
    )
    monkeypatch.setattr(scrape, "fetch", lambda url: (_FIXTURE, b"daily-jpeg"))

    def should_not_send(*args, **kwargs):
        raise AssertionError("telegram.send_photo must not run in dry_run")

    monkeypatch.setattr(telegram, "send_photo", should_not_send)

    resp = main.handler({"force_outlook": True, "dry_run": True}, None)

    assert resp["statusCode"] == 200
    assert resp["body"] == "dry-run"
    assert base64.b64decode(resp["outlook_jpeg_b64"]) == b"outlook-jpeg"
    assert base64.b64decode(resp["forecast_jpeg_b64"]) == b"daily-jpeg"
    assert "Tue 15°/12°" in resp["outlook_caption"]
    assert "Updated" in resp["forecast_caption"]
    assert "outlook_error" not in resp


def test_handler_dry_run_records_outlook_error_while_continuing_to_daily(monkeypatch):
    import base64
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.setattr(
        main,
        "_fetch_ssm_parameters",
        lambda names: {
            main.DEFAULT_SSM_TOKEN_PARAM: "ssm-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@ssm-chan",
        },
    )
    monkeypatch.setattr(main, "should_post_outlook", lambda now: False)

    def boom(url):
        raise RuntimeError("highcharts failed")

    monkeypatch.setattr(scrape, "fetch_meteogram", boom)
    monkeypatch.setattr(scrape, "fetch", lambda url: (_FIXTURE, b"daily-jpeg"))
    monkeypatch.setattr(
        telegram,
        "send_photo",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no send in dry_run")),
    )

    resp = main.handler({"force_outlook": True, "dry_run": True}, None)

    assert resp["statusCode"] == 200
    assert resp["body"] == "dry-run"
    assert "highcharts failed" in resp["outlook_error"]
    assert base64.b64decode(resp["forecast_jpeg_b64"]) == b"daily-jpeg"


def test_handler_posts_forecast_when_first_scrape_fails_and_retry_succeeds(
    monkeypatch,
):
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.setattr(
        main,
        "_fetch_ssm_parameters",
        lambda names: {
            main.DEFAULT_SSM_TOKEN_PARAM: "ssm-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@ssm-chan",
        },
    )
    monkeypatch.setattr(main, "should_post_outlook", lambda now: False)

    attempts = {"n": 0}

    def flaky_fetch(url):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise TimeoutError("hourly table missing")
        return _FIXTURE, b"retry-jpeg"

    monkeypatch.setattr(scrape, "fetch", flaky_fetch)

    sent = []
    monkeypatch.setattr(telegram, "send_photo", lambda *a, **k: sent.append(a))

    resp = main.handler({}, None)

    assert resp == {"statusCode": 200, "body": "ok"}
    assert len(sent) == 1
    assert sent[0][:3] == ("ssm-tok", "@ssm-chan", b"retry-jpeg")


def test_handler_raises_when_scrape_fetch_fails_twice(monkeypatch):
    import pytest
    from burevestnik import main, scrape, telegram

    monkeypatch.setattr(main, "_SECRET_CACHE", None)
    monkeypatch.setattr(
        main,
        "_fetch_ssm_parameters",
        lambda names: {
            main.DEFAULT_SSM_TOKEN_PARAM: "ssm-tok",
            main.DEFAULT_SSM_CHAT_ID_PARAM: "@ssm-chan",
        },
    )
    monkeypatch.setattr(main, "should_post_outlook", lambda now: False)

    def always_fail(url):
        raise TimeoutError("hourly table missing")

    monkeypatch.setattr(scrape, "fetch", always_fail)

    sent = []
    monkeypatch.setattr(telegram, "send_photo", lambda *a, **k: sent.append(a))

    with pytest.raises(TimeoutError, match="hourly table missing"):
        main.handler({}, None)

    assert sent == []


