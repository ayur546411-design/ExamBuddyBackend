"""
YouTube video suggestions for a subject, unit by unit, from its syllabus.

For each unit, the "agent" picks the best lecture videos for that unit's topics:
  1. Build a search query from the subject and the unit's topics.
  2. With YOUTUBE_API_KEY set: search YouTube (India, safe search, embeddable videos),
     fetch duration and views, drop Shorts, then ask Gemini to pick the videos that best
     cover the unit's topics for an exam (falling back to a views-based pick).
  3. Without a key: return a ready YouTube search link for the unit instead.

The result is stored on the subject's syllabus document (metadata_json["video_suggestions"])
with a hash of the syllabus, and rebuilt when the syllabus changes or after REFRESH_DAYS.
No database connection is held while YouTube or Gemini is called (the pool is small).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import Any, Optional
from urllib.parse import quote_plus

import httpx
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.models.document import Document, DocumentTypeEnum

logger = logging.getLogger(__name__)

PUBLIC_STATUSES = ("active", "published")
META_KEY = "video_suggestions"
REFRESH_DAYS = 14
PER_UNIT = 3
MAX_UNITS = 10
MIN_SECONDS = 4 * 60          # anything shorter is a Short or a teaser
YT_API = "https://www.googleapis.com/youtube/v3"

_running: set[str] = set()


def syllabus_units(structured_json: Any) -> list[dict]:
    """[{unit, topics:[...]}] from a syllabus Units/Topics payload."""
    if not isinstance(structured_json, dict):
        return []
    raw = structured_json.get("Units") or structured_json.get("units") or []
    units: list[dict] = []
    for index, unit in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(unit, dict):
            continue
        name = str(unit.get("Unit Name") or unit.get("name") or f"Unit {index + 1}").strip()
        topics = []
        for topic in unit.get("Topics") or unit.get("topics") or []:
            t = topic.get("name") if isinstance(topic, dict) else topic
            t = str(t or "").strip()
            if t:
                topics.append(t)
        if topics or name:
            units.append({"unit": name, "topics": topics})
    return units[:MAX_UNITS]


def units_hash(units: list[dict]) -> str:
    text = "\n".join(u["unit"].lower() + ":" + "|".join(t.lower() for t in u["topics"]) for u in units)
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def _clean(text: str) -> str:
    text = re.sub(r"(?i)^unit\s*[-–:]?\s*[ivx\d]+\s*[-–:.]?\s*", "", text)   # "Unit 2: " prefixes
    return re.sub(r"\s+", " ", text).strip(" -–:.")


def search_query(subject_name: str, unit: dict) -> str:
    """Short, exam-style query: subject + unit title + first topics (YouTube likes short queries)."""
    parts = [_clean(subject_name)]
    title = _clean(unit["unit"])
    if title and not re.fullmatch(r"(?i)unit\s*\d*", unit["unit"].strip()):
        parts.append(title)
    for topic in unit["topics"]:
        if len(" ".join(parts)) > 70:
            break
        topic = _clean(topic)
        if topic and topic.lower() not in " ".join(parts).lower():
            parts.append(topic)
    return " ".join(parts)[:100] + " lecture"


def search_url(query: str) -> str:
    return "https://www.youtube.com/results?search_query=" + quote_plus(query)


def parse_duration(value: str) -> int:
    """ISO 8601 'PT1H2M3S' -> seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def stored(doc: Document, current_hash: str) -> Optional[dict]:
    data = (doc.metadata_json or {}).get(META_KEY)
    if not isinstance(data, dict) or data.get("syllabus_hash") != current_hash:
        return None
    return data


def is_stale(data: dict) -> bool:
    if data.get("source") == "search" and settings.YOUTUBE_API_KEY:
        return True   # a key was added since: upgrade links to real videos
    return time.time() - float(data.get("built_at") or 0) > REFRESH_DAYS * 86400


async def _youtube_candidates(client: httpx.AsyncClient, query: str) -> list[dict]:
    key = settings.YOUTUBE_API_KEY
    found = (await client.get(f"{YT_API}/search", params={
        "key": key, "part": "snippet", "type": "video", "q": query, "maxResults": 10,
        "regionCode": "IN", "safeSearch": "strict", "videoEmbeddable": "true", "relevanceLanguage": "en",
    })).raise_for_status().json()
    ids = [item["id"]["videoId"] for item in found.get("items", []) if item.get("id", {}).get("videoId")]
    if not ids:
        return []
    details = (await client.get(f"{YT_API}/videos", params={
        "key": key, "part": "snippet,contentDetails,statistics", "id": ",".join(ids),
    })).raise_for_status().json()
    out = []
    for item in details.get("items", []):
        seconds = parse_duration(item.get("contentDetails", {}).get("duration", ""))
        if seconds < MIN_SECONDS:
            continue
        sn = item.get("snippet", {})
        thumbs = sn.get("thumbnails", {})
        thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url")
        out.append({
            "video_id": item["id"],
            "title": sn.get("title", ""),
            "channel": sn.get("channelTitle", ""),
            "duration_sec": seconds,
            "views": int(item.get("statistics", {}).get("viewCount") or 0),
            "published_at": sn.get("publishedAt"),
            "thumbnail": thumb or f"https://i.ytimg.com/vi/{item['id']}/hqdefault.jpg",
            "url": f"https://www.youtube.com/watch?v={item['id']}",
        })
    return out


