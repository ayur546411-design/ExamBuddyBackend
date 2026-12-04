import time

import pytest

from app.services import video_suggestions as vs

SYLLABUS = {"Units": [
    {"Unit Name": "Unit 1: Introduction to DBMS", "Topics": ["Data models", "Schema", {"name": "ER diagram"}]},
    {"Unit Name": "Unit 2", "Topics": ["Normalization", "1NF", "2NF", "3NF", "BCNF"]},
    "junk",
]}


def test_units_and_queries():
    units = vs.syllabus_units(SYLLABUS)
    assert [u["unit"] for u in units] == ["Unit 1: Introduction to DBMS", "Unit 2"]
    assert units[0]["topics"] == ["Data models", "Schema", "ER diagram"]
    q1 = vs.search_query("Database Management Systems", units[0])
    assert q1.startswith("Database Management Systems Introduction to DBMS") and q1.endswith(" lecture")
    q2 = vs.search_query("Database Management Systems", units[1])
    assert "Unit 2" not in q2 and "Normalization" in q2
    assert vs.search_url("a b&c") == "https://www.youtube.com/results?search_query=a+b%26c"
    assert vs.units_hash(units) == vs.units_hash(vs.syllabus_units(SYLLABUS))


def test_parse_duration():
    assert vs.parse_duration("PT1H2M3S") == 3723
    assert vs.parse_duration("PT45S") == 45
    assert vs.parse_duration("bad") == 0


def test_staleness(monkeypatch):
    monkeypatch.setattr(vs.settings, "YOUTUBE_API_KEY", "")
    assert not vs.is_stale({"source": "search", "built_at": time.time()})
    assert vs.is_stale({"source": "youtube", "built_at": time.time() - 15 * 86400})
    monkeypatch.setattr(vs.settings, "YOUTUBE_API_KEY", "k")
    assert vs.is_stale({"source": "search", "built_at": time.time()})


@pytest.mark.asyncio
async def test_build_without_key_gives_search_links(monkeypatch):
    monkeypatch.setattr(vs.settings, "YOUTUBE_API_KEY", "")
    out = await vs.build("DBMS", vs.syllabus_units(SYLLABUS))
    assert out["source"] == "search"
    assert all(u["videos"] == [] and u["search_url"].startswith("https://www.youtube.com/results") for u in out["units"])


@pytest.mark.asyncio
async def test_build_with_key_uses_agent_pick_and_survives_errors(monkeypatch):
    monkeypatch.setattr(vs.settings, "YOUTUBE_API_KEY", "k")
    vid = {"video_id": "abcdefghijk", "title": "Normalization one shot", "channel": "Gate Smashers",
           "duration_sec": 1800, "views": 10, "thumbnail": "t", "url": "u"}
    calls = []

    async def fake_candidates(client, query):
        calls.append(query)
        if "Introduction" in query:
            raise RuntimeError("quota")
        return [vid]

    async def fake_pick(subject, unit, candidates):
        return [{**candidates[0], "why": "covers 1NF to BCNF"}]

    monkeypatch.setattr(vs, "_youtube_candidates", fake_candidates)
    monkeypatch.setattr(vs, "_gemini_pick", fake_pick)
    out = await vs.build("DBMS", vs.syllabus_units(SYLLABUS))
    assert out["source"] == "youtube" and len(calls) == 2
    assert out["units"][0]["videos"] == []            # failed unit still has its search link
    assert out["units"][1]["videos"][0]["why"] == "covers 1NF to BCNF"


def test_fallback_pick_prefers_views():
    c = [{"views": 5}, {"views": 50}, {"views": 1}, {"views": 20}]
    assert [v["views"] for v in vs._fallback_pick(c)] == [50, 20, 5]
