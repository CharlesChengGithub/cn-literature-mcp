"""
中文文献验证 MCP Server (Chinese Literature Verification)
=========================================================
Uses NCPSSD (国家哲学社会科学文献中心) with multi-strategy search.
Covers 2400+ Chinese social science journals including CSSCI core journals.
Free, open-access, no API key required.

Verification uses 3 search strategies on NCPSSD + Crossref fallback:
  1. Title search (exact)
  2. Author + journal combined search
  3. Short keyword search (core phrases)

Usage with Claude Code:
  claude mcp add cn-literature -s user -- python C:\\tools\\cn-literature-mcp\\server.py
"""

import asyncio
import json
import re
import logging
from typing import Any
from difflib import SequenceMatcher

import httpx
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("cn-literature-mcp")

# ---------------------------------------------------------------------------
# Constants & helpers
# ---------------------------------------------------------------------------

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "X-Requested-With": "XMLHttpRequest",
}

NCPSSD_SEARCH_URL = "https://www.ncpssd.cn/searchHandler/search"
CROSSREF_API_URL = "https://api.crossref.org/works"

NCPSSD_FIELD_MAP = {
    "title":    "IKTE",
    "keyword":  "IKST",
    "author":   "creator",
    "journal":  "CNEM",
    "abstract": "IKRK",
    "fund":     "IMBE",
    "org":      "IKIS",
}

_ALL_SEARCH_CODES = ["IKTE", "IKST", "IKRK"]


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text) if text else ""


def _build_ncpssd_query(field: str, term: str) -> str:
    if field == "all":
        parts = [f'{code}="{term}"' for code in _ALL_SEARCH_CODES]
        return "(" + " OR ".join(parts) + ")"
    code = NCPSSD_FIELD_MAP.get(field, "IKTE")
    return f'{code}="{term}"'


def _build_combined_query(**kwargs) -> str:
    """Build NCPSSD query combining multiple fields with AND."""
    parts = []
    for field, value in kwargs.items():
        if value:
            code = NCPSSD_FIELD_MAP.get(field, field)
            parts.append(f'{code}="{value}"')
    if not parts:
        return ""
    return "(" + " AND ".join(parts) + ")"


def _parse_article(row: dict) -> dict:
    issn = row.get("issn") or row.get("issn_auto") or ""
    if issn in ("None", "null"):
        issn = ""
    return {
        "id": row.get("id") or row.get("data_id"),
        "title": _strip_html(row.get("title", "")),
        "title_en": row.get("title_en") or "",
        "authors": _strip_html(row.get("creator", "")),
        "authors_en": row.get("author_en") or "",
        "journal": row.get("cbw_name") or "",
        "journal_en": row.get("ik_cbw_name_e") or "",
        "year": row.get("years") or "",
        "date": (row.get("date") or "")[:10],
        "issn": issn,
        "doi": row.get("doi") or "",
        "keywords": _strip_html(row.get("subject", "")),
        "keywords_en": row.get("keyword_en") or "",
        "abstract": _strip_html(row.get("remark", "")),
        "abstract_en": row.get("remark_en") or "",
        "institutions": _strip_html(row.get("institutions", "")),
        "pages": f'{row.get("beginpage", "")}-{row.get("endpage", "")}'
                 if row.get("beginpage") else "",
        "fund": row.get("imburse") or "",
        "clc": row.get("class") or "",
        "source": "NCPSSD",
        "url": f'https://www.ncpssd.cn/Literature/articleinfo?id={row.get("id", "")}'
               f'&type=journalArticle' if row.get("id") else "",
    }


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    punct = r'[^\w\u4e00-\u9fff\u3400-\u4dbf]'
    a_clean = re.sub(punct, '', a).lower()
    b_clean = re.sub(punct, '', b).lower()
    if not a_clean or not b_clean:
        return 0.0
    return SequenceMatcher(None, a_clean, b_clean).ratio()


