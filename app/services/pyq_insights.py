"""
"Most asked topics" for a subject, built from its past papers (PYQs).

For each published PYQ of a subject, Gemini reads the paper (its extracted text, or the
PDF itself when the paper is a scan) and names which syllabus topics each question tests.
The answer is stored on the document in metadata_json["topic_hits"] together with a hash of
the syllabus it was matched against, so each paper is analysed once per syllabus version.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.db.session import AsyncSessionLocal
from app.models.document import Document, DocumentTypeEnum

logger = logging.getLogger(__name__)

PUBLIC_STATUSES = ("active", "published")
MAX_PDF_BYTES = 15 * 1024 * 1024
MAX_TEXT_CHARS = 60_000
MAX_ATTEMPTS = 3

# Subjects whose papers are being analysed right now (one background run per subject).
_running: set[str] = set()


def syllabus_topics(structured_json: Any) -> list[dict]:
    """Flatten a syllabus Units/Topics payload into [{topic, unit}]."""
    if not isinstance(structured_json, dict):
        return []
    units = structured_json.get("Units") or structured_json.get("units") or []
    rows: list[dict] = []
    seen: set[str] = set()
    for index, unit in enumerate(units if isinstance(units, list) else []):
        if not isinstance(unit, dict):
            continue
        unit_name = str(unit.get("Unit Name") or unit.get("name") or f"Unit {index + 1}").strip()
        for topic in unit.get("Topics") or unit.get("topics") or []:
            name = topic.get("name") if isinstance(topic, dict) else topic
            name = str(name or "").strip()
            key = name.lower()
            if name and key not in seen:
                seen.add(key)
                rows.append({"topic": name, "unit": unit_name})
    return rows


def topics_hash(topics: list[dict]) -> str:
    return hashlib.sha1("\n".join(t["topic"].lower() for t in topics).encode()).hexdigest()[:16]


def paper_year(doc: Document) -> Optional[int]:
    """Best guess at the exam year from the academic year, structured data or title."""
    candidates = [doc.academic_year, doc.title]
    if isinstance(doc.structured_json, dict):
        candidates += [doc.structured_json.get("Year"), doc.structured_json.get("Exam Year"), doc.structured_json.get("year")]
    for value in candidates:
        years = re.findall(r"(?:19|20)\d{2}", str(value or ""))
        if years:
            return max(int(y) for y in years)
    return None


def paper_exam_type(doc: Document) -> Optional[str]:
    for source in (doc.metadata_json, doc.structured_json):
        if isinstance(source, dict) and source.get("exam_type"):
            return str(source["exam_type"])
    return None


def analysis_of(doc: Document, syllabus_hash: str) -> Optional[list[str]]:
    meta = doc.metadata_json if isinstance(doc.metadata_json, dict) else {}
    hits = meta.get("topic_hits")
    if isinstance(hits, dict) and hits.get("syllabus_hash") == syllabus_hash and isinstance(hits.get("topics"), list):
        return [str(t) for t in hits["topics"]]
    return None


def aggregate(papers: list[Document], topics: list[dict], syllabus_hash: str) -> dict:
    """Count how many times each syllabus topic was asked across the analysed papers."""
    by_key = {t["topic"].lower(): t for t in topics}
    counts: dict[str, dict] = {}
    analysed = 0
    for doc in papers:
        hits = analysis_of(doc, syllabus_hash)
        if hits is None:
            continue
        analysed += 1
        year = paper_year(doc)
        for name in hits:
            topic = by_key.get(name.lower())
            if not topic:
                continue
            row = counts.setdefault(topic["topic"], {"topic": topic["topic"], "unit": topic["unit"], "count": 0, "years": []})
            row["count"] += 1
            if year and year not in row["years"]:
                row["years"].append(year)
    rows = sorted(counts.values(), key=lambda r: (-r["count"], r["topic"]))
    for row in rows:
        row["years"].sort(reverse=True)
    return {"papers_analyzed": analysed, "topics": rows}


def _prompt(topics: list[dict], text: Optional[str]) -> str:
    topic_list = "\n".join(f"- {t['topic']}" for t in topics)
    source = f"\n\nQUESTION PAPER TEXT:\n{text[:MAX_TEXT_CHARS]}" if text else "\n\nThe question paper is attached as a PDF."
    return (
        "You are analysing a university exam question paper.\n"
        "For every question (and sub-question) in the paper, decide which ONE topic from the syllabus list below it mainly tests.\n"
        "Use the topic names exactly as written in the list. Skip questions that match no topic.\n"
        "A topic may appear several times if several questions test it.\n"
        'Return ONLY JSON: {"topics": ["<topic>", "<topic>", ...]}\n\n'
        f"SYLLABUS TOPICS:\n{topic_list}{source}"
    )


async def _ask_gemini(topics: list[dict], text: Optional[str], pdf_bytes: Optional[bytes]) -> list[str]:
    from google.genai import types
    from app.services.gemini_service import GEMINI_MODELS, _client, _parse_gemini_response

    contents: list[Any] = [_prompt(topics, text)]
    if not text and pdf_bytes:
        contents.insert(0, types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
    last_error: Optional[Exception] = None
    for model in GEMINI_MODELS[:4]:
        try:
            response = await asyncio.to_thread(
                _client.models.generate_content,
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(temperature=0.1, max_output_tokens=4096),
            )
            parsed = _parse_gemini_response(response.text or "")
            names = parsed.get("topics") if isinstance(parsed, dict) else None
            if isinstance(names, list):
                return [str(n).strip() for n in names if str(n).strip()]
            last_error = ValueError("Gemini returned no topic list")
        except Exception as exc:  # try the next model
            last_error = exc
    raise last_error or ValueError("Gemini failed")


async def _paper_source(doc: Document) -> tuple[Optional[str], Optional[bytes]]:
    """Text when the PDF has a text layer; otherwise the PDF bytes for Gemini to read."""
    text = (doc.extracted_text or "").strip()
    if text:
        return text, None
    meta = doc.metadata_json if isinstance(doc.metadata_json, dict) else {}
    url = doc.cloudinary_url or meta.get("pdf_url")
    if not url or not str(url).startswith("http"):
        return None, None
    import httpx
    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
        response = await client.get(url)
        response.raise_for_status()
        data = response.content
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF"):
        return None, None
    try:
        from app.services.pdf_service import extract_text_from_pdf
        text = (await extract_text_from_pdf(data)).strip()
    except Exception:
        text = ""
    # A page-marker-only result means a scanned paper: let Gemini read the PDF.
    if len(re.sub(r"---\s*PAGE\s*\d+[^\n]*---", "", text).strip()) < 200:
        return None, data
    return text, None


async def analyse_subject(subject_id: str, topics: list[dict], syllabus_hash: str) -> None:
    """Background task: analyse every not-yet-analysed paper of the subject, one at a time.

    The database pool is small, so no connection is held while a PDF downloads or Gemini runs:
    papers are read in one short session and each result is saved in another.
    """
    if subject_id in _running:
        return
    _running.add(subject_id)
    try:
        async with AsyncSessionLocal() as db:
            papers = (await db.execute(
                select(Document).where(
                    Document.subject_id == subject_id,
                    Document.document_type == DocumentTypeEnum.pyq,
                    Document.status.in_(PUBLIC_STATUSES),
                )
            )).scalars().all()
            todo = [d for d in papers if analysis_of(d, syllabus_hash) is None]
            db.expunge_all()

        for paper in todo:
            new_text: Optional[str] = None
            error: Optional[str] = None
            hits: Optional[dict] = None
            try:
                text, pdf_bytes = await _paper_source(paper)
                if not text and not pdf_bytes:
                    hits = {"syllabus_hash": syllabus_hash, "topics": [], "error": "no readable PDF"}
                else:
                    if text and not (paper.extracted_text or "").strip():
                        new_text = text
                    hits = {"syllabus_hash": syllabus_hash, "topics": await _ask_gemini(topics, text, pdf_bytes)}
            except Exception as exc:
                error = str(exc)[:200]

            async with AsyncSessionLocal() as db:
                doc = await db.get(Document, paper.id)
                if doc is None:
                    continue
                meta = dict(doc.metadata_json or {})
                if hits is None:
                    attempts = int(meta.get("topic_hits_attempts") or 0) + 1
                    logger.warning(f"[PYQ insights] paper {doc.id} failed (attempt {attempts}): {error}")
                    if attempts < MAX_ATTEMPTS:
                        meta["topic_hits_attempts"] = attempts
                    else:
                        hits = {"syllabus_hash": syllabus_hash, "topics": [], "error": error}
                if hits is not None:
                    meta["topic_hits"] = hits
                    meta.pop("topic_hits_attempts", None)
                    logger.info(f"[PYQ insights] subject={subject_id} paper={doc.id} topics={len(hits['topics'])}")
                if new_text:
                    doc.extracted_text = new_text
                doc.metadata_json = meta
                flag_modified(doc, "metadata_json")
                await db.commit()
    finally:
        _running.discard(subject_id)


def is_running(subject_id: str) -> bool:
    return subject_id in _running
