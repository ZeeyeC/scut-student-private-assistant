"""Read local bibliography files and format citations from normalized metadata."""

import re
from dataclasses import dataclass

from app.knowledge_contracts import MAX_SOURCES_PER_OWNER, PaperMetadata
from app.paper_metadata import ARXIV_ID, extract_ids

BIB_ENTRY = re.compile(r"@([a-z]+)\s*([{(])", re.I)
BIB_FIELD = re.compile(r"([a-z][a-z0-9_-]*)\s*=\s*", re.I)
RIS_FIELD = re.compile(r"^([A-Z0-9]{2})\s{0,4}-\s?(.*)$")
YEAR = re.compile(r"\b(?:1[5-9]\d{2}|20\d{2}|21\d{2})\b")
BIB_TYPE = {
    "article": "article", "inproceedings": "inproceedings", "conference": "inproceedings",
    "book": "book", "techreport": "techreport", "phdthesis": "phdthesis",
    "mastersthesis": "mastersthesis",
}
RIS_TYPE = {
    "JOUR": "article", "JFULL": "article", "CONF": "inproceedings", "CPAPER": "inproceedings",
    "BOOK": "book", "RPRT": "techreport", "THES": "phdthesis",
}
GB_TYPE = {
    "article": "J", "inproceedings": "C", "book": "M",
    "techreport": "R", "phdthesis": "D", "mastersthesis": "D",
}
MONTHS = dict(zip(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(),
    "January February March April May June July August September October November December".split(),
    strict=True,
))


@dataclass(frozen=True)
class Reference:
    metadata: PaperMetadata
    kind: str


def bib_block(text, start, opener, closer):
    """Return the contents and index after a quoted or balanced BibTeX value."""
    braces = 0
    parentheses = 0
    in_quotes = opener == '"'
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == closer and braces == parentheses == 0 and (not in_quotes or opener == '"'):
            return text[start:index], index + 1
        elif char == "{" and (in_quotes or opener != '"' or braces):
            braces += 1
        elif char == "}" and braces:
            braces -= 1
        elif char == '"' and braces == 0:
            in_quotes = not in_quotes
        elif opener == "(" and not in_quotes and not braces:
            if char == "(":
                parentheses += 1
            elif char == ")" and parentheses:
                parentheses -= 1
    raise ValueError("BibTeX 含未闭合的条目或字段")


def bib_fields(text, macros):
    fields = {}
    pos = 0
    while pos < len(text):
        match = BIB_FIELD.match(text, pos)
        if not match:
            raise ValueError("BibTeX 字段格式无效")
        pos = match.end()
        parts = []
        while pos < len(text):
            opener = text[pos]
            if opener in '{"':
                value, pos = bib_block(text, pos + 1, opener, "}" if opener == "{" else '"')
            else:
                value = re.match(r"[^\s,#]+", text[pos:])
                if not value:
                    raise ValueError("BibTeX 字段缺少值")
                pos += value.end()
                value = macros.get(value[0].casefold(), value[0])
            parts.append(value)
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos == len(text) or text[pos] != "#":
                break
            pos += 1
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos == len(text):
                raise ValueError("BibTeX 字符串拼接不完整")
        if not parts:
            raise ValueError("BibTeX 字段缺少值")
        fields[match[1].casefold()] = "".join(parts)
        if pos < len(text) and text[pos] != ",":
            raise ValueError("BibTeX 字段需要逗号分隔")
        pos += 1
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return fields


def bib_authors(value):
    names, depth, start = [], 0, 0
    for separator in re.finditer(r"[{}]|(?<=\s)and(?=\s)", value, re.I):
        token = separator[0]
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
        elif not depth:
            names.append(value[start:separator.start()])
            start = separator.end()
    return [*names, value[start:]]


def clean(value, limit):
    return " ".join(value.replace("{", "").replace("}", "").split())[:limit]


def reference(title, authors, year, venue, identifiers, abstract, kind, explicit_arxiv=""):
    title = clean(title, 300)
    if not title:
        raise ValueError("每条书目须包含题名")
    doi, arxiv = extract_ids(identifiers)
    explicit_arxiv = explicit_arxiv.strip().casefold()
    if not arxiv and re.fullmatch(ARXIV_ID, explicit_arxiv, re.I):
        arxiv = explicit_arxiv
    date = YEAR.search(year)
    return Reference(PaperMetadata(
        title=title, authors=[name for author in authors[:200] if (name := clean(author, 250))],
        year=int(date[0]) if date else None, venue=clean(venue, 500) or None,
        doi=doi, arxiv_id=arxiv, abstract=clean(abstract, 8000) or None,
    ), kind)


