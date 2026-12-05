"""Unit and integration tests for zero-plugin .ics timetable import."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.campus_presets import WUSHAN_PERIODS
from app.main import create_app
from app.timetable_ics import parse_ics_timetable
from tests.test_foundation import register_login


def _settings(**overrides):
    base = {
        "timezone": "Asia/Shanghai",
        "semester_name": "2026-2027学年第一学期",
        "week1_monday": "2026-09-07",
        "week_count": 16,
        "periods": WUSHAN_PERIODS,
    }
    base.update(overrides)
    return base


def test_parse_ics_odd_even_weeks_and_multi_period():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-CALNAME:2026秋华工课表
BEGIN:VEVENT
UID:odd-course@scut
SUMMARY:数据结构与算法
LOCATION:五山校区 34号楼201
DESCRIPTION:教师：张老师\\n备注：单周上机
DTSTART;TZID=Asia/Shanghai:20260907T080000
DTEND;TZID=Asia/Shanghai:20260907T094000
RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=4
END:VEVENT
BEGIN:VEVENT
UID:even-course@scut
SUMMARY:计算机网络实验
LOCATION:大学城校区 A3-302
DESCRIPTION:老师: 李老师
DTSTART;TZID=Asia/Shanghai:20260916T143000
DTEND;TZID=Asia/Shanghai:20260916T170500
RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=4
END:VEVENT
END:VCALENDAR
"""
    payload = parse_ics_timetable(ics.encode("utf-8"), _settings())
    assert payload["semester_label"] == "2026秋华工课表"
    assert len(payload["courses"]) == 2

    odd = next(c for c in payload["courses"] if c["name"] == "数据结构与算法")
    assert odd["weekday"] == 1
    assert odd["weeks"] == [1, 3, 5, 7]
    assert odd["periods"] == [1, 2]
    assert odd["campus"] == "五山"
    assert odd["teacher"] == "张老师"
    assert odd["location"] == "五山校区 34号楼201"

    even = next(c for c in payload["courses"] if c["name"] == "计算机网络实验")
    assert even["weekday"] == 3
    assert even["weeks"] == [2, 4, 6, 8]
    assert even["periods"] == [5, 6, 7]
    assert even["campus"] == "大学城"
    assert even["teacher"] == "李老师"


def test_parse_ics_timezone_conversion_utc_and_foreign_tzid():
    # 2026-09-07 00:00:00Z == 2026-09-07 08:00:00 Asia/Shanghai (periods 1-2)
    # 2026-09-07 22:00:00 America/New_York (EDT, UTC-4) == 2026-09-08 10:00:00 Asia/Shanghai (Tuesday periods 3-4)
    ics = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:utc-class
SUMMARY:高等数学
DTSTART:20260907T000000Z
DTEND:20260907T014000Z
RRULE:FREQ=WEEKLY;COUNT=2
END:VEVENT
BEGIN:VEVENT
UID:ny-class
SUMMARY:学术英语
DTSTART;TZID=America/New_York:20260907T220000
DURATION:PT1H40M
RRULE:FREQ=WEEKLY;COUNT=2
END:VEVENT
END:VCALENDAR
"""
    payload = parse_ics_timetable(ics.encode("utf-8"), _settings())
    by_name = {c["name"]: c for c in payload["courses"]}

    assert by_name["高等数学"]["weekday"] == 1
    assert by_name["高等数学"]["periods"] == [1, 2]
    assert by_name["高等数学"]["weeks"] == [1, 2]

    assert by_name["学术英语"]["weekday"] == 2
    assert by_name["学术英语"]["periods"] == [3, 4]
    assert by_name["学术英语"]["weeks"] == [1, 2]


def test_parse_ics_exdate_rdate_folded_lines_and_grouped_single_events():
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:folded-1\r\n"
        "SUMMARY:机器学习\r\n"
        " 基础导论\r\n"
        "DTSTART;TZID=China Standard Time:20260908T143000\r\n"
        "DTEND;TZID=China Standard Time:20260908T161000\r\n"
        "RRULE:FREQ=WEEKLY;COUNT=4\r\n"
        "EXDATE;TZID=Asia/Shanghai:20260915T143000\r\n"
        "RDATE;TZID=Asia/Shanghai:20261013T143000\r\n"
        "BEGIN:VALARM\r\n"
        "SUMMARY:提醒不应覆盖课程名\r\n"
        "TRIGGER:-PT15M\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:single-w1\r\n"
        "SUMMARY:离散数学\r\n"
        "LOCATION:B1-101\r\n"
        "DTSTART:20260910T080000\r\n"
        "DTEND:20260910T114000\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:single-w3\r\n"
        "SUMMARY:离散数学\r\n"
        "LOCATION:B1-101\r\n"
        "DTSTART:20260924T080000\r\n"
        "DTEND:20260924T114000\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    payload = parse_ics_timetable(ics.encode("utf-8"), _settings())
    by_name = {c["name"]: c for c in payload["courses"]}

    ml = by_name["机器学习基础导论"]
    assert ml["weekday"] == 2
    assert ml["periods"] == [5, 6]
    # Week 2 excluded via EXDATE, week 6 added via RDATE
    assert ml["weeks"] == [1, 3, 4, 6]

    dm = by_name["离散数学"]
    assert dm["weekday"] == 4
    assert dm["periods"] == [1, 2, 3, 4]
    assert dm["weeks"] == [1, 3]


def test_parse_ics_infers_week1_when_unset_and_rejects_invalid():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
SUMMARY:体育
DTSTART:20260909T100000
DTEND:20260909T114000
END:VEVENT
END:VCALENDAR
"""
    payload = parse_ics_timetable(ics.encode("utf-8"), _settings(week1_monday=None))
    assert payload["courses"][0]["weeks"] == [1]
    assert any("第一周周一" in w for w in payload["warnings"])

    try:
        parse_ics_timetable(b"not an ics file", _settings())
    except ValueError as exc:
        assert "iCalendar" in str(exc)
    else:
        raise AssertionError("Expected ValueError for non-ICS input")


