"""Contracts for owner-scoped knowledge sources, chunks, and search."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.contracts import StrictModel

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_SOURCES_PER_OWNER = 100
MAX_DOCUMENT_CHARS = 200_000
CHUNK_SIZE = 800
CHUNK_OVERLAP = 100
MAX_ZIP_MEMBERS = 1000
MAX_ZIP_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ZIP_SINGLE_MEMBER_BYTES = 25 * 1024 * 1024
MAX_PDF_PAGES = 500

DocumentFormat = Literal["pdf", "docx", "pptx", "xlsx", "txt", "md", "bib", "ris"]
KnowledgeFormat = Literal["pdf", "docx", "pptx", "xlsx", "txt", "md", "bib", "ris", "web"]
SUPPORTED_EXTENSIONS: dict[str, DocumentFormat] = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".pptx": "pptx",
    ".xlsx": "xlsx",
    ".txt": "txt",
    ".md": "md",
    ".bib": "bib",
    ".ris": "ris",
}

KnowledgeId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
FolderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^/\\\x00-\x1f]+$")]
FolderScope = Literal["course", "project", "general"]


class FolderCreate(StrictModel):
    name: FolderName
    parent_id: KnowledgeId | None = None
    scope_type: FolderScope = "general"


class FolderEdit(FolderCreate):
    revision: int = Field(ge=1, strict=True)


class FolderAssignment(StrictModel):
    revision: int = Field(ge=1, strict=True)
    folder_id: KnowledgeId | None


class FolderTarget(StrictModel):
    folder_id: KnowledgeId | None = None
    new_folder_ref: KnowledgeId | None = None

    @model_validator(mode="after")
    def one_target(self):
        if bool(self.folder_id) == bool(self.new_folder_ref):
            raise ValueError("请选择一个已有文件夹或本次新建的文件夹")
        return self


class PlannedFolder(StrictModel):
    ref: KnowledgeId
    name: FolderName
    parent: FolderTarget | None = None
    scope_type: FolderScope = "general"


class PlannedDocumentMove(StrictModel):
    document_id: KnowledgeId
    revision: int = Field(ge=1, strict=True)
    destination: FolderTarget | None
    tags: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]] = Field(
        default_factory=list, max_length=20
    )


class CreateMaterialFolderArgs(StrictModel):
    plan: FolderCreate


class OrganizeMaterialsPlan(StrictModel):
    new_folders: list[PlannedFolder] = Field(default_factory=list, max_length=20)
    moves: list[PlannedDocumentMove] = Field(min_length=1, max_length=MAX_SOURCES_PER_OWNER)


class MoveAndTagDocumentsArgs(StrictModel):
    plan: OrganizeMaterialsPlan


class ScopedRAGQuery(StrictModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    folder_id: KnowledgeId | None = None
    course_id: KnowledgeId | None = None
    document_ids: list[KnowledgeId] | None = Field(default=None, max_length=100)
    top_k: int = Field(default=6, ge=1, le=20)


class RAGHit(StrictModel):
    chunk_id: str
    document_id: str
    document_title: str
    folder_path: str | None = None
    content: str
    score: float
    source_type: Literal["fts5", "vector", "hybrid"]
    location: str
    url: str | None = None
    untrusted: Literal[True] = True


class KnowledgeChunk(StrictModel):
    id: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=CHUNK_SIZE)
    location: str = Field(min_length=1, max_length=500)


class PaperMetadata(StrictModel):
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    abstract: str | None = None


class PaperEnrichmentSettings(StrictModel):
    enabled: bool = Field(strict=True)


class PaperEnrichmentStatus(PaperEnrichmentSettings):
    search_enabled: bool


class DocumentReceipt(StrictModel):
    id: str
    revision: int


class BibliographyReceipt(DocumentReceipt):
    imported: list[DocumentReceipt]


class KnowledgeSourceData(StrictModel):
    filename: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=300)
    format: KnowledgeFormat
    course_id: str | None = None
    chunks: list[KnowledgeChunk] = Field(min_length=1)
    created_at: str = Field(min_length=1, max_length=64)
    source_type: Literal["document", "web"] = "document"
    url: str | None = None
    storage_name: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    truncated: bool = False
    untrusted: bool = True
    doc_type: Literal["material", "paper", "homework"] = "material"
    paper_metadata: PaperMetadata | None = None


class KnowledgeDelete(StrictModel):
    revision: int = Field(ge=1, strict=True)


class KnowledgeClassification(StrictModel):
    revision: int = Field(ge=1, strict=True)
    course_id: str | None = Field(max_length=100)

    @model_validator(mode="after")
    def normalize_course(self):
        if self.course_id is not None:
            self.course_id = self.course_id.strip() or None
        return self


class KnowledgeWebCreate(StrictModel):
    url: str = Field(min_length=1, max_length=2048)
    title: str | None = Field(default=None, max_length=300)
    course_id: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def clean(self):
        self.url = self.url.strip()
        if not self.url:
            raise ValueError("网页地址不能为空")
        if self.title is not None:
            self.title = self.title.strip() or None
        if self.course_id is not None:
            self.course_id = self.course_id.strip() or None
        return self


class KnowledgeSearchRequest(StrictModel):
    unclassified: bool = False
    query: str = Field(min_length=1, max_length=500)
    source_ids: list[str] | None = Field(default=None, max_length=100)
    course_id: str | None = Field(default=None, max_length=100)
    folder_id: KnowledgeId | None = None
    limit: int = Field(default=8, ge=1, le=20)

    @model_validator(mode="after")
    def validate_query(self):
        if self.unclassified and self.course_id:
            raise ValueError("未分类检索不能同时指定课程")
        self.query = self.query.strip()
        if not self.query:
            raise ValueError("检索关键词不能为空")
        if self.course_id is not None:
            self.course_id = self.course_id.strip() or None
        if self.source_ids is not None:
            cleaned = []
            seen = set()
            for sid in self.source_ids:
                s = sid.strip()
                if not s:
                    raise ValueError("资料标识不能为空")
                if s not in seen:
                    seen.add(s)
                    cleaned.append(s)
            self.source_ids = cleaned
        return self


class KnowledgeSearchHit(StrictModel):
    source_id: str
    chunk_id: str
    title: str
    filename: str
    format: KnowledgeFormat
    course_id: str | None = None
    location: str
    text: str
    score: float
    untrusted: bool = True
