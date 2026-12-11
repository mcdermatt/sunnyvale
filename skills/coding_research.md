# Skill: Coding Research

Use Sunnyvale's coding tools to debug errors, evaluate open-source libraries, and verify API usage.

## Recommended Workflow
1. **Combined coding search**:
   - Call `research_coding(query, language="python")` to search Stack Overflow, GitHub, and the web concurrently.
2. **Stack Overflow**:
   - Use `stackoverflow_search(query, tags=["python", "ros2"], accepted_only=True)` to find vetted solutions.
   - Call `stackoverflow_question(question_id)` to read the accepted answer, top-voted answers, code blocks, and comments. Check dates and scores to avoid outdated patterns.
3. **GitHub (Read-Only)**:
   - Search repositories (`github_search_repos`), issues/PRs (`github_search_issues`), and read files/READMEs (`github_get_file`).
   - Note: `github_search_code` requires `GITHUB_TOKEN` to be configured in `.env`.
   - Never execute external code blindly; inspect and adapt safely.
