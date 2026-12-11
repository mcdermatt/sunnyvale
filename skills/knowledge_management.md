# Skill: Knowledge Management

Sunnyvale maintains a durable SQLite + FTS5 knowledge base (`data/knowledge/knowledge.sqlite`) that persists across server restarts and is separate from temporary HTTP caches.

## When to Save Knowledge
- Verified robotics/engineering decisions (e.g. Wheatley/Woodhouse sensor calibration, SLAM parameters, hardware quirks).
- Distilled summaries of important scientific papers with DOIs/arXiv IDs.
- Hard-won debugging solutions and version-specific API caveats.

## Recommended Workflow
1. **Check existing memory first**: Call `knowledge_search(query, tags=...)` or `knowledge_list(tag=...)` before re-researching a topic.
2. **Save cleanly**: Call `knowledge_save(title, content, tags=[...], source_url=..., source_type=...)` with concise, self-contained facts and provenance.
3. **Retrieve full record**: Call `knowledge_get(record_id)` to read the complete entry.
4. **Safe deletion**: Inspect with `knowledge_get(record_id)` first; deletion requires `knowledge_delete(record_id, confirm=True)`.
