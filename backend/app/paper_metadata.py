"""Public paper lookup and detached metadata for locally identified PDFs."""

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from urllib.parse import quote, urlsplit

import httpx
from lxml import etree

from app import memories, search_settings
from app.db import PaperEnrichment, Resource
from app.db_sessions import sqlite_transaction
from app.knowledge_contracts import PaperEnrichmentStatus, PaperMetadata

DOI = re.compile(r"(?<![A-Z0-9])10\.\d{4,9}/[-._;()/:A-Z0-9]{1,240}", re.I)
ARXIV_ID = r"(?:\d{2}(?:0[1-9]|1[0-2])\.\d{4,5}|[a-z][a-z.-]*/\d{7})(?:v[1-9]\d*)?"
ARXIV = re.compile(rf"(?:\barxiv\s*:\s*|\barxiv\.org/(?:abs|pdf)/)({ARXIV_ID})(?![\w/])", re.I)
ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
PROVIDER_CITATION_TYPES = {
    "journal-article": "article",
    "article": "article",
    "proceedings-article": "inproceedings",
    "book": "book",
    "report": "techreport",
    "dissertation": "phdthesis",
}


@dataclass(frozen=True)
class PaperMatch:
    metadata: PaperMetadata
    citation_type: str = "misc"


def extract_ids(text):
    doi_match = DOI.search(text)
    doi = doi_match[0].rstrip(".,;:") if doi_match else None
    while doi and doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1].rstrip(".,;:")
    arxiv_match = ARXIV.search(text)
    return (
        doi.lower() if doi and DOI.fullmatch(doi) else None,
        arxiv_match[1].lower() if arxiv_match else None,
    )


def plain(value, limit=500):
    if not isinstance(value, str):
        return ""
    return " ".join(unescape(re.sub(r"<[^>]*>", "", value)).split())[:limit]


def public_link(value):
    if isinstance(value, str):
        try:
            url = urlsplit(value)
            if url.scheme in {"http", "https"} and url.hostname and not (url.username or url.password):
                return value[:2048]
        except ValueError:
            pass
    return None


def openalex_abstract(index):
    if not isinstance(index, dict):
        return None
    words = {}
    for word, positions in index.items():
        for position in positions:
            if isinstance(position, int) and 0 <= position < 3000:
                words[position] = word
    return plain(" ".join(words[i] for i in sorted(words)), 8000) or None


def first(values):
    return values[0] if values else None


def parse_crossref(record):
    title = plain(first(record.get("title")))
    if not title:
        return None
    dates = (record.get("published") or record.get("issued") or {}).get("date-parts")
    year = first(first(dates))
    names = (
        author.get("name") or f"{author.get('given', '')} {author.get('family', '')}"
        for author in (record.get("author") or [])
    )
    metadata = PaperMetadata(
        title=title, authors=[name for value in names if (name := plain(value, 250))][:200],
        year=year if isinstance(year, int) else None,
        venue=plain(first(record.get("container-title"))) or None,
        doi=extract_ids(record.get("DOI") or "")[0],
        abstract=plain(record.get("abstract"), 8000) or None,
    )
    return PaperMatch(metadata, PROVIDER_CITATION_TYPES.get(record.get("type"), "misc"))


