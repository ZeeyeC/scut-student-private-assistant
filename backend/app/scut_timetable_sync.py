"""SCUT timetable DOM extraction via the embedded right-pane WKWebView bridge.

Replaces the legacy WXT Chrome/Edge browser extension by executing the measured
SCUT undergraduate timetable list extractor through Task 3A's BrowserBridgeClient
(`open_url`, `get_cookies`, `eval_js`) and feeding the sanitized table fragment
into the existing `browser_imports.apply_import_capture` preview/HITL transaction.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException

from app import browser_imports, store
from app.browser_bridge import BrowserBridgeClient, BrowserBridgeError
from app.db import now


def build_scut_extract_script(adapter: dict[str, Any]) -> str:
    """Build a self-contained JS IIFE that extracts and sanitizes SCUT timetable HTML."""
    config_json = json.dumps(
        {
            "kind": adapter.get("kind", ""),
            "school_origin": adapter.get("school_origin", ""),
            "container_selector": adapter.get("container_selector", "#kblist_table"),
            "semester_selector": adapter.get(
                "semester_selector", "#kblist_table .timetable_title .pull-left"
            ),
            "route_pattern": adapter.get("route_pattern", ""),
        },
        ensure_ascii=False,
    )
    return f"""(() => {{
  const cfg = {config_json};
  const escapeHtml = (text) =>
    String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const sanitizeNode = (node) => {{
    const ALLOWED = new Set(["table", "thead", "tbody", "tfoot", "tr", "th", "td", "span", "br"]);
    const serialize = (el) => {{
      if (el.nodeType === 3) return escapeHtml(el.textContent || "");
      if (el.nodeType !== 1) return "";
      const tag = el.tagName.toLowerCase();
      if (!ALLOWED.has(tag)) return Array.from(el.childNodes).map(serialize).join("");
      let attrs = "";
      for (const attr of ["rowspan", "colspan"]) {{
        const val = el.getAttribute(attr);
        if (val && /^\\d+$/.test(val)) attrs += " " + attr + '="' + val + '"';
      }}
      if (tag === "br") return "<br>";
      return "<" + tag + attrs + ">" + Array.from(el.childNodes).map(serialize).join("") + "</" + tag + ">";
    }};
    return serialize(node);
  }};

  const origin = location.origin || "";
  if (cfg.school_origin && origin && origin !== cfg.school_origin) {{
    return {{
      ok: false,
      error_code: "wrong_origin",
      message: "当前页面不是华工教务系统，请先在右侧校园浏览器进入个人课表页。",
      current_url: location.href,
    }};
  }}

  if (cfg.kind === "scut-zf-list") {{
    const source = document.querySelector("#kblist_table");
    if (!source) {{
      return {{
        ok: false,
        error_code: "not_timetable",
        message: "尚未进入个人课表列表页；请在右侧校园浏览器进入「信息查询 → 学生课表查询」，选择学期并点击查询。",
        current_url: location.href,
      }};
    }}
    const semesterFromTitle = document.querySelector(cfg.semester_selector)?.textContent?.trim() || "";
    const yearOpt = document.querySelector("#xnm")?.selectedOptions?.[0]?.textContent?.trim() || "";
    const termOpt = document.querySelector("#xqm")?.selectedOptions?.[0]?.textContent?.trim() || "";
    const semesterLabel =
      semesterFromTitle ||
      (yearOpt && termOpt ? `${{yearOpt}}学年第${{termOpt}}学期` : "华工课表");

    const rowsHtml = [];
    let day = "";
    let periods = "";
    for (const row of source.querySelectorAll("tr")) {{
      const weekday = row.querySelector('td[id^="xq_rowspan_"]');
      if (weekday) {{
        day = weekday.id.slice("xq_rowspan_".length);
        periods = "";
      }}
      const period = row.querySelector('td[id^="jc_"]');
      if (period) {{
        const match = /^jc_([1-7])-(\\d+)-(\\d+)$/.exec(period.id);
        if (!match) {{
          return {{
            ok: false,
            error_code: "structure_changed",
            message: "节次标记结构变化，请改用 .ics 或课表截图导入。",
          }};
        }}
        day = match[1];
        periods = match[2] + "-" + match[3];
      }}
      for (const meeting of row.querySelectorAll(".timetable_con")) {{
        const title = meeting.querySelector('.title font[color="blue"]')?.textContent?.trim();
        if (!title) continue;
        if (!day || !periods) {{
          return {{
            ok: false,
            error_code: "structure_changed",
            message: "缺少星期或节次上下文，请确认已完整加载课表列表。",
          }};
        }}
        const fields = Array.from(meeting.querySelectorAll("p font")).map(
          (x) => x.textContent?.trim() ?? ""
        );
        const weeks = fields
          .find((x) => /^周数\\s*[:：]/.test(x))
          ?.replace(/^周数\\s*[:：]\\s*/, "");
        const place = fields
          .find((x) => /^校区\\s*[:：]/.test(x))
          ?.match(/^校区\\s*[:：]\\s*(.*?)\\s*上课地点\\s*[:：]\\s*(.*)$/);
        const teacher =
          fields
            .find((x) => /^教师\\s*[:：]/.test(x))
            ?.replace(/^教师\\s*[:：]\\s*/, "") ?? "";
        const classId =
          fields
            .find((x) => /^教学班\\s*[:：]/.test(x))
            ?.replace(/^教学班\\s*[:：]\\s*/, "") ?? "";
        if (!weeks) {{
          return {{
            ok: false,
            error_code: "structure_changed",
            message: "周次结构变化，请改用 .ics 或课表截图导入。",
          }};
        }}
        const cells = [
          title,
          day,
          weeks,
          periods,
          place?.[2] ?? "",
          teacher,
          place?.[1] ?? "",
          classId,
        ].map((v) => "<td>" + escapeHtml(v) + "</td>").join("");
        rowsHtml.push("<tr>" + cells + "</tr>");
      }}
    }}
    if (!rowsHtml.length) {{
      return {{
        ok: false,
        error_code: "no_courses",
        message: "当前页面没有已选课程，请确认已选择正确学期并点击「查询」。",
      }};
    }}
    if (rowsHtml.length > 2000) {{
      return {{
        ok: false,
        error_code: "too_large",
        message: "课表行数超过提取限制。",
      }};
    }}
    const fragment =
      "<table><thead><tr><th>课程</th><th>星期</th><th>周次</th><th>节次</th><th>地点</th><th>教师</th><th>校区</th><th>教学班</th></tr></thead><tbody>" +
      rowsHtml.join("") +
      "</tbody></table>";
    return {{
      ok: true,
      school_origin: origin || cfg.school_origin,
      semester_label: semesterLabel,
      fragments: [fragment],
    }};
  }}

  const selector = (cfg.container_selector || "").trim();
  if (!selector || ["body", "html", "*"].includes(selector)) {{
    return {{ ok: false, error_code: "invalid_selector", message: "课表容器配置无效。" }};
  }}
  const node = document.querySelector(selector);
  if (!node || node.tagName !== "TABLE" || node.querySelector("input,form")) {{
    return {{
      ok: false,
      error_code: "not_timetable",
      message: "课表尚未加载或容器未核验，请先在右侧校园浏览器进入课表页。",
    }};
  }}
  const semester = document.querySelector(cfg.semester_selector)?.textContent?.trim() || "华工课表";
  return {{
    ok: true,
    school_origin: origin || cfg.school_origin,
    semester_label: semester,
    fragments: [sanitizeNode(node)],
  }};
}})()"""


async def open_scut_in_campus_browser(
    db,
    owner: str,
    rid: str,
    config,
    bridge: BrowserBridgeClient | None,
) -> dict[str, Any]:
    if bridge is None:
        raise HTTPException(
            503, "校园浏览器桥接未启用，请使用桌面客户端或改用 .ics / 课表截图导入。"
        )
    session = await browser_imports.get_import(db, owner, rid)
    browser_imports.active(session)
    adapter = browser_imports.load_adapter(config)
    try:
        await bridge.open_url(adapter["entry_url"])
    except BrowserBridgeError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if session.data["status"] == "queued":
        session.data = {
            **session.data,
            "status": "waiting_login",
            "browser_opened_at": now().isoformat(),
            "error": None,
        }
        session.revision += 1
    return store.view(session)


async def sync_scut_from_campus_browser(
    db,
    owner: str,
    rid: str,
    config,
    bridge: BrowserBridgeClient | None,
) -> dict[str, Any]:
    if bridge is None:
        raise HTTPException(
            503, "校园浏览器桥接未启用，请使用桌面客户端或改用 .ics / 课表截图导入。"
        )
    session = await browser_imports.get_import(db, owner, rid)
    browser_imports.active(session)
    adapter = browser_imports.load_adapter(config)

    parsed_origin = urlparse(adapter["school_origin"])
    cookie_domain = parsed_origin.hostname or "scut.edu.cn"
    if cookie_domain.endswith(".scut.edu.cn"):
        cookie_domain = "scut.edu.cn"

    try:
        cookie_payload = await bridge.get_cookies(cookie_domain)
    except BrowserBridgeError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    cookies = cookie_payload.get("cookies") if isinstance(cookie_payload, dict) else None
    if not isinstance(cookies, list) or len(cookies) == 0:
        raise HTTPException(
            409,
            "尚未检测到华工登录态，请先在右侧校园浏览器完成统一身份认证并进入个人课表页。",
        )

    script = build_scut_extract_script(adapter)
    try:
        eval_payload = await bridge.eval_js(script)
    except BrowserBridgeError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    if not eval_payload.get("ok"):
        detail = eval_payload.get("error") or "校园浏览器页面脚本执行失败"
        raise HTTPException(502, f"课表提取失败：{detail}")

    extracted = eval_payload.get("result")
    if not isinstance(extracted, dict):
        raise HTTPException(422, "未能从当前页面读取到课表结构，请确认已进入个人课表页。")
    if not extracted.get("ok"):
        if session.data["status"] in ("queued", "waiting_login"):
            session.data = {
                **session.data,
                "status": "waiting_timetable",
                "error": None,
            }
            session.revision += 1
        raise HTTPException(
            409,
            str(
                extracted.get("message")
                or "尚未检测到课表内容，请在右侧校园浏览器选择学期并点击查询。"
            ),
        )

    session.data = {
        **session.data,
        "status": "extracting",
        "extracting_at": now().isoformat(),
        "error": None,
    }
    session.revision += 1

    capture = browser_imports.Capture(
        revision=session.revision,
        adapter_version=adapter["version"],
        school_origin=str(extracted.get("school_origin") or adapter["school_origin"]),
        semester_label=str(extracted.get("semester_label") or "华工课表").strip()[:200],
        fragments=list(extracted.get("fragments") or []),
    )
    try:
        return await browser_imports.apply_import_capture(
            db, owner, rid, capture, config
        )
    except HTTPException:
        # Keep the session alive in waiting_timetable so the student can adjust
        # the right pane and retry without restarting from scratch.
        session.data = {**session.data, "status": "waiting_timetable"}
        session.revision += 1
        raise