def _fallback_pick(candidates: list[dict]) -> list[dict]:
    return sorted(candidates, key=lambda v: -v["views"])[:PER_UNIT]


async def _gemini_pick(subject_name: str, unit: dict, candidates: list[dict]) -> list[dict]:
    """Ask Gemini which candidates best teach this unit for an exam. Returns picked videos with a reason."""
    from google.genai import types
    from app.services.gemini_service import GEMINI_MODELS, _client, _parse_gemini_response

    listing = "\n".join(
        f"{i}. {v['title']} | {v['channel']} | {v['duration_sec'] // 60} min | {v['views']} views"
        for i, v in enumerate(candidates)
    )
    prompt = (
        "You help a university student find YouTube lectures for one syllabus unit.\n"
        f"Subject: {subject_name}\nUnit: {unit['unit']}\nTopics: {', '.join(unit['topics'][:25])}\n\n"
        f"Candidate videos (index. title | channel | length | views):\n{listing}\n\n"
        f"Pick up to {PER_UNIT} videos that best teach these topics for an exam. Prefer clear full lectures or "
        "one-shot revisions that cover several of the topics; skip videos about a different subject, "
        "music, news, or clickbait. Give a short reason (max 12 words) naming the topics each covers.\n"
        'Return ONLY JSON: {"picks": [{"index": 0, "why": "..."}]}'
    )
    for model in GEMINI_MODELS[:3]:
        try:
            response = await asyncio.to_thread(
                _client.models.generate_content, model=model, contents=[prompt],
                config=types.GenerateContentConfig(temperature=0.1, max_output_tokens=1024),
            )
            parsed = _parse_gemini_response(response.text or "")
            picks = parsed.get("picks") if isinstance(parsed, dict) else None
            if isinstance(picks, list):
                chosen, seen = [], set()
                for p in picks:
                    try:
                        i = int(p.get("index"))
                    except Exception:
                        continue
                    if 0 <= i < len(candidates) and i not in seen:
                        seen.add(i)
                        chosen.append({**candidates[i], "why": str(p.get("why") or "")[:120]})
                if chosen:
                    return chosen[:PER_UNIT]
        except Exception as exc:
            logger.warning(f"[Videos] Gemini pick failed on {model}: {exc}")
    return _fallback_pick(candidates)


async def build(subject_name: str, units: list[dict]) -> dict:
    """Suggestions for every unit. Never raises for one bad unit."""
    out_units = []
    use_api = bool(settings.YOUTUBE_API_KEY)
    async with httpx.AsyncClient(timeout=15) as client:
        for unit in units:
            query = search_query(subject_name, unit)
            row = {"unit": unit["unit"], "topics": unit["topics"][:12], "query": query,
                   "search_url": search_url(query), "videos": []}
            if use_api:
                try:
                    candidates = await _youtube_candidates(client, query)
                    if candidates:
                        row["videos"] = await _gemini_pick(subject_name, unit, candidates)
                except Exception as exc:
                    logger.warning(f"[Videos] YouTube search failed for '{query}': {exc}")
            out_units.append(row)
    return {"source": "youtube" if use_api else "search", "built_at": time.time(), "units": out_units}


async def build_and_store(subject_id: str, syllabus_doc_id: str, subject_name: str, units: list[dict], syllabus_hash: str) -> None:
    if subject_id in _running:
        return
    _running.add(subject_id)
    try:
        result = await build(subject_name, units)
        result["syllabus_hash"] = syllabus_hash
        async with AsyncSessionLocal() as db:
            doc = await db.get(Document, syllabus_doc_id)
            if doc is None:
                return
            meta = dict(doc.metadata_json or {})
            meta[META_KEY] = result
            doc.metadata_json = meta
            flag_modified(doc, "metadata_json")
            await db.commit()
        logger.info(f"[Videos] subject={subject_id} source={result['source']} units={len(result['units'])}")
    except Exception as exc:
        logger.warning(f"[Videos] build failed for subject {subject_id}: {exc}")
    finally:
        _running.discard(subject_id)


def is_running(subject_id: str) -> bool:
    return subject_id in _running


def search_only(units: list[dict], subject_name: str) -> list[dict]:
    """Instant answer while the real suggestions are being built."""
    return [
        {"unit": u["unit"], "topics": u["topics"][:12], "query": (q := search_query(subject_name, u)),
         "search_url": search_url(q), "videos": []}
        for u in units
    ]
