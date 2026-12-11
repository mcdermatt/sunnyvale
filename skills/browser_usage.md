# Skill: Browser Usage

Use Sunnyvale's isolated Playwright browser tools (`/mcp/browser` or `full` profile) **only** when static HTTP retrieval (`read_webpage`) cannot access JavaScript-rendered content or interactive UI state.

## Recommended Workflow
1. **Navigate & inspect structure**:
   - Call `browser_navigate(url)` — returns the structured ARIA accessibility tree (compact and ideal for text-only models).
   - Call `browser_read_page()` if you need plain rendered text, or `browser_scroll("down")` to load additional content.
2. **Read-only by default**:
   - The browser uses an isolated profile (`data/browser_profile/`) with zero access to personal cookies or passwords.
   - `browser_fill` and clicks on submit/login/purchase/upload controls are blocked unless `SUNNYVALE_BROWSER_ALLOW_WRITES=true` is explicitly enabled with user approval.
   - Never attempt CAPTCHA solving or anti-bot evasion.
3. **Screenshots**:
   - Call `browser_screenshot(filename)` to save visual evidence inside `data/downloads/`.
