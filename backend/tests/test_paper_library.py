import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from io import BytesIO

import httpx
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app import bibliography, memories, paper_metadata
from app.backup import backup, restore
from app.db_sessions import sqlite_transaction
from app.knowledge_contracts import PaperMetadata
from tests.test_agent import ToolModel, wait_run
from tests.test_foundation import make_client, register_login
from tests.test_knowledge import upload
from tests.test_knowledge_approval import action, decide, move, source, start
from tests.test_knowledge_folders import EqualEmbedder, make_folder, write
from tests.test_sqlite_retrieval_migration import wait_until

SETTINGS = "/api/knowledge/paper-enrichment"
IDENTIFIER = "10.4321/paper.v2"
ARXIV_ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Open preprint</title><id>https://arxiv.org/abs/2401.01234v2</id>
<published>2024-01-01T00:00:00Z</published><author><name>Grace Example</name></author>
<summary>Public abstract</summary><link title="pdf" href="https://arxiv.org/pdf/2401.01234v2"/>
</entry></feed>"""


def paper_pdf(*pages):
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for line in pages:
        page = writer.add_blank_page(600, 800)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        content = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT /F1 16 Tf 50 700 Td ({content}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def set_auto(client, headers, enabled):
    response = client.put(SETTINGS, headers=headers, json={"enabled": enabled})
    assert response.status_code == 200, response.text
    return response.json()


def set_search(client, headers, enabled):
    result = write(client, headers, "/api/integrations/search", {"enabled": enabled}, "PUT")
    assert result.status_code == 200, result.text


def upload_paper(client, headers, key=None):
    response = upload(
        client, headers, "private-filename.pdf",
        paper_pdf("Private local body", f"DOI: {IDENTIFIER}"), key=key,
    )
    assert response.status_code == 200, response.text
    return response.json()


def query_db(path, sql, params=()):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(sql, params).fetchall()


@pytest.mark.parametrize(("text", "expected"), [
    ("(https://doi.org/10.12345/AbC(x)).", ("10.12345/abc(x)", None)),
    ("DOI 10.1234/.", (None, None)),
    ("arXiv: 2401.12345v2, https://arxiv.org/abs/2310.12345", (None, "2401.12345v2")),
    ("arXiv: hep-th/9901001v1", (None, "hep-th/9901001v1")),
    ("arXiv: 2413.01234 and 10.123/too-short", (None, None)),
    ("DOI 10.99999/Alpha and arXiv:2402.0123", ("10.99999/alpha", "2402.0123")),
])
def test_identifier_detection(text, expected):
    assert paper_metadata.extract_ids(text) == expected


def test_pdf_default_off_first_two_pages_and_owner_switch_persistence(tmp_path, monkeypatch):
    async def forbidden(*args):
        pytest.fail("A disabled enrichment attempted a network request")

    monkeypatch.setattr(paper_metadata.PaperLookup, "enrich", forbidden)
    with make_client(tmp_path) as client:
        headers = register_login(client)
        assert client.get(SETTINGS).json() == {"enabled": False, "search_enabled": True}
        offline = source(client, upload_paper(client, headers))
        assert offline["data"]["doc_type"] == "paper"
        assert offline["data"]["paper_metadata"]["doi"] == IDENTIFIER
        assert offline["metadata_pending"] is False
        assert IDENTIFIER in offline["citations"]["bibtex"]
        ignored = upload(client, headers, "third.pdf", paper_pdf("first", "second", f"doi: {IDENTIFIER}")).json()
        assert "citations" not in source(client, ignored)
        preprint = upload(client, headers, "preprint.pdf", paper_pdf("arXiv:2401.01234v2")).json()
        assert source(client, preprint)["data"]["paper_metadata"]["arxiv_id"] == "2401.01234v2"

        set_search(client, headers, False)
        assert set_auto(client, headers, True) == {"enabled": True, "search_enabled": False}
        paper = source(client, upload_paper(client, headers))
        assert paper["data"]["paper_metadata"]["doi"] == IDENTIFIER
        assert paper["metadata_pending"] is False
        assert client.post("/api/auth/logout", headers=headers).status_code == 204
        register_login(client, "other-papers@example.com")
        assert client.get(SETTINGS).json() == {"enabled": False, "search_enabled": True}
        assert client.get(f"/api/knowledge/sources/{paper['id']}").status_code == 404

    # Log in again after process restart and read the same persisted two settings.
    with make_client(tmp_path) as client:
        headers = {"Origin": "http://testserver", "X-CSRF-Token": client.get("/api/csrf").json()["csrf_token"]}
        response = client.post("/api/auth/login", data={
            "username": "alice@example.com", "password": "Student!Password2026",
        }, headers=headers)
        assert response.status_code == 204, response.text
        assert client.get(SETTINGS).json() == {"enabled": True, "search_enabled": False}


@pytest.mark.parametrize("fallback", [False, True])
def test_crossref_openalex_timeout_leaves_pdf_usable_and_only_sends_identifier(tmp_path, monkeypatch, fallback):
    requests = []
    monkeypatch.setenv("NO_PROXY", "::1")

    async def fake_get(self, url, **params):
        requests.append((url, params))
        request = httpx.Request("GET", url)
        if fallback and "openalex.org" in url:
            return httpx.Response(200, request=request, json={
                "title": "Resolved manuscript", "doi": "https://doi.org/" + IDENTIFIER,
                "publication_year": 2024, "abstract_inverted_index": {"abstract": [1], "Public": [0]},
                "type": "article", "primary_location": {"source": {"display_name": "Open Journal"}},
            })
        raise httpx.ReadTimeout("simulated", request=request)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    with make_client(tmp_path) as client:
        headers = register_login(client)
        set_auto(client, headers, True)
        paper = upload_paper(client, headers, "once")
        assert upload_paper(client, headers, "once") == paper
        wait_until(lambda: len(requests) == 2 and not source(client, paper)["metadata_pending"])
        assert requests == [
            (f"https://api.crossref.org/works/{IDENTIFIER}", {}),
            (f"https://api.openalex.org/works/https://doi.org/{IDENTIFIER}", {}),
        ]
        saved = source(client, paper)
        assert saved["revision"] == 1
        assert saved["data"]["paper_metadata"]["title"] == (
            "Resolved manuscript" if fallback else "private-filename"
        )
        assert saved["data"]["chunks"][0]["text"] == "Private local body"
        if fallback:
            assert saved["citations"]["bibtex"].startswith("@article")
            assert "[J]. Open Journal, 2024" in saved["citations"]["gbt7714"]


def delayed_lookup(client, monkeypatch):
    begun = threading.Event()
    finish = threading.Event()

    async def enrich(doi, arxiv_id, allowed):
        assert (doi, arxiv_id) == (IDENTIFIER, None)
        assert await allowed()
        begun.set()
        assert await asyncio.to_thread(finish.wait, 12)
        return paper_metadata.PaperMatch(PaperMetadata(
            title="Public indexed title", authors=["Ada Example", "Grace Example"],
            venue="Example journal", year=2024, doi=IDENTIFIER,
        ), "article")

    monkeypatch.setattr(client.app.state.paper_lookup, "enrich", enrich)
    return begun, finish


@pytest.mark.parametrize("enrich_before_approval", [True, False])
def test_enrichment_isolation_with_pending_approval_active_vectors_and_backup(
    tmp_path, monkeypatch, enrich_before_approval,
):
    path = tmp_path / "test.db"
    with make_client(tmp_path) as client:
        headers = register_login(client)
        set_auto(client, headers, True)
        begun, finish = delayed_lookup(client, monkeypatch)
        index = client.app.state.semantic_index
        index._embedder = EqualEmbedder()
        index._status = "ready"
        assert write(client, headers, "/api/integrations/semantic", {"enabled": True}, "PUT").is_success
        paper = upload_paper(client, headers)
        folder = make_folder(client, headers, "论文")
        assert begun.wait(4)
        try:
            assert source(client, paper)["metadata_pending"]
            sql = "SELECT chunk_id, revision, privacy_epoch, embedding FROM chunk_vectors ORDER BY chunk_id"
            wait_until(lambda: len(query_db(path, sql)) == 2)
            before = query_db(path, sql)
            monkeypatch.setattr(index, "schedule", lambda: None)
            plan = action("move_and_tag_documents", {
                "moves": [move(paper, {"folder_id": folder["id"]}, tags=["LiDAR"])],
            })
            run, approval = start(client, headers, [plan])
            if enrich_before_approval:
                finish.set()
                wait_until(lambda: not source(client, paper)["metadata_pending"])
                assert query_db(path, sql) == before
                assert source(client, paper)["revision"] == paper["revision"]
            assert decide(client, headers, run, approval).is_success
            assert wait_run(client, run["id"])["data"]["status"] == "done"
            finish.set()
            wait_until(lambda: not source(client, paper)["metadata_pending"])
            result = source(client, paper)
            assert result["revision"] == paper["revision"] + 1
            assert result["folder_id"] == folder["id"]
            assert result["data"]["tags"] == ["LiDAR"]
            assert result["data"]["paper_metadata"]["title"] == "Public indexed title"
            assert query_db(path, sql) == [(ident, rev + 1, epoch, data) for ident, rev, epoch, data in before]
            assert query_db(path, "SELECT count(*) FROM chunks_fts") == [(2,)]
            records = client.get("/api/data-export").json()["resources"]
            assert next(item for item in records if item["id"] == paper["id"])["data"]["paper_metadata"]["title"] == "Public indexed title"
        finally:
            finish.set()
    if enrich_before_approval:
        archive = tmp_path / "backup.zip"
        backup(path, tmp_path / "agent.db", tmp_path / "uploads", archive)
        destination = tmp_path / "restored"
        restore(archive, destination)
        saved = query_db(destination / "campus.db", "SELECT data FROM paper_enrichments WHERE source_id = ?", (paper["id"],))
        assert json.loads(saved[0][0])["paper_metadata"]["title"] == "Public indexed title"
        assert query_db(destination / "campus.db", sql) == []


@pytest.mark.parametrize("invalidate", ["delete", "clear", "epoch", "opt-out", "re-enable"])
def test_late_response_cannot_restore_deleted_or_privacy_invalidated_metadata(tmp_path, monkeypatch, invalidate):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        set_auto(client, headers, True)
        begun, finish = delayed_lookup(client, monkeypatch)
        paper = upload_paper(client, headers)
        assert begun.wait(4)
        owner = client.get("/api/me").json()["id"]
        try:
            if invalidate == "delete":
                assert write(client, headers, f"/api/knowledge/sources/{paper['id']}", {"revision": 1}, "DELETE").is_success
            elif invalidate == "clear":
                assert write(client, headers, "/api/data-delete", {"confirmation": "删除我的所有数据"}).is_success
                assert set_auto(client, headers, True)["enabled"]
            elif invalidate == "epoch":
                async def advance():
                    async with sqlite_transaction(client.app.state.sessions) as db:
                        await memories.epoch(db, owner)

                client.portal.call(advance)
            else:
                set_auto(client, headers, False)
                if invalidate == "re-enable":
                    set_auto(client, headers, True)
        finally:
            finish.set()
        wait_until(lambda: not client.app.state.paper_lookup.pending)
        assert query_db(tmp_path / "test.db", "SELECT * FROM paper_enrichments") == []


BIB = r"""
% exporter comment
@string{venue = "Signals" # " Workshop"}
@inproceedings{one,
  title = {Study with {Nested} Casing and \( math \)},
  author = {Doe, Jane and Smith, John and {Research and Data Consortium} and Yang, L},
  booktitle = venue,
  doi = {10.99999/FIRST}
}
@article(two, title = "Second, result", author = "另一位作者", year = 2023)
"""
RIS = """TY  - JOUR
TI  - RIS experiment
AU  - Example, Amy
AU  - 李明
PY  - 2024/07
JF  - Signal Journal
AB  - Multi-line
      public abstract.
ER  -
TY  - CPAPER
T1  - Conference without year or venue
ER  -
"""


@pytest.mark.parametrize(("name", "raw", "expected_title"), [
    ("references.BIB", BIB, "Second, result"),
    ("references.ris", RIS, "Conference without year or venue"),
])
def test_bibliography_batch_is_atomic_searchable_replayable_and_local(tmp_path, name, raw, expected_title):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        saved = upload(client, headers, name, raw.encode("utf-8-sig"), "references")
        assert saved.status_code == 200, saved.text
        batch = saved.json()
        assert len(batch["imported"]) == 2
        assert upload(client, headers, name, raw.encode("utf-8-sig"), "references").json() == batch
        assert upload(client, headers, name, (raw + "\n").encode("utf-8-sig"), "references").status_code == 409
        records = [source(client, item) for item in batch["imported"]]
        assert records[1]["data"]["paper_metadata"]["title"] == expected_title
        assert all(item["data"]["doc_type"] == "paper" for item in records)
        assert all(item["citations"]["bibtex"].startswith("@") for item in records)
        assert client.get("/api/data-export").json()["knowledge_files_base64"] == {}
        response = client.post("/api/knowledge/search", headers=headers, json={"query": expected_title.split()[0]})
        assert response.json()["items"][0]["source_id"] == batch["imported"][1]["id"]
        invalid = "@article{broken,author={No title}}" if name.endswith("BIB") else "TY  - JOUR\nTI  - Missing ER"
        assert upload(client, headers, name, (raw + invalid).encode()).status_code == 422
        assert client.get("/api/knowledge/library").json()["all_count"] == 2


def test_bibliography_capacity_and_gbt_year_venue_fallbacks(tmp_path):
    paper = bibliography.parse_bibliography(BIB, "bib")[0]
    rendered = bibliography.bibtex(paper.metadata, paper.kind)
    assert rendered.startswith("@inproceedings")
    assert "author = {Doe, Jane and Smith, John and Research and Data Consortium and Yang, L}" in rendered
    assert "booktitle = {Signals Workshop}" in rendered
    assert "year =" not in rendered
    gbt = bibliography.gbt7714(paper.metadata, paper.kind)
    assert gbt.startswith("DOE J, SMITH J, CONSORTIUM R A D, et al.")
    assert "[C]//Signals Workshop" in gbt
    assert "10.99999/first" in gbt
    bare = bibliography.parse_bibliography(RIS, "ris")[1]
    assert bibliography.gbt7714(bare.metadata, bare.kind) == "Conference without year or venue[C]."
    assert "booktitle" not in bibliography.bibtex(bare.metadata, bare.kind)
    huge = "\n".join(f"@misc{{ref{i}, title={{Test paper {i}}}}}" for i in range(101))
    with pytest.raises(ValueError, match="100"):
        bibliography.parse_bibliography(huge, "bib")
    with make_client(tmp_path) as client:
        headers = register_login(client)
        assert upload(client, headers, name="library.bib", raw=huge.rsplit("\n", 1)[0].encode()).status_code == 200
        response = upload(client, headers, name="over-capacity.ris", raw=RIS.encode())
        assert response.status_code == 422, response.text
        assert client.get("/api/knowledge/library").json()["all_count"] == 100


class AcademicSearchModel(ToolModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            result = json.loads(messages[-1].content)
            assert result["untrusted"] is True
            assert result["source"] == "arxiv"
            if result["items"]:
                assert result["items"][0]["pdf_url"] == "https://arxiv.org/pdf/2401.01234v2"
                assert result["items"][0]["metadata"]["abstract"] == "Public abstract"
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content="得到论文" if result["items"] else result["error"],
            ))])
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
            "name": "academic_search", "args": {"query": "public methods", "source": "arxiv", "year_from": 2024, "limit": 2},
            "id": "academic", "type": "tool_call",
        }]))])


def test_academic_search_tool_is_read_only_has_pdf_links_and_respects_global_switch(tmp_path, monkeypatch):
    requests = []
    monkeypatch.setenv("NO_PROXY", "::1")

    async def fake_get(self, url, **kwargs):
        requests.append((url, kwargs["params"]))
        return httpx.Response(200, request=httpx.Request("GET", url), content=ARXIV_ATOM)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    with make_client(tmp_path) as client:
        headers = register_login(client)
        client.app.state.agent_model_factory = AcademicSearchModel

        def ask(expected):
            thread = write(client, headers, "/api/agent/threads", {}).json()
            run = write(client, headers, "/api/agent/runs", {"thread_id": thread["id"], "message": "查找公开论文"}).json()
            assert wait_run(client, run["id"])["data"]["status"] == "done"
            events = client.get(f"/api/agent/runs/{run['id']}/events").text
            assert expected in events
            assert "approval_required" not in events

        ask("得到论文")
        assert requests[0][0] == "https://export.arxiv.org/api/query"
        assert requests[0][1]["search_query"].startswith('all:"public methods" AND submittedDate:[2024')
        assert requests[0][1]["max_results"] == 2
        assert client.get("/api/knowledge/library").json()["all_count"] == 0
        set_search(client, headers, False)
        ask("联网搜索已关闭")
        assert len(requests) == 1
