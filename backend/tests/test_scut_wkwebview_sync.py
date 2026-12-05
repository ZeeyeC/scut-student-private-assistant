"""Tests for right-pane WKWebView SCUT timetable DOM extraction and sync."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from lxml import html as lxml_html

from app.browser_bridge import BrowserBridgeClient
from app.browser_imports import parse_capture
from app.campus_presets import WUSHAN_PERIODS
from app.main import create_app
from app.scut_timetable_sync import build_scut_extract_script
from tests.test_foundation import register_login

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_SCUT_ADAPTER = json.loads(
    (REPO_ROOT / "config" / "scut-undergraduate-2026-10-14.json").read_text(
        encoding="utf-8"
    )
)

SAMPLE_SCUT_LIST_HTML = """<!doctype html>
<html>
<body>
  <select id="xnm"><option selected>2026-2027</option></select>
  <select id="xqm"><option selected>1</option></select>
  <table id="kblist_table">
    <thead class="timetable_title">
      <tr><th colspan="2"><div class="pull-left">2026-2027学年第1学期</div></th></tr>
    </thead>
    <tbody>
      <tr>
        <td id="xq_rowspan_1" rowspan="2">星期一</td>
        <td id="jc_1-1-2">1-2节</td>
        <td>
          <div class="timetable_con">
            <span class="title"><font color="blue">数据结构&lt;核心&gt;</font></span>
            <p><font>周数：1-8周(单)</font></p>
            <p><font>校区：五山校区 上课地点：34号楼201</font></p>
            <p><font>教师：王老师</font></p>
            <p><font>教学班：CS-2026-01</font></p>
          </div>
          <div class="timetable_con">
            <span class="title"><font color="red">待抽签选修课</font></span>
            <p><font>周数：1-16周</font></p>
          </div>
        </td>
      </tr>
      <tr>
        <td id="jc_1-5-7">5-7节</td>
        <td>
          <div class="timetable_con">
            <span class="title"><font color="blue">操作系统实验</font></span>
            <p><font>周数：2-8周(双)</font></p>
            <p><font>校区：大学城校区 上课地点：B3-213</font></p>
            <p><font>教师：陈老师</font></p>
            <p><font>教学班：OS-2026-02</font></p>
          </div>
        </td>
      </tr>
    </tbody>
  </table>
</body>
</html>
"""


def _serialize_dom(el) -> dict:
    children = []
    if el.text:
        children.append({"nodeType": 3, "text": el.text})
    for child in el:
        if isinstance(child.tag, str):
            children.append(_serialize_dom(child))
        if child.tail:
            children.append({"nodeType": 3, "text": child.tail})
    return {
        "nodeType": 1,
        "tagName": el.tag.upper(),
        "attrs": {k.lower(): str(v) for k, v in el.attrib.items()},
        "children": children,
    }


def _run_extract_in_jsdom(html_source: str, url: str) -> dict:
    """Execute the actual generated WKWebView JS extractor against HTML via Node (zero npm deps)."""
    script = build_scut_extract_script(REAL_SCUT_ADAPTER)
    tree = _serialize_dom(lxml_html.fromstring(html_source))
    node_code = r"""
const input = JSON.parse(process.argv[1]);
const u = new URL(input.url);

function wrap(raw) {
  if (raw.nodeType === 3) {
    return { nodeType: 3, textContent: raw.text };
  }
  const node = {
    nodeType: 1,
    tagName: raw.tagName,
    attrs: raw.attrs || {},
    id: (raw.attrs && raw.attrs.id) || "",
    childNodes: [],
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name.toLowerCase()) ? this.attrs[name.toLowerCase()] : null; },
    get textContent() { return this.childNodes.map((c) => c.textContent || "").join(""); },
    get selectedOptions() {
      return this.querySelectorAll("option").filter((o) => o.getAttribute("selected") !== null);
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const parts = sel.split(",").map((s) => s.trim()).filter(Boolean);
      const out = [];
      const visit = (n) => {
        for (const c of n.childNodes) {
          if (c.nodeType !== 1) continue;
          if (parts.some((p) => matchesChain(c, p, n))) out.push(c);
          visit(c);
        }
      };
      visit(this);
      return out;
    },
  };
  node.childNodes = (raw.children || []).map((c) => {
    const wrapped = wrap(c);
    wrapped.parentNode = node;
    return wrapped;
  });
  return node;
}