def parse_openalex(record):
    title = plain(record.get("title") or record.get("display_name"))
    if not title:
        return None
    location = record.get("primary_location") or {}
    doi, arxiv_id = extract_ids(str(record.get("doi") or "") + " " + str(location.get("landing_page_url") or ""))
    if doi and doi.startswith("10.48550/arxiv."):
        candidate = doi.removeprefix("10.48550/arxiv.")
        if re.fullmatch(ARXIV_ID, candidate, re.I):
            arxiv_id = arxiv_id or candidate
    metadata = PaperMetadata(
        title=title,
        authors=[
            name for author in record.get("authorships", [])
            if (name := plain((author.get("author") or {}).get("display_name"), 250))
        ][:200],
        year=record.get("publication_year"),
        venue=plain((location.get("source") or {}).get("display_name")) or None,
        doi=doi, arxiv_id=arxiv_id, abstract=openalex_abstract(record.get("abstract_inverted_index")),
    )
    oa_location = record.get("best_oa_location") or {}
    pdf_url = public_link(oa_location.get("pdf_url"))
    if not pdf_url and location.get("is_oa"):
        pdf_url = public_link(location.get("pdf_url"))
    kind = PROVIDER_CITATION_TYPES.get(record.get("type"), "misc")
    if record.get("type") == "article" and (location.get("source") or {}).get("type") == "conference":
        kind = "inproceedings"
    return {
        "metadata": metadata, "citation_type": kind,
        "url": public_link(location.get("landing_page_url") or record.get("id")), "pdf_url": pdf_url,
    }