def _score_candidate(
    title: str,
    author: str,
    year: str,
    journal: str,
    candidate: dict,
) -> float:
    """Score a candidate record against the query (0-1)."""
    cand_title = candidate.get("title", "")
    cand_title_en = candidate.get("title_en", "")
    title_sim = max(
        _similarity(title, cand_title),
        _similarity(title, cand_title_en) if cand_title_en else 0.0,
    )
    score = title_sim * 0.6

    if author:
        author_parts = re.split(r"[;,，；、\s]+", author)
        author_parts = [a.strip() for a in author_parts if a.strip()]
        cand_authors = candidate.get("authors", "") + " " + candidate.get("authors_en", "")
        cand_authors_clean = re.sub(r"\[\d+\]", "", cand_authors)
        author_found = sum(1 for a in author_parts if a in cand_authors_clean)
        author_ratio = author_found / max(len(author_parts), 1)
        score += author_ratio * 0.2

    if year and candidate.get("year"):
        if str(year) == str(candidate["year"]):
            score += 0.1

    if journal:
        cand_journal = candidate.get("journal", "")
        cand_journal_en = candidate.get("journal_en", "")
        j_sim = max(
            _similarity(journal, cand_journal),
            _similarity(journal, cand_journal_en) if cand_journal_en else 0.0,
        )
        score += j_sim * 0.1

    return score


# ---------------------------------------------------------------------------
# Core search functions
# ---------------------------------------------------------------------------

async def _raw_ncpssd_search(search_str: str, page_size: int = 10) -> list[dict]:
    """Low-level NCPSSD search, returns parsed articles."""
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.post(
                NCPSSD_SEARCH_URL,
                data={
                    "search": search_str,
                    "pageNum": 1,
                    "pageSize": page_size,
                    "sort": "",
                    "sType": "0",
                },
                headers=HEADERS,
            )
            resp.raise_for_status()
            data = resp.json()
        inner = data.get("data", {})
        rows = inner.get("rows", [])
        return [_parse_article(r) for r in rows]
    except Exception as e:
        logger.warning(f"NCPSSD search failed: {e}")
        return []


async def search_ncpssd(
    query: str,
    field: str = "all",
    page: int = 1,
    page_size: int = 10,
) -> dict:
    """Public search function for the search_chinese_literature tool."""
    search_str = _build_ncpssd_query(field, query)
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.post(
                NCPSSD_SEARCH_URL,
                data={
                    "search": search_str,
                    "pageNum": page,
                    "pageSize": page_size,
                    "sort": "",
                    "sType": "0",
                },
                headers=HEADERS,
            )
            resp.raise_for_status()
            data = resp.json()
        inner = data.get("data", {})
        rows = inner.get("rows", [])
        return {
            "total": inner.get("total", 0),
            "page": page,
            "page_size": page_size,
            "articles": [_parse_article(r) for r in rows],
        }
    except Exception as e:
        return {"total": 0, "page": page, "page_size": page_size, "articles": [], "error": str(e)}


