"""Stack Overflow provider via official Stack Exchange API v2.3."""

from __future__ import annotations

import datetime as dt
import html
import logging
from typing import Any

from bs4 import BeautifulSoup

from sunnyvale.config import Settings, get_settings
from sunnyvale.formatting import truncate_text
from sunnyvale.http_client import SafeHTTPClient
from sunnyvale.security import wrap_untrusted_content

logger = logging.getLogger("sunnyvale.providers.stackoverflow")

API_BASE = "https://api.stackexchange.com/2.3"


def _html_to_markdownish(raw_html: str) -> str:
    """Convert Stack Overflow HTML body into clean text preserving code blocks."""
    soup = BeautifulSoup(raw_html or "", "lxml")
    for pre in soup.find_all("pre"):
        code_text = pre.get_text()
        pre.replace_with(f"\n```\n{code_text.strip()}\n```\n")
    for code in soup.find_all("code"):
        code.replace_with(f"`{code.get_text()}`")
    text = soup.get_text("\n")
    lines = [line.rstrip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def _ts_to_iso(ts: int | None) -> str | None:
    if not ts:
        return None
    return dt.datetime.fromtimestamp(ts, tz=dt.UTC).strftime("%Y-%m-%d")


class StackOverflowProvider:
    """Read-only Stack Exchange / Stack Overflow API v2.3 adapter."""

    def __init__(self, http: SafeHTTPClient, settings: Settings | None = None) -> None:
        self._http = http
        self._settings = settings or get_settings()

    def _base_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {"site": "stackoverflow"}
        if self._settings.stackexchange_api_key:
            params["key"] = self._settings.stackexchange_api_key
        return params

    async def search_questions(
        self,
        query: str,
        *,
        tags: list[str] | None = None,
        accepted_only: bool = False,
        sort: str = "relevance",
        max_results: int = 10,
    ) -> dict[str, Any]:
        """Search Stack Overflow questions with optional tag filters and accepted-answer filter."""
        max_results = max(1, min(max_results, 20))
        params = self._base_params()
        params.update(
            {
                "q": query,
                "pagesize": max_results,
                "sort": sort if sort in ("relevance", "votes", "activity", "creation") else "relevance",
                "order": "desc",
            }
        )
        if tags:
            params["tagged"] = ";".join(t.strip().lower() for t in tags if t.strip())
        if accepted_only:
            params["accepted"] = "True"

        resp = await self._http.get(
            f"{API_BASE}/search/advanced",
            provider="stackoverflow",
            params=params,
            cache_ttl=1800,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Stack Exchange search failed with HTTP {resp.status_code}")

        data = resp.json()
        items = data.get("items", [])
        questions = []
        for q in items:
            questions.append(
                {
                    "question_id": q.get("question_id"),
                    "title": html.unescape(q.get("title", "")),
                    "score": q.get("score"),
                    "answer_count": q.get("answer_count"),
                    "is_answered": q.get("is_answered"),
                    "accepted_answer_id": q.get("accepted_answer_id"),
                    "tags": q.get("tags", []),
                    "created_date": _ts_to_iso(q.get("creation_date")),
                    "author": (q.get("owner") or {}).get("display_name"),
                    "url": q.get("link"),
                }
            )
        return {
            "provider": "stackoverflow",
            "query": query,
            "tags": tags,
            "quota_remaining": data.get("quota_remaining"),
            "total_returned": len(questions),
            "questions": questions,
        }

    async def get_question(
        self,
        question_id: int,
        *,
        max_answers: int = 3,
        include_comments: bool = True,
        max_chars: int = 14000,
    ) -> dict[str, Any]:
        """Retrieve a question, its accepted answer, top-voted answers, and optional comments."""
        max_answers = max(1, min(max_answers, 10))
        q_params = self._base_params()
        q_params["filter"] = "withbody"

        q_resp = await self._http.get(
            f"{API_BASE}/questions/{question_id}",
            provider="stackoverflow",
            params=q_params,
            cache_ttl=3600,
        )
        if q_resp.status_code != 200:
            raise RuntimeError(f"Stack Exchange question fetch failed (HTTP {q_resp.status_code})")

        q_data = q_resp.json()
        q_items = q_data.get("items", [])
        if not q_items:
            return {"error": f"Stack Overflow question {question_id} not found."}
        q = q_items[0]

        a_params = self._base_params()
        a_params.update(
            {
                "order": "desc",
                "sort": "votes",
                "pagesize": max_answers,
                "filter": "withbody",
            }
        )
        a_resp = await self._http.get(
            f"{API_BASE}/questions/{question_id}/answers",
            provider="stackoverflow",
            params=a_params,
            cache_ttl=3600,
        )
        raw_answers = a_resp.json().get("items", []) if a_resp.status_code == 200 else []

        # Put accepted answer first, then by score
        raw_answers.sort(key=lambda a: (bool(a.get("is_accepted")), a.get("score", 0)), reverse=True)

        comments_list: list[dict[str, Any]] = []
        if include_comments:
            c_params = self._base_params()
            c_params.update({"order": "desc", "sort": "votes", "pagesize": 5, "filter": "withbody"})
            c_resp = await self._http.get(
                f"{API_BASE}/questions/{question_id}/comments",
                provider="stackoverflow",
                params=c_params,
                cache_ttl=3600,
            )
            if c_resp.status_code == 200:
                for c in c_resp.json().get("items", [])[:5]:
                    comments_list.append(
                        {
                            "score": c.get("score"),
                            "author": (c.get("owner") or {}).get("display_name"),
                            "date": _ts_to_iso(c.get("creation_date")),
                            "body": _html_to_markdownish(c.get("body", "")),
                        }
                    )

        url = q.get("link") or f"https://stackoverflow.com/questions/{question_id}"
        parts = [
            f"# {html.unescape(q.get('title', ''))}",
            f"Score: {q.get('score')} | Tags: {', '.join(q.get('tags', []))} | Date: {_ts_to_iso(q.get('creation_date'))}",
            "",
            "## Question",
            _html_to_markdownish(q.get("body", "")),
        ]
        if comments_list:
            parts.append("\n### Top Question Comments")
            for c in comments_list:
                parts.append(f"- ({c['score']} pts, {c['author']}): {c['body']}")

        answers_meta = []
        for idx, ans in enumerate(raw_answers[:max_answers], start=1):
            label = "ACCEPTED ANSWER" if ans.get("is_accepted") else f"Answer #{idx}"
            author = (ans.get("owner") or {}).get("display_name", "unknown")
            date = _ts_to_iso(ans.get("creation_date"))
            parts.append(f"\n## {label} (Score: {ans.get('score')}, by {author}, {date})")
            parts.append(_html_to_markdownish(ans.get("body", "")))
            answers_meta.append(
                {
                    "answer_id": ans.get("answer_id"),
                    "is_accepted": bool(ans.get("is_accepted")),
                    "score": ans.get("score"),
                    "author": author,
                    "date": date,
                }
            )

        rendered, truncated = truncate_text("\n".join(parts), max_chars, source_url=url)
        return {
            "provider": "stackoverflow",
            "question_id": question_id,
            "title": html.unescape(q.get("title", "")),
            "url": url,
            "score": q.get("score"),
            "tags": q.get("tags", []),
            "date": _ts_to_iso(q.get("creation_date")),
            "author": (q.get("owner") or {}).get("display_name"),
            "answers_summary": answers_meta,
            "quota_remaining": q_data.get("quota_remaining"),
            "truncated": truncated,
            "content": wrap_untrusted_content(rendered, url, "stackoverflow"),
        }
