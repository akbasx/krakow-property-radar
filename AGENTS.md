# AGENTS.md

These rules apply to all future Codex work in this repository.

- Always read this file before changing code.
- Prefer small, incremental changes.
- Do not implement unrelated features.
- Do not expose or commit secrets.
- Never commit `.env`.
- Never bypass anti-bot protections or access restrictions.
- Use official APIs or feeds when available.
- Only use compliant public access methods.
- Never bypass CAPTCHA, WAF, login restrictions, anti-bot measures, or rate limits.
- Never implement scraping against a source whose terms prohibit automated extraction.
- Do not treat `robots.txt` as overriding contractual usage restrictions.
- Prefer official APIs, feeds, or user-authorized email alerts when available.
- Document a short access and compliance note before implementing each real source.
- If a source's compliance is uncertain, stop that adapter's implementation until reviewed.
- Keep source adapters independent from one another.
- Normalize all portal data into a shared internal model.
- Avoid breaking existing tests.
- Run tests and lint after meaningful changes.
- Explain important architecture decisions.
- Do not add unnecessary dependencies.