async def search_crossref_chinese(query: str, rows: int = 5) -> list[dict]:
    """Search Crossref (limited Chinese coverage, but some CSSCI journals have DOIs)."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                CROSSREF_API_URL,
                params={"query": query, "rows": rows},
                headers={"User-Agent": "CNLitMCP/1.0 (mailto:research@example.com)"},
            )
            if resp.status_code != 200:
                return []
            items = resp.json().get("message", {}).get("items", [])
    except Exception:
        return []

    results = []
    for item in items:
        results.append({
            "title": (item.get("title") or [""])[0],
            "authors": "; ".join(
                f'{a.get("family", "")} {a.get("given", "")}'.strip()
                for a in item.get("author", [])
            ),
            "journal": " / ".join(item.get("container-title", [])),
            "year": str(
                (item.get("published-print") or item.get("published-online") or {})
                .get("date-parts", [[""]])[0][0]
            ),
            "doi": item.get("DOI", ""),
            "source": "Crossref",
            "url": item.get("URL", ""),
        })
    return results


async def _multi_strategy_search(
    title: str,
    author: str = "",
    year: str = "",
    journal: str = "",
) -> list[dict]:
    """Search NCPSSD using multiple strategies to maximize recall.

    Strategy 1: Title search (exact)
    Strategy 2: Author + journal combined search
    Strategy 3: Shortened title keywords
    """
    all_articles = []
    seen_ids = set()

    def _add_unique(articles: list[dict]):
        for art in articles:
            aid = art.get("id")
            if aid and aid not in seen_ids:
                seen_ids.add(aid)
                all_articles.append(art)

    # Strategy 1: Title search
    q1 = _build_ncpssd_query("title", title)
    arts1 = await _raw_ncpssd_search(q1, page_size=15)
    _add_unique(arts1)

    # Strategy 2: Author + journal (if provided)
    if author and journal:
        first_author = re.split(r"[;,，；、\s]+", author)[0].strip()
        if first_author:
            q2 = _build_combined_query(author=first_author, journal=journal)
            if q2:
                arts2 = await _raw_ncpssd_search(q2, page_size=20)
                _add_unique(arts2)

    # Strategy 3: Author-only search (if author provided but strategy 2 failed)
    if author and len(all_articles) <= 2:
        first_author = re.split(r"[;,，；、\s]+", author)[0].strip()
        if first_author:
            q3 = _build_ncpssd_query("author", first_author)
            arts3 = await _raw_ncpssd_search(q3, page_size=20)
            _add_unique(arts3)

    # Strategy 4: Shortened title keywords
    if len(all_articles) <= 2 and len(title) > 8:
        core = re.sub(r"[的了与和及其在对之中——：:""\"\"（）()]", "", title)
        if len(core) >= 4:
            q4 = _build_ncpssd_query("title", core[:15])
            arts4 = await _raw_ncpssd_search(q4, page_size=10)
            _add_unique(arts4)

    return all_articles


async def verify_reference(
    title: str,
    author: str = "",
    year: str = "",
    journal: str = "",
) -> dict:
    """Verify whether a Chinese reference actually exists.

    Multi-strategy NCPSSD search + Crossref fallback.
    """
    # Multi-strategy NCPSSD search
    articles = await _multi_strategy_search(title, author, year, journal)

    # Score all candidates
    best_match = None
    best_score = 0.0
    for art in articles:
        score = _score_candidate(title, author, year, journal, art)
        if score > best_score:
            best_score = score
            best_match = art

    # Track which strategies found results
    strategies_tried = ["title_search"]
    if author and journal:
        strategies_tried.append("author_journal_combined")
    if author:
        strategies_tried.append("author_search")
    strategies_tried.append("keyword_search")

    # Crossref fallback
    crossref_match = None
    if best_score < 0.8:
        cr_results = await search_crossref_chinese(title, rows=3)
        for cr in cr_results:
            cr_sim = _similarity(title, cr["title"])
            if cr_sim > 0.7:
                crossref_match = cr
                if best_score < cr_sim * 0.6:
                    best_score = max(best_score, cr_sim * 0.5)
                break

    # Build verdict
    if best_score >= 0.8:
        verdict = "VERIFIED"
        confidence = "high"
        note = "在NCPSSD中找到高度匹配的文献记录，该文献确认存在。"
    elif best_score >= 0.5:
        verdict = "LIKELY_EXISTS"
        confidence = "medium"
        note = "找到部分匹配的记录，文献很可能存在，但建议人工核实标题/作者细节。"
    elif best_score > 0.3:
        verdict = "UNCERTAIN"
        confidence = "low"
        note = "找到低度匹配记录，无法确认。可能是标题有出入，或NCPSSD未收录该文献。"
    else:
        verdict = "NOT_FOUND"
        confidence = "low"
        note = (
            "NCPSSD多策略搜索（标题/作者/关键词）均未找到匹配记录。"
            "注意：NCPSSD覆盖不完整，NOT_FOUND不等于文献虚构。"
            "如需确认，请在知网(CNKI)手动验证。"
        )

    if crossref_match:
        note += " Crossref中找到可能匹配的记录。"

    report = {
        "query": {"title": title, "author": author, "year": year, "journal": journal},
        "verdict": verdict,
        "confidence": confidence,
        "score": round(best_score, 3),
        "best_match": best_match,
        "crossref_match": crossref_match,
        "candidates_found": len(articles),
        "strategies_tried": strategies_tried,
        "note": note,
    }
    return report


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------

app = Server("cn-literature")


@app.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="search_chinese_literature",
            description=(
                "搜索中文学术文献 (Search Chinese academic literature). "
                "Uses NCPSSD (国家哲学社会科学文献中心), covering 2400+ "
                "Chinese social science journals including CSSCI core journals. "
                "Returns title, authors, journal, year, abstract, keywords, ISSN, etc."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (Chinese or English). "
                                       "E.g. '处置效应', 'disposition effect'",
                    },
                    "field": {
                        "type": "string",
                        "enum": ["all", "title", "keyword", "author",
                                 "journal", "abstract", "org", "fund"],
                        "default": "all",
                        "description": "Search field: 'all' (default), 'title' (题名), "
                                       "'keyword' (关键词), 'author' (作者), "
                                       "'journal' (期刊名), 'abstract' (摘要), "
                                       "'org' (机构), 'fund' (基金项目)",
                    },
                    "page": {
                        "type": "integer",
                        "default": 1,
                        "description": "Page number (1-based)",
                    },
                    "page_size": {
                        "type": "integer",
                        "default": 10,
                        "description": "Results per page (max 20)",
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="verify_chinese_reference",
            description=(
                "验证中文文献引用是否真实存在 (Verify a Chinese literature reference). "
                "Uses multi-strategy NCPSSD search (title / author+journal / keywords) "
                "plus Crossref fallback. Returns verdict: "
                "VERIFIED / LIKELY_EXISTS / UNCERTAIN / NOT_FOUND. "
                "IMPORTANT: NOT_FOUND means not in NCPSSD, which has incomplete coverage. "
                "Always verify critical NOT_FOUND results manually on CNKI."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Article title (Chinese preferred). "
                                       "E.g. '中国股市处置效应的实证分析'",
                    },
                    "author": {
                        "type": "string",
                        "description": "Author name(s), optional but recommended. "
                                       "E.g. '赵学军;王永宏'",
                    },
                    "year": {
                        "type": "string",
                        "description": "Publication year, optional. E.g. '2001'",
                    },
                    "journal": {
                        "type": "string",
                        "description": "Journal name, optional but recommended. "
                                       "E.g. '金融研究'",
                    },
                },
                "required": ["title"],
            },
        ),
        Tool(
            name="batch_verify_references",
            description=(
                "批量验证多条中文文献引用 (Batch verify multiple Chinese references). "
                "Uses multi-strategy search for each reference. "
                "Input a JSON array of references. Returns verification results for all."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "references": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "author": {"type": "string", "default": ""},
                                "year": {"type": "string", "default": ""},
                                "journal": {"type": "string", "default": ""},
                            },
                            "required": ["title"],
                        },
                        "description": "Array of references to verify",
                    },
                },
                "required": ["references"],
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    try:
        if name == "search_chinese_literature":
            result = await search_ncpssd(
                query=arguments["query"],
                field=arguments.get("field", "all"),
                page=arguments.get("page", 1),
                page_size=min(arguments.get("page_size", 10), 20),
            )
            return [TextContent(
                type="text",
                text=json.dumps(result, ensure_ascii=False, indent=2),
            )]

        elif name == "verify_chinese_reference":
            result = await verify_reference(
                title=arguments["title"],
                author=arguments.get("author", ""),
                year=arguments.get("year", ""),
                journal=arguments.get("journal", ""),
            )
            return [TextContent(
                type="text",
                text=json.dumps(result, ensure_ascii=False, indent=2),
            )]

        elif name == "batch_verify_references":
            refs = arguments["references"]
            results = []
            for ref in refs:
                r = await verify_reference(
                    title=ref["title"],
                    author=ref.get("author", ""),
                    year=ref.get("year", ""),
                    journal=ref.get("journal", ""),
                )
                results.append(r)
                await asyncio.sleep(0.5)

            summary = {
                "total": len(results),
                "verified": sum(1 for r in results if r["verdict"] == "VERIFIED"),
                "likely": sum(1 for r in results if r["verdict"] == "LIKELY_EXISTS"),
                "uncertain": sum(1 for r in results if r["verdict"] == "UNCERTAIN"),
                "not_found": sum(1 for r in results if r["verdict"] == "NOT_FOUND"),
                "details": results,
            }
            return [TextContent(
                type="text",
                text=json.dumps(summary, ensure_ascii=False, indent=2),
            )]

        else:
            return [TextContent(type="text", text=f"Unknown tool: {name}")]

    except Exception as e:
        logger.exception("Tool call failed")
        return [TextContent(
            type="text",
            text=json.dumps({"error": str(e)}, ensure_ascii=False),
        )]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
