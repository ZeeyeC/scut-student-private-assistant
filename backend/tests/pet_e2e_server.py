"""Isolated pet UI regression server; no personal configuration or paid models."""

import asyncio
import io
import json
import tempfile
from datetime import datetime
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from PIL import Image

from app import (
    after_class,
    conversation_constraints,
    goal_capacity,
    negotiation,
    planner,
    proactive,
    weekly_review,
)
from app.main import create_app
from tests.test_chat_images import ImageVision
from tests.test_timetable_recognition import FakeTimetableVision, candidate
from tests.test_timetable_text import TextTimetableModel

root = Path(tempfile.mkdtemp(prefix="campus-pet-e2e-"))
adapter_path = root / "synthetic-scut-adapter.json"
adapter_path.write_text(json.dumps({
    "version": "test-fixture-v1", "verified": True,
    "entry_url": "https://fixture.scut.edu.cn/", "school_origin": "https://fixture.scut.edu.cn",
    "container_selector": "#fixture-timetable", "semester_selector": "#semester", "loading_selector": ".loading",
    "columns": {"name": "课程", "weekday": "星期", "weeks": "周次", "periods": "节次", "location": "地点"},
    "full_capture": False, "verification_scope": "Synthetic test fixture only; not a real school acceptance",
}))
app = create_app(
    {
        "app_mode": "shared",
        "settings_file": str(root / "model.env"),
        "database_url": f"sqlite+aiosqlite:///{root}/test.db",
        "agent_db_path": str(root / "agent.db"),
        "upload_dir": str(root / "uploads"),
        "public_origin": "http://127.0.0.1:5290",
        "secure_cookie": False,
        "model_api_key": "",
        "text_model": "",
        "vision_model": "",
        "scut_adapter_path": str(adapter_path),
    }
)
after_class.now = lambda: datetime.fromisoformat("2026-10-14T18:30:00+08:00")
planner.now = lambda: datetime.fromisoformat("2026-10-14T18:30:00+08:00")
for module in (conversation_constraints, goal_capacity, weekly_review, proactive, negotiation):
    module.now = lambda: datetime.fromisoformat("2026-10-14T18:30:00+08:00")
app.state.agent_model_factory = lambda: TextTimetableModel()

# Explicit fake gateway only in this isolated UI test server.
app.state.gateway = FakeTimetableVision([candidate(weeks_text=None)])


# Deterministic chat-image fixtures; never a real vision/model provider.




class ChatImageVision:
    def __init__(self):
        self.attempts = {}
    async def extract_assignments(self, raw, *args):
        color = Image.open(io.BytesIO(raw)).convert("RGB").getpixel((0, 0))
        if color == (0, 0, 255):
            await asyncio.Event().wait()
        if color == (255, 0, 0):
            key = __import__("hashlib").sha256(raw).hexdigest()
            self.attempts[key] = self.attempts.get(key, 0) + 1
            if self.attempts[key] == 1:
                raise TimeoutError("synthetic failure")
        return await ImageVision().extract_assignments(raw, *args)

class ChatImageModel(TextTimetableModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        text = next(str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage))
        last = messages[-1]
        if text == "把两份资料整理到复习课题":
            if not isinstance(last, ToolMessage):
                call = {"name": "list_documents", "args": {}, "id": "organize-list", "type": "tool_call"}
            elif last.name == "list_documents":
                documents = json.loads(last.content)["documents"]
                plan = {
                    "new_folders": [{"ref": "review", "name": "复习课题", "scope_type": "project"}],
                    "moves": [
                        {"document_id": item["id"], "revision": item["revision"], "destination": {"new_folder_ref": "review"}}
                        for item in documents
                    ],
                }
                call = {"name": "move_and_tag_documents", "args": {"plan": plan}, "id": "organize-write", "type": "tool_call"}
            else:
                content = "资料整理已完成。" if '"organized_documents"' in last.content else "已取消资料整理。"
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])
        if text in {"资料里的作业是什么", "总结这些课程资料"}:
            if isinstance(last, ToolMessage):
                result=json.loads(last.content)
                chunks=result.get('items',[])
                content='；'.join(f"{c['title']} · {c['location']}：{c['text']}" for c in chunks) or '未找到匹配资料。'
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])
            call={"name":"search_knowledge","args":{"query":"作业"},"id":__import__('uuid').uuid4().hex,"type":"tool_call"}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="",tool_calls=[call]))])
        if text == "记住以后回答简短些":
            if isinstance(last, ToolMessage):
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="已提出记忆候选，请确认后生效。"))])
            call = {"name": "propose_memory", "args": {"key": "reply_style", "content": "以后回答简短些", "category": "interaction_preference"}, "id": __import__("uuid").uuid4().hex, "type": "tool_call"}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])
        if text == "我有什么偏好":
            # Check all real graph messages, catching accidental old checkpoint reuse.
            remembered = any("以后回答简短些" in str(m.content) for m in messages)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="你希望回答简短些。" if remembered else "没有可召回的偏好。"))])
        if text.startswith(("识别这张作业截图", "识别这些作业截图")):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="已识别两项作业，请校对草稿后保存。"))])
        if text == "第一项2026年11月6日20:00，第二项暂不填":
            if isinstance(last, ToolMessage) and last.name == "list_assignment_drafts":
                draft = json.loads(last.content)[0]
                call = {"name": "update_assignment_draft", "args": {"draft_id": draft["id"], "revision": draft["revision"], "item_index": 0, "changes": {"due_at": "2026-11-06T20:00:00+08:00", "due_text": "2026年11月6日20:00"}}}
            elif isinstance(last, ToolMessage):
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="第一项日期已更新，第二项保持未填写，请确认后保存。"))])
            else:
                call = {"name": "list_assignment_drafts", "args": {}}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{**call, "id": __import__("uuid").uuid4().hex, "type": "tool_call"}]))])
        if text == "修改第二项为英语听力":
            if isinstance(last, ToolMessage) and last.name == "list_assignment_drafts":
                draft = json.loads(last.content)[0]
                call = {"name": "update_assignment_draft", "args": {"draft_id": draft["id"], "revision": draft["revision"], "item_index": 1, "changes": {"title": "英语听力"}}}
            elif isinstance(last, ToolMessage):
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="已修改第二项，请校对后保存。"))])
            else:
                call = {"name": "list_assignment_drafts", "args": {}}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{**call, "id": __import__("uuid").uuid4().hex, "type": "tool_call"}]))])
        return super()._generate(messages, stop, run_manager, **kwargs)

app.state.agent_model_factory = lambda: ChatImageModel()
app.state.gateway.extract_assignments = ChatImageVision().extract_assignments