def test_ics_import_endpoint_draft_preview_and_confirm(tmp_path):
    app = create_app(
        {
            "database_url": f"sqlite+aiosqlite:///{tmp_path}/test.db",
            "agent_db_path": str(tmp_path / "agent.db"),
            "upload_dir": str(tmp_path / "uploads"),
            "public_origin": "http://testserver",
            "secure_cookie": False,
            "app_mode": "shared",
        }
    )
    with TestClient(app) as client:
        headers = register_login(client)
        settings = client.get("/api/settings").json()
        settings["data"].update(
            {
                "semester_name": "2026-2027学年第一学期",
                "week1_monday": "2026-09-07",
                "week_count": 16,
                "campus_preset": "wushan",
                "periods": WUSHAN_PERIODS,
            }
        )
        assert (
            client.put(
                "/api/settings",
                json={"revision": settings["revision"], "data": settings["data"]},
                headers={**headers, "Idempotency-Key": "set-ics-settings"},
            ).status_code
            == 200
        )

        # Reject non-.ics extension
        bad = client.post(
            "/api/timetable-ics/import",
            files={"file": ("notes.txt", b"BEGIN:VCALENDAR", "text/plain")},
            headers={**headers, "Idempotency-Key": "ics-bad"},
        )
        assert bad.status_code == 422

        ics_bytes = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-CALNAME:2026秋课表
BEGIN:VEVENT
SUMMARY:操作系统
LOCATION:五山校区 34-301
DTSTART;TZID=Asia/Shanghai:20260907T080000
DTEND;TZID=Asia/Shanghai:20260907T094000
RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=3
END:VEVENT
END:VCALENDAR
""".encode("utf-8")

        res = client.post(
            "/api/timetable-ics/import",
            files={"file": ("scut.ics", ics_bytes, "text/calendar")},
            headers={**headers, "Idempotency-Key": "ics-ok"},
        )
        assert res.status_code == 200
        draft = res.json()
        assert draft["data"]["draft_kind"] == "timetable"
        assert draft["data"]["payload"]["courses"][0]["name"] == "操作系统"
        assert draft["data"]["payload"]["courses"][0]["weeks"] == [1, 3, 5]
        assert draft["data"]["payload"]["courses"][0]["periods"] == [1, 2]

        # Idempotent replay returns same draft
        replay = client.post(
            "/api/timetable-ics/import",
            files={"file": ("scut.ics", ics_bytes, "text/calendar")},
            headers={**headers, "Idempotency-Key": "ics-ok"},
        )
        assert replay.status_code == 200
        assert replay.json()["id"] == draft["id"]

        # Conflict preview + HITL confirm transaction
        preview = client.post(
            f"/api/drafts/{draft['id']}/conflict-preview",
            json={"revision": draft["revision"], "payload": draft["data"]["payload"]},
            headers=headers,
        )
        assert preview.status_code == 200
        token = preview.json()["conflict_token"]

        confirmed = client.post(
            f"/api/drafts/{draft['id']}/confirm",
            json={"revision": draft["revision"], "conflict_token": token},
            headers={**headers, "Idempotency-Key": "ics-confirm"},
        )
        assert confirmed.status_code == 200
        courses = client.get("/api/courses").json()
        assert len(courses) == 1
        assert courses[0]["data"]["name"] == "操作系统"
