# Skill: Scientific Research

Use Sunnyvale's scientific literature and PDF tools for robotics, SLAM, LiDAR, computer vision, state estimation, machine learning, and neural rendering research.

## Recommended Workflow
1. **Multi-database discovery**:
   - Call `science_search(query, sources=["arxiv", "openalex", "semantic_scholar", "crossref"], year_from=...)` or `research_science(query)` to get deduplicated papers with DOIs, arXiv IDs, citation counts, and open-access PDF URLs.
2. **Metadata & Citation Graph**:
   - Resolve a specific DOI or arXiv ID with `science_paper_details(identifier)`.
   - Trace foundational works (`kind="references"`), follow-up work (`kind="citations"`), or related papers (`kind="related"`) using `science_paper_graph(identifier, kind=...)`.
3. **Efficient PDF Reading**:
   - Inspect structure first with `pdf_inspect(pdf_url)` to see page count and table of contents.
   - Extract only the needed pages or sections with `pdf_extract_pages(pdf_url, start_page=1, end_page=2)` or `section_title="Method"`. Never dump an entire 20-page PDF unnecessarily.
4. **Attribution**:
   - Always report title, authors, year, venue, DOI/arXiv ID, and source URL.