def parse_arxiv(raw):
    root = etree.fromstring(raw, parser=etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    rows = []
    for entry in root.findall("a:entry", ATOM):
        def value(path):
            return entry.findtext(path, namespaces=ATOM)

        title = plain(value("a:title"))
        url = public_link(value("a:id"))
        arxiv_id = extract_ids(url or "")[1]
        if not title or not arxiv_id:
            continue
        year = (value("a:published") or "")[:4]
        authors = [
            name for node in entry.findall("a:author/a:name", ATOM)
            if (name := plain(node.text, 250))
        ]
        pdf_url = next(
            (public_link(link.get("href")) for link in entry.findall("a:link", ATOM) if link.get("title") == "pdf"), None
        )
        rows.append({
            "metadata": PaperMetadata(
                title=title, authors=authors[:200], year=int(year) if year.isdecimal() else None,
                venue=plain(value("arxiv:journal_ref")) or "arXiv",
                doi=extract_ids(value("arxiv:doi") or "")[0], arxiv_id=arxiv_id,
                abstract=plain(value("a:summary"), 8000) or None,
            ),
            "url": url, "pdf_url": pdf_url or f"https://arxiv.org/pdf/{arxiv_id}",
        })
    return rows


class PaperLookup:
    def __init__(self):
        self.enrichment_slots = asyncio.Semaphore(2)
        self.arxiv_lock = asyncio.Lock()
        self.arxiv_next_request = 0.0
        self.pending = set()

    async def arxiv(self, client, params, allowed=None):
        async with self.arxiv_lock:
            loop = asyncio.get_running_loop()
            delay = self.arxiv_next_request - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            if allowed is not None and not await allowed():
                return []
            self.arxiv_next_request = loop.time() + 3
            response = await client.get("https://export.arxiv.org/api/query", params=params)
            response.raise_for_status()
            return parse_arxiv(response.content)

    async def enrich(self, doi, arxiv_id, allowed):
        async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
            if arxiv_id:
                try:
                    found = await self.arxiv(client, {"id_list": arxiv_id, "max_results": 1}, allowed)
                    if found:
                        return PaperMatch(found[0]["metadata"])
                except (httpx.HTTPError, ValueError, TypeError, etree.XMLSyntaxError):
                    pass
            if doi and await allowed():
                encoded = quote(doi, safe="/")
                crossref = openalex = None
                try:
                    response = await client.get(f"https://api.crossref.org/works/{encoded}")
                    response.raise_for_status()
                    crossref = parse_crossref(response.json()["message"])
                except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                    pass
                incomplete = not crossref or not all((
                    crossref.metadata.authors, crossref.metadata.year,
                    crossref.metadata.venue, crossref.metadata.abstract,
                ))
                if incomplete and await allowed():
                    try:
                        response = await client.get(f"https://api.openalex.org/works/https://doi.org/{encoded}")
                        response.raise_for_status()
                        openalex = parse_openalex(response.json())
                    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                        pass
                if openalex:
                    supplement = openalex["metadata"]
                    if not crossref:
                        return PaperMatch(supplement, openalex["citation_type"])
                    metadata = supplement.model_copy(update={
                        key: value for key, value in crossref.metadata.model_dump().items() if value
                    })
                    kind = crossref.citation_type
                    return PaperMatch(metadata, kind if kind != "misc" else openalex["citation_type"])
                return crossref
        return None

    async def search(self, query, source, year_from, limit):
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            if source == "arxiv":
                phrase = " ".join(query.replace('"', " ").split())
                if not phrase:
                    raise ValueError("请输入学术搜索词")
                search = f'all:"{phrase}"'
                if year_from is not None:
                    end_year = max(year_from, datetime.now(timezone.utc).year)
                    search += f" AND submittedDate:[{year_from:04}01010000 TO {end_year}12312359]"
                return await self.arxiv(client, {"search_query": search, "max_results": limit})
            params = {"search": query, "per_page": limit}
            if year_from is not None:
                params["filter"] = f"from_publication_date:{year_from:04}-01-01"
            response = await client.get("https://api.openalex.org/works", params=params)
            response.raise_for_status()
            return [item for row in response.json()["results"][:limit] if (item := parse_openalex(row))]


async def enrichment_settings(db, owner):
    resource = await search_settings.preferences(db, owner)
    data = resource.data if resource is not None else {}
    return PaperEnrichmentStatus(
        enabled=data.get("paper_auto_enrich", False), search_enabled=data.get("search_enabled", True),
    )


async def consent_revision(db, owner):
    preferences = await search_settings.preferences(db, owner)
    if (
        preferences is not None and preferences.data.get("paper_auto_enrich", False)
        and preferences.data.get("search_enabled", True)
    ):
        return preferences.revision
    return None


async def current_epoch(db, owner):
    flags = await memories.settings(db, owner)
    return flags.data["privacy_epoch"] if flags is not None else 0


@dataclass(frozen=True)
class EnrichmentJob:
    owner: str
    source_id: str
    storage_name: str
    paper: PaperMetadata
    generation: int
    epoch: int
    consent: int


async def job_current(db, job):
    if db.info["data_generations"].get(job.owner, 0) != job.generation:
        return False
    source = await db.get(Resource, job.source_id)
    if (
        source is None or source.owner_id != job.owner or source.kind != "knowledge_source"
        or source.data.get("storage_name") != job.storage_name
        or source.data.get("doc_type") != "paper"
        or source.data.get("paper_metadata") != job.paper.model_dump(mode="json")
    ):
        return False
    if job.epoch != await current_epoch(db, job.owner):
        return False
    return job.consent == await consent_revision(db, job.owner)


async def enrich_source(app, job):
    async def allowed():
        async with sqlite_transaction(app.state.sessions) as db:
            return await job_current(db, job)

    try:
        async with app.state.paper_lookup.enrichment_slots:
            if not await allowed():
                return
            async with asyncio.timeout(14):
                found = await app.state.paper_lookup.enrich(job.paper.doi, job.paper.arxiv_id, allowed)
        if found is None:
            return
        async with sqlite_transaction(app.state.sessions) as db:
            if await job_current(db, job):
                result = found.metadata.model_copy(update={
                    field: value or getattr(found.metadata, field)
                    for field, value in (("doi", job.paper.doi), ("arxiv_id", job.paper.arxiv_id))
                })
                await db.merge(PaperEnrichment(source_id=job.source_id, data={
                    "paper_metadata": result.model_dump(mode="json"), "citation_type": found.citation_type,
                }))
    except (TimeoutError, httpx.HTTPError):
        return


def schedule_enrichment(app, job):
    service = app.state.paper_lookup
    service.pending.add(job.source_id)
    task = asyncio.create_task(enrich_source(app, job))
    app.state.running_tasks.add(task)

    def finished(done):
        service.pending.discard(job.source_id)
        app.state.running_tasks.discard(done)
        if not done.cancelled() and (error := done.exception()):
            done.get_loop().call_exception_handler(
                {"message": "Paper metadata enrichment failed", "exception": error}
            )

    task.add_done_callback(finished)