function matchesSimple(el, sel) {
  let rest = sel;
  const tagMatch = /^[a-z0-9]+/i.exec(rest);
  if (tagMatch) {
    if (el.tagName !== tagMatch[0].toUpperCase()) return false;
    rest = rest.slice(tagMatch[0].length);
  }
  const idMatches = [...rest.matchAll(/#([a-z0-9_-]+)/gi)];
  for (const m of idMatches) if (el.id !== m[1]) return false;
  const clsMatches = [...rest.matchAll(/\.([a-z0-9_-]+)/gi)];
  const clsSet = new Set((el.getAttribute("class") || "").split(/\s+/).filter(Boolean));
  for (const m of clsMatches) if (!clsSet.has(m[1])) return false;
  const attrMatches = [...rest.matchAll(/\[([a-z0-9_-]+)(\^)?="([^"]*)"\]/gi)];
  for (const m of attrMatches) {
    const val = el.getAttribute(m[1]);
    if (val === null) return false;
    if (m[2] === "^") { if (!val.startsWith(m[3])) return false; }
    else if (val !== m[3]) return false;
  }
  return true;
}

function matchesChain(el, chain) {
  const tokens = chain.trim().split(/\s+/);
  if (!matchesSimple(el, tokens[tokens.length - 1])) return false;
  let cur = el.parentNode;
  for (let i = tokens.length - 2; i >= 0; i--) {
    let found = false;
    while (cur && cur.nodeType === 1) {
      if (matchesSimple(cur, tokens[i])) { found = true; cur = cur.parentNode; break; }
      cur = cur.parentNode;
    }
    if (!found) return false;
  }
  return true;
}

const document = wrap(input.tree);
const location = { href: u.href, origin: u.origin, pathname: u.pathname };
const fn = new Function("document", "location", "return " + input.script);
process.stdout.write(JSON.stringify(fn(document, location)));
"""
    payload = json.dumps({"tree": tree, "url": url, "script": script})
    proc = subprocess.run(
        ["node", "-e", node_code, payload],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_scut_extract_script_parses_simulated_jw_html():
    extracted = _run_extract_in_jsdom(
        SAMPLE_SCUT_LIST_HTML,
        "http://xsjw2018.jw.scut.edu.cn/jwglxt/kbcx/xskbcx_cxXskbcxIndex.html?gnmkdm=N2151&layout=default",
    )
    assert extracted["ok"] is True
    assert extracted["school_origin"] == "http://xsjw2018.jw.scut.edu.cn"
    assert extracted["semester_label"] == "2026-2027学年第1学期"
    assert len(extracted["fragments"]) == 1
    assert "待抽签选修课" not in extracted["fragments"][0]

    parsed = parse_capture(extracted["fragments"], REAL_SCUT_ADAPTER, 20)
    assert len(parsed["courses"]) == 2
    first, second = parsed["courses"]
    assert first["name"] == "数据结构<核心>"
    assert first["weekday"] == 1
    assert first["weeks"] == [1, 3, 5, 7]
    assert first["periods"] == [1, 2]
    assert first["campus"] == "五山校区"
    assert first["location"] == "34号楼201"
    assert first["teacher"] == "王老师"

    assert second["name"] == "操作系统实验"
    assert second["weekday"] == 1
    assert second["weeks"] == [2, 4, 6, 8]
    assert second["periods"] == [5, 6, 7]
    assert second["campus"] == "大学城校区"
    assert second["location"] == "B3-213"


def test_scut_extract_script_rejects_wrong_origin_and_missing_table():
    wrong = _run_extract_in_jsdom("<html><body>hi</body></html>", "https://example.com/")
    assert wrong["ok"] is False
    assert wrong["error_code"] == "wrong_origin"

    missing = _run_extract_in_jsdom(
        "<html><body><div>请先进入个人课表</div></body></html>",
        "http://xsjw2018.jw.scut.edu.cn/jwglxt/xtgl/index_initMenu.html",
    )
    assert missing["ok"] is False
    assert missing["error_code"] == "not_timetable"


def test_wkwebview_sync_end_to_end_open_cookies_eval_and_confirm(tmp_path):
    extracted = _run_extract_in_jsdom(
        SAMPLE_SCUT_LIST_HTML,
        "http://xsjw2018.jw.scut.edu.cn/jwglxt/kbcx/xskbcx_cxXskbcxIndex.html?gnmkdm=N2151&layout=default",
    )
    bridge_state = {"cookies": [], "eval_result": extracted, "opened_urls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/bridge/browser/open":
            body = json.loads(request.content)
            bridge_state["opened_urls"].append(body["url"])
            return httpx.Response(
                200,
                json={"ok": True, "current_url": body["url"], "title": "华工教务"},
            )
        if request.url.path == "/bridge/browser/cookies":
            return httpx.Response(200, json={"cookies": bridge_state["cookies"]})
        if request.url.path == "/bridge/browser/eval_js":
            return httpx.Response(
                200,
                json={"ok": True, "result": bridge_state["eval_result"], "error": None},
            )
        return httpx.Response(404, json={"ok": False, "error": "not found"})

    app = create_app(
        {
            "database_url": f"sqlite+aiosqlite:///{tmp_path}/test.db",
            "agent_db_path": str(tmp_path / "agent.db"),
            "upload_dir": str(tmp_path / "uploads"),
            "public_origin": "http://testserver",
            "scut_adapter_path": str(
                REPO_ROOT / "config" / "scut-undergraduate-2026-10-14.json"
            ),
            "secure_cookie": False,
            "app_mode": "shared",
        }
    )
    app.state.browser_bridge = BrowserBridgeClient(
        transport=httpx.MockTransport(handler)
    )
    app.state.browser_bridge.register("http://127.0.0.1:45678", "a" * 64)

    with TestClient(app) as client:
        headers = register_login(client)
        settings = client.get("/api/settings").json()
        settings["data"].update(
            {
                "semester_name": "2026-2027学年第1学期",
                "week1_monday": "2026-09-07",
                "week_count": 20,
                "campus_preset": "wushan",
                "periods": WUSHAN_PERIODS,
            }
        )
        assert (
            client.put(
                "/api/settings",
                json={"revision": settings["revision"], "data": settings["data"]},
                headers={**headers, "Idempotency-Key": "set-sync-settings"},
            ).status_code
            == 200
        )

        session = client.post(
            "/api/browser-imports",
            json={"school_id": "scut"},
            headers={**headers, "Idempotency-Key": "start-sync"},
        ).json()
        assert session["data"]["status"] == "queued"

        opened = client.post(
            f"/api/browser-imports/{session['id']}/open-campus-browser",
            headers={**headers, "Idempotency-Key": "open-pane"},
        )
        assert opened.status_code == 200
        assert opened.json()["data"]["status"] == "waiting_login"
        assert bridge_state["opened_urls"] == ["http://xsjw2018.jw.scut.edu.cn/"]

        # Without cookies, sync prompts the user to log in on the right pane.
        unauth = client.post(
            f"/api/browser-imports/{session['id']}/sync",
            headers={**headers, "Idempotency-Key": "sync-no-cookie"},
        )
        assert unauth.status_code == 409
        assert "登录态" in unauth.json()["detail"]

        # Once logged in, sync extracts DOM and creates a reviewable timetable draft.
        bridge_state["cookies"] = [
            {
                "name": "JSESSIONID",
                "value": "fixture-session",
                "domain": "xsjw2018.jw.scut.edu.cn",
                "path": "/",
                "expires": None,
            }
        ]
        synced = client.post(
            f"/api/browser-imports/{session['id']}/sync",
            headers={**headers, "Idempotency-Key": "sync-ok"},
        )
        assert synced.status_code == 200
        draft = synced.json()
        assert draft["data"]["draft_kind"] == "timetable"
        assert len(draft["data"]["payload"]["courses"]) == 2
        assert (
            client.get(f"/api/browser-imports/{session['id']}").json()["data"]["status"]
            == "preview_ready"
        )

        # Conflict preview + HITL confirmation commits courses and marks session completed.
        preview = client.post(
            f"/api/drafts/{draft['id']}/conflict-preview",
            json={"revision": draft["revision"], "payload": draft["data"]["payload"]},
            headers=headers,
        )
        assert preview.status_code == 200
        confirm = client.post(
            f"/api/drafts/{draft['id']}/confirm",
            json={
                "revision": draft["revision"],
                "conflict_token": preview.json()["conflict_token"],
            },
            headers={**headers, "Idempotency-Key": "sync-confirm"},
        )
        assert confirm.status_code == 200
        assert len(client.get("/api/courses").json()) == 2
        assert (
            client.get(f"/api/browser-imports/{session['id']}").json()["data"]["status"]
            == "completed"
        )