def parse_bibtex(text):
    macros = MONTHS.copy()
    text = re.sub(r"(?m)^\s*%[^\n]*$", "", text)
    pos = 0
    while entry := BIB_ENTRY.search(text, pos):
        kind, opener = entry.groups()
        kind = kind.casefold()
        body, pos = bib_block(text, entry.end(), opener, "}" if opener == "{" else ")")
        if kind in {"preamble", "comment"}:
            continue
        if kind == "string":
            macros.update(bib_fields(body.strip(), macros))
            continue
        key, comma, fields = body.partition(",")
        if not key.strip() or not comma:
            raise ValueError("BibTeX 条目缺少标识或字段")
        fields = bib_fields(fields.strip(), macros)

        def get(field):
            return fields.get(field, "")

        yield reference(
            get("title"), bib_authors(get("author")), get("year") or get("date"),
            get("journal") or get("journaltitle") or get("booktitle") or get("publisher") or get("institution"),
            get("doi") + " " + get("url"), get("abstract"), BIB_TYPE.get(kind, "misc"),
            get("eprint") if get("archiveprefix").lower() == "arxiv" else "",
        )


def parse_ris(text):
    record = {}
    tag = None
    for line in text.splitlines():
        if not line.strip():
            continue
        match = RIS_FIELD.match(line)
        if not match:
            if tag and line[0].isspace():
                record[tag][-1] += " " + line.strip()
                continue
            raise ValueError("RIS 行格式无效")
        field, value = match.groups()
        if field == "TY" and record or field != "TY" and not record:
            raise ValueError("RIS 每条记录须以 TY 开始、以 ER 结束")
        if field == "ER":
            def one(*tags):
                return next((record[name][0] for name in tags if record.get(name)), "")

            yield reference(
                one("TI", "T1", "CT"), record.get("AU") or record.get("A1") or [],
                one("PY", "Y1", "DA"), one("JO", "JF", "T2", "BT", "JA", "PB"),
                one("DO") + " " + one("UR"), one("AB", "N2"), RIS_TYPE.get(one("TY"), "misc"),
            )
            record = {}
            tag = None
        else:
            record.setdefault(field, []).append(value)
            tag = field
    if record:
        raise ValueError("RIS 记录缺少 ER 结束标记")


def parse_bibliography(text, fmt):
    records = parse_bibtex(text) if fmt == "bib" else parse_ris(text)
    papers = []
    for item in records:
        papers.append(item)
        if len(papers) > MAX_SOURCES_PER_OWNER:
            raise ValueError(f"书目每次最多导入 {MAX_SOURCES_PER_OWNER} 条记录")
    if not papers:
        raise ValueError("书目文件没有可导入的记录")
    return papers


def bibtex(metadata, kind):
    def latex(value):
        special = {
            "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "&": r"\&",
            "%": r"\%", "#": r"\#", "_": r"\_", "$": r"\$",
        }
        return "".join(special.get(char, char) for char in value)

    first = metadata.authors[0] if metadata.authors else "paper"
    key = re.sub(r"[^\w-]", "", first.split(",", 1)[0].split()[-1]) or "paper"
    title_token = re.search(r"\w+", metadata.title)
    key += str(metadata.year or "") + (title_token[0][:20] if title_token else "")
    kind = BIB_TYPE.get(kind, "misc")
    venue_field = {
        "article": "journal", "inproceedings": "booktitle", "book": "publisher",
        "techreport": "institution", "phdthesis": "school", "mastersthesis": "school",
    }.get(kind, "howpublished")
    fields = {
        "title": metadata.title,
        "author": " and ".join(metadata.authors),
        "year": str(metadata.year or ""),
        venue_field: metadata.venue,
        "doi": metadata.doi,
        "eprint": metadata.arxiv_id,
        "archivePrefix": "arXiv" if metadata.arxiv_id else None,
    }
    body = ",\n".join(f"  {name} = {{{latex(value)}}}" for name, value in fields.items() if value)
    return f"@{kind}{{{key},\n{body}\n}}"


def gbt7714(metadata, kind):
    def author_name(value):
        if not value.isascii():
            return value
        surname, comma, given = value.partition(",")
        if not comma:
            parts = value.rsplit(maxsplit=1)
            if len(parts) == 1:
                return value.upper()
            given, surname = parts
        initials = " ".join(part[0].upper() for part in re.findall(r"[A-Za-z]+", given))
        return f"{surname.strip().upper()} {initials}".rstrip()

    authors = [author_name(author) for author in metadata.authors[:3]]
    if len(metadata.authors) > 3:
        authors.append("等" if any(re.search(r"[\u3400-\u9fff]", name) for name in metadata.authors) else "et al.")
    entry_type = GB_TYPE.get(kind, "EB/OL" if metadata.arxiv_id else "Z")
    result = (", ".join(authors) + ". " if authors else "") + metadata.title + f"[{entry_type}]"
    if metadata.venue:
        result += ("//" if entry_type == "C" else ". ") + metadata.venue
    if metadata.year:
        result += (", " if metadata.venue else ". ") + str(metadata.year)
    if metadata.doi:
        return result + ". DOI:" + metadata.doi + "."
    if metadata.arxiv_id:
        return result + ". https://arxiv.org/abs/" + metadata.arxiv_id
    return result + "."
