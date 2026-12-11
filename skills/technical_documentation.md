# Skill: Technical Documentation

Always prioritize official, version-specific documentation over third-party blog posts or stale training memory.

## Recommended Workflow
1. **One-step lookup**:
   - Call `docs_lookup(library="pydantic", topic="field_validator", version="2.x")` — this automatically queries Context7 first and falls back to official documentation websites if needed.
2. **Two-step precise lookup**:
   - Call `docs_resolve_library(library_name)` to inspect exact Context7 library IDs and available versions.
   - Call `docs_query(library_id, query, version=...)` to retrieve targeted API references and code examples.
3. **Verify against source**:
   - When an API is brand new or undocumented, check the library's official GitHub repository via `github_repo_info` and `github_get_file` (read-only).
