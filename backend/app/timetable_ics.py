"""Zero-plugin .ics (RFC 5545) timetable parser and import router."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile

from app import imports, store
from app.campus_presets import WUSHAN_PERIODS
from app.contracts import ResourceView, Timetable

MAX_ICS_BYTES = 5 * 1024 * 1024
MAX_ICS_EVENTS = 2000
MAX_OCCURRENCES_PER_EVENT = 200

_WEEKDAY_MAP = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}

_WINDOWS_TZ_ALIASES = {
    "china standard time": "Asia/Shanghai",
    "beijing": "Asia/Shanghai",
    "asia/beijing": "Asia/Shanghai",
    "utc": "UTC",
    "gmt": "UTC",
    "etc/utc": "UTC",
    "etc/gmt": "UTC",
    "pacific standard time": "America/Los_Angeles",
    "eastern standard time": "America/New_York",
    "tokyo standard time": "Asia/Tokyo",
    "singapore standard time": "Asia/Singapore",
    "taipei standard time": "Asia/Taipei",
}

_OFFSET_TZ_RE = re.compile(r"^(?:UTC|GMT)?([+-])(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)
_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<weeks>\d+)W|(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_CAMPUS_PATTERNS = (
    ("五山校区", "五山"),
    ("五山", "五山"),
    ("大学城校区", "大学城"),
    ("大学城", "大学城"),
    ("国际校区", "国际"),
    ("广州国际校区", "国际"),
)


def _unfold_ics(text: str) -> list[str]:
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for raw in normalized.split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        elif raw != "":
            lines.append(raw)
    return lines


def _unescape_text(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _parse_content_line(line: str) -> tuple[str, dict[str, str], str] | None:
    in_quotes = False
    colon_idx = -1
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = idx
            break
    if colon_idx <= 0:
        return None
    left = line[:colon_idx]
    value = line[colon_idx + 1 :]
    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    for ch in left:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == ";" and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for param in parts[1:]:
        if "=" in param:
            k, v = param.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _resolve_tz(
    tzid: str | None,
    fallback_tz: ZoneInfo,
    vtimezones: dict[str, timezone],
) -> ZoneInfo | timezone:
    if not tzid:
        return fallback_tz
    cleaned = tzid.strip().strip('"')
    if cleaned in vtimezones:
        try:
            return ZoneInfo(cleaned)
        except (ZoneInfoNotFoundError, ValueError):
            return vtimezones[cleaned]
    alias = _WINDOWS_TZ_ALIASES.get(cleaned.lower())
    if alias:
        return ZoneInfo(alias)
    offset_match = _OFFSET_TZ_RE.match(cleaned)
    if offset_match:
        sign = 1 if offset_match.group(1) == "+" else -1
        hours = int(offset_match.group(2))
        minutes = int(offset_match.group(3) or "0")
        return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))
    try:
        return ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError):
        return fallback_tz


def _parse_tz_offset(raw: str) -> timezone | None:
    match = re.fullmatch(r"([+-])(\d{2})(\d{2})", raw.strip())
    if not match:
        return None
    sign = 1 if match.group(1) == "+" else -1
    return timezone(
        timedelta(hours=sign * int(match.group(2)), minutes=sign * int(match.group(3)))
    )


def _parse_ics_datetime(
    raw: str,
    params: dict[str, str],
    target_tz: ZoneInfo,
    vtimezones: dict[str, timezone],
) -> tuple[datetime | None, bool]:
    """Return (aware datetime in target_tz, is_date_only)."""
    value = raw.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
        return None, True
    match = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?", value)
    if not match:
        raise ValueError(f"无法解析日历时间：{value}")
    dt = datetime(
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        int(match.group(4)),
        int(match.group(5)),
        int(match.group(6)),
    )
    if match.group(7) == "Z":
        aware = dt.replace(tzinfo=timezone.utc)
    else:
        tz = _resolve_tz(params.get("TZID"), target_tz, vtimezones)
        aware = dt.replace(tzinfo=tz)
    return aware.astimezone(target_tz), False


def _parse_duration(raw: str) -> timedelta:
    match = _DURATION_RE.match(raw.strip())
    if not match:
        raise ValueError(f"无法解析持续时间：{raw}")
    sign = -1 if match.group("sign") == "-" else 1
    delta = timedelta(
        weeks=int(match.group("weeks") or 0),
        days=int(match.group("days") or 0),
        hours=int(match.group("hours") or 0),
        minutes=int(match.group("minutes") or 0),
        seconds=int(match.group("seconds") or 0),
    )
    if delta <= timedelta(0):
        raise ValueError("课程持续时间必须大于 0")
    return sign * delta


def _parse_rrule(raw: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for token in raw.strip().split(";"):
        if "=" in token:
            k, v = token.split("=", 1)
            result[k.strip().upper()] = v.strip().upper()
    return result


def _expand_event_starts(
    start: datetime,
    rrule_raw: str | None,
    rdates: list[datetime],
    exdates: list[datetime],
    target_tz: ZoneInfo,
    vtimezones: dict[str, timezone],
    max_date: date,
) -> list[datetime]:
    occurrences: list[datetime] = [start]
    if rrule_raw:
        rule = _parse_rrule(rrule_raw)
        freq = rule.get("FREQ", "")
        interval = max(1, int(rule.get("INTERVAL", "1")))
        count = int(rule["COUNT"]) if rule.get("COUNT", "").isdigit() else None
        until_dt: datetime | None = None
        if "UNTIL" in rule:
            until_raw = rule["UNTIL"]
            if re.fullmatch(r"\d{8}", until_raw):
                d = date(int(until_raw[:4]), int(until_raw[4:6]), int(until_raw[6:8]))
                until_dt = datetime.combine(d, time(23, 59, 59), tzinfo=target_tz)
            else:
                parsed_until, _ = _parse_ics_datetime(
                    until_raw, {}, target_tz, vtimezones
                )
                until_dt = parsed_until

        bound_dt = datetime.combine(max_date, time(23, 59, 59), tzinfo=target_tz)
        if until_dt is None or until_dt > bound_dt:
            effective_until = bound_dt
        else:
            effective_until = until_dt

        generated: list[datetime] = []
        if freq == "WEEKLY":
            byday_raw = rule.get("BYDAY")
            if byday_raw:
                target_days = sorted(
                    {
                        _WEEKDAY_MAP[d[-2:]]
                        for d in byday_raw.split(",")
                        if d[-2:] in _WEEKDAY_MAP
                    }
                )
            else:
                target_days = [start.weekday()]
            week_monday = start.date() - timedelta(days=start.weekday())
            step = 0
            while len(generated) < MAX_OCCURRENCES_PER_EVENT:
                current_monday = week_monday + timedelta(weeks=step * interval)
                if datetime.combine(current_monday, time.min, tzinfo=target_tz) > effective_until:
                    break
                for wd in target_days:
                    cand_date = current_monday + timedelta(days=wd)
                    cand_dt = datetime.combine(cand_date, start.timetz()).replace(
                        tzinfo=target_tz
                    )
                    if cand_dt < start:
                        continue
                    if cand_dt > effective_until:
                        continue
                    generated.append(cand_dt)
                    if count is not None and len(generated) >= count:
                        break
                if count is not None and len(generated) >= count:
                    break
                step += 1
        elif freq == "DAILY":
            step = 0
            while len(generated) < MAX_OCCURRENCES_PER_EVENT:
                cand_dt = start + timedelta(days=step * interval)
                if cand_dt > effective_until:
                    break
                generated.append(cand_dt)
                if count is not None and len(generated) >= count:
                    break
                step += 1
        if generated:
            occurrences = generated

    occurrences.extend(rdates)
    excluded_instants = {d.astimezone(timezone.utc) for d in exdates}
    excluded_dates = {d.date() for d in exdates}
    filtered: list[datetime] = []
    seen_instants: set[datetime] = set()
    for occ in sorted(occurrences):
        utc_key = occ.astimezone(timezone.utc)
        if utc_key in excluded_instants or occ.date() in excluded_dates:
            continue
        if utc_key not in seen_instants:
            seen_instants.add(utc_key)
            filtered.append(occ)
    return filtered


def _minutes_of_day(value: time) -> int:
    return value.hour * 60 + value.minute


def _map_time_to_periods(
    start_t: time,
    end_t: time,
    periods_map: dict[int, tuple[time, time]],
) -> tuple[list[int], bool]:
    """Map [start_t, end_t] to configured period numbers.

    Returns (sorted period numbers, approximate_fallback_used).
    """
    ev_start = _minutes_of_day(start_t)
    ev_end = _minutes_of_day(end_t)
    if ev_end <= ev_start:
        ev_end = ev_start + 45

    matched: list[int] = []
    for num, (p_start, p_end) in sorted(periods_map.items()):
        ps = _minutes_of_day(p_start)
        pe = _minutes_of_day(p_end)
        overlap = min(ev_end, pe) - max(ev_start, ps)
        period_len = max(1, pe - ps)
        if overlap >= min(15, max(5, int(period_len * 0.4))):
            matched.append(num)
    if matched:
        return matched, False

    nearest = min(
        periods_map.items(),
        key=lambda item: abs(_minutes_of_day(item[1][0]) - ev_start),
    )[0]
    return [nearest], True


def _extract_metadata(
    location_raw: str, description_raw: str
) -> tuple[str | None, str | None, str | None]:
    location = location_raw.strip() or None
    teacher: str | None = None
    campus: str | None = None

    if description_raw:
        t_match = re.search(
            r"(?:教师|老师|任课教师|Teacher)\s*[:：]\s*([^\n,;，；]+)",
            description_raw,
            re.IGNORECASE,
        )
        if t_match:
            teacher = t_match.group(1).strip() or None
        c_match = re.search(
            r"(?:校区|Campus)\s*[:：]\s*([^\n,;，；]+)",
            description_raw,
            re.IGNORECASE,
        )
        if c_match:
            campus = c_match.group(1).strip() or None

    if not campus and location:
        for token, canonical in _CAMPUS_PATTERNS:
            if token in location:
                campus = canonical
                break

    return location, teacher, campus


def parse_ics_timetable(
    raw_bytes: bytes,
    settings: dict[str, Any],
    *,
    filename: str = "timetable.ics",
) -> dict[str, Any]:
    """Parse an RFC 5545 .ics file into a validated Timetable draft payload."""
    if not raw_bytes:
        raise ValueError("上传的 .ics 文件为空")
    if len(raw_bytes) > MAX_ICS_BYTES:
        raise ValueError(".ics 文件超过 5 MiB 上限")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = raw_bytes.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ValueError("无法识别 .ics 文件编码，请使用 UTF-8 导出") from exc

    lines = _unfold_ics(text)
    if not any(line.upper() == "BEGIN:VCALENDAR" for line in lines):
        raise ValueError("文件不是有效的 iCalendar (.ics) 日历文件")

    target_tz = ZoneInfo(settings.get("timezone") or "Asia/Shanghai")
    week_count = int(settings.get("week_count") or 20)
    warnings: list[str] = []

    raw_periods = settings.get("periods") or {}
    if not raw_periods:
        raw_periods = WUSHAN_PERIODS
        warnings.append("设置中尚未配置节次时间，已暂按五山校区节次模板匹配，保存前请核对节次")
    periods_map: dict[int, tuple[time, time]] = {}
    for k, window in raw_periods.items():
        periods_map[int(k)] = (
            time.fromisoformat(window["start"]),
            time.fromisoformat(window["end"]),
        )

    # First pass: collect VTIMEZONE offsets, calendar name, and VEVENT records.
    vtimezones: dict[str, timezone] = {}
    calendar_name: str | None = None
    events: list[dict[str, Any]] = []
    stack: list[str] = []
    current_tzid: str | None = None
    current_event: dict[str, Any] | None = None

    for line in lines:
        parsed = _parse_content_line(line)
        if not parsed:
            continue
        name, params, value = parsed
        if name == "BEGIN":
            comp = value.strip().upper()
            stack.append(comp)
            if comp == "VTIMEZONE":
                current_tzid = None
            elif comp == "VEVENT":
                if len(events) >= MAX_ICS_EVENTS:
                    raise ValueError(f".ics 日历事件超过 {MAX_ICS_EVENTS} 条上限")
                current_event = {"rdates": [], "exdates": []}
            continue
        if name == "END":
            comp = value.strip().upper()
            if comp == "VEVENT" and current_event is not None:
                events.append(current_event)
                current_event = None
            if stack and stack[-1] == comp:
                stack.pop()
            continue

        top = stack[-1] if stack else ""
        if top == "VCALENDAR" and name in ("X-WR-CALNAME", "NAME") and not calendar_name:
            calendar_name = _unescape_text(value)
        elif "VTIMEZONE" in stack:
            if name == "TZID":
                current_tzid = value.strip().strip('"')
            elif name == "TZOFFSETTO" and current_tzid and current_tzid not in vtimezones:
                offset = _parse_tz_offset(value)
                if offset is not None:
                    vtimezones[current_tzid] = offset
        elif top == "VEVENT" and current_event is not None:
            if name in ("SUMMARY", "LOCATION", "DESCRIPTION", "UID", "RRULE", "DURATION"):
                current_event[name] = value
            elif name in ("DTSTART", "DTEND"):
                current_event[name] = (value, params)
            elif name in ("RDATE", "EXDATE"):
                target_list = current_event["rdates" if name == "RDATE" else "exdates"]
                for token in value.split(","):
                    token = token.strip()
                    if token:
                        target_list.append((token, params))

    if not events:
        raise ValueError(".ics 文件中未找到任何课程事件（VEVENT）")

    # Decode event start/end pairs first so we can infer week1_monday if unset.
    decoded_events: list[dict[str, Any]] = []
    skipped_all_day = 0
    for ev in events:
        summary = _unescape_text(ev.get("SUMMARY", ""))
        if not summary or "DTSTART" not in ev:
            continue
        start_val, start_params = ev["DTSTART"]
        start_dt, is_date_only = _parse_ics_datetime(
            start_val, start_params, target_tz, vtimezones
        )
        if is_date_only or start_dt is None:
            skipped_all_day += 1
            continue
        if "DTEND" in ev:
            end_val, end_params = ev["DTEND"]
            end_dt, end_is_date = _parse_ics_datetime(
                end_val, end_params, target_tz, vtimezones
            )
            if end_is_date or end_dt is None:
                end_dt = start_dt + timedelta(minutes=45)
        elif "DURATION" in ev:
            end_dt = start_dt + _parse_duration(ev["DURATION"])
        else:
            end_dt = start_dt + timedelta(minutes=45)
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(minutes=45)

        rdates: list[datetime] = []
        for rv, rp in ev["rdates"]:
            rd, is_d = _parse_ics_datetime(rv, rp, target_tz, vtimezones)
            if not is_d and rd is not None:
                rdates.append(rd)
        exdates: list[datetime] = []
        for xv, xp in ev["exdates"]:
            xd, is_d = _parse_ics_datetime(xv, xp, target_tz, vtimezones)
            if not is_d and xd is not None:
                exdates.append(xd)

        decoded_events.append(
            {
                "name": summary[:200],
                "start": start_dt,
                "end": end_dt,
                "rrule": ev.get("RRULE"),
                "rdates": rdates,
                "exdates": exdates,
                "location_raw": _unescape_text(ev.get("LOCATION", "")),
                "description_raw": _unescape_text(ev.get("DESCRIPTION", "")),
            }
        )

    if not decoded_events:
        raise ValueError(".ics 文件中没有包含具体上课时间的课程事件")
    if skipped_all_day:
        warnings.append(f"已忽略 {skipped_all_day} 条全天事件（无具体上课起止时间）")

    if settings.get("week1_monday"):
        anchor = date.fromisoformat(settings["week1_monday"])
    else:
        earliest_date = min(ev["start"].date() for ev in decoded_events)
        anchor = earliest_date - timedelta(days=earliest_date.weekday())
        warnings.append(
            f"设置中尚未填写学期第一周周一，已按最早课程所在周（{anchor.isoformat()}）估算周次，请核对"
        )

    max_term_date = anchor + timedelta(weeks=week_count, days=-1)

    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    approx_count = 0
    out_of_range_count = 0

    for ev in decoded_events:
        duration = ev["end"] - ev["start"]
        starts = _expand_event_starts(
            ev["start"],
            ev["rrule"],
            ev["rdates"],
            ev["exdates"],
            target_tz,
            vtimezones,
            max_term_date,
        )
        location, teacher, campus = _extract_metadata(
            ev["location_raw"], ev["description_raw"]
        )
        for occ_start in starts:
            occ_end = occ_start + duration
            week_num = ((occ_start.date() - anchor).days // 7) + 1
            if week_num < 1 or week_num > week_count:
                out_of_range_count += 1
                continue
            weekday = occ_start.weekday() + 1
            periods, used_approx = _map_time_to_periods(
                occ_start.timetz().replace(tzinfo=None),
                occ_end.timetz().replace(tzinfo=None),
                periods_map,
            )
            if used_approx:
                approx_count += 1
            key = (ev["name"], weekday, tuple(periods), location, teacher, campus)
            if key not in grouped:
                grouped[key] = {
                    "name": ev["name"],
                    "weekday": weekday,
                    "periods": periods,
                    "weeks": set(),
                    "location": location,
                    "teacher": teacher,
                    "campus": campus,
                }
            grouped[key]["weeks"].add(week_num)

    if not grouped:
        raise ValueError(
            "未匹配到当前学期周次范围内的课程，请先在设置中核对「第一周周一」和「学期周数」"
        )
    if out_of_range_count:
        warnings.append(
            f"有 {out_of_range_count} 次课程不在第 1–{week_count} 周范围内，已自动跳过"
        )
    if approx_count:
        warnings.append("部分课程时间与当前节次模板未完全对齐，已按最近节次匹配，请校对")

    courses: list[dict[str, Any]] = []
    for item in sorted(
        grouped.values(),
        key=lambda c: (c["weekday"], c["periods"][0], c["name"]),
    ):
        weeks_sorted = sorted(item["weeks"])
        course = {
            "name": item["name"],
            "weekday": item["weekday"],
            "weeks": weeks_sorted,
            "periods": item["periods"],
            "location": item["location"],
            "teacher": item["teacher"],
            "campus": item["campus"],
        }
        course["source_key"] = (
            "ics:"
            + store.digest(
                {
                    "name": course["name"],
                    "weekday": course["weekday"],
                    "periods": course["periods"],
                    "weeks": course["weeks"],
                    "location": course["location"],
                    "campus": course["campus"],
                }
            )[:20]
        )
        courses.append(course)

    semester_label = (
        calendar_name
        or settings.get("semester_name")
        or filename.rsplit(".", 1)[0]
        or "ICS 导入课表"
    )
    return Timetable.model_validate(
        {
            "courses": courses,
            "completeness": "partial",
            "semester_label": semester_label[:200],
            "warnings": warnings,
        }
    ).model_dump(mode="json")


def timetable_ics_router(get_db, current_user):
    router = APIRouter(prefix="/api/timetable-ics")

    @router.post("/import", response_model=ResourceView)
    async def import_ics(
        file: UploadFile = File(...),
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        filename = (file.filename or "timetable.ics").strip() or "timetable.ics"
        if not filename.lower().endswith(".ics"):
            raise HTTPException(422, "仅支持 .ics 格式的日历课表文件")
        raw = await file.read(MAX_ICS_BYTES + 1)
        if len(raw) > MAX_ICS_BYTES:
            raise HTTPException(413, ".ics 文件超过 5 MiB 上限")
        owner = str(user.id)
        settings = await store.settings(db, owner)
        try:
            payload = parse_ics_timetable(raw, settings.data, filename=filename)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        body_digest = {
            "filename": filename,
            "sha256": store.digest(raw.decode("utf-8", errors="replace")),
        }

        async def op():
            return await imports.create_draft(
                db,
                owner,
                "timetable",
                payload,
                {"ics_filename": filename, "verified_full": False},
            )

        return await store.mutate(db, owner, "timetable-ics-import", key, body_digest, op)

    return router
