# Instructions for contributors and coding agents

- **Keep [docs/architecture.md](docs/architecture.md) current.** A change of a mechanism it
  describes (call status polling and push, call control, talk, push messages, events, ISAPI,
  unlocking, login and CAPTCHA, log redaction, testing, releases) updates the document in the same
  commit. A change made in the `hikconnect` library updates it in the commit which bumps the
  required library version.
- Read the section of docs/architecture.md about the mechanism before changing it. It records the
  reasons and the maintainer's decisions, e.g. the call status states are a public API.
- Never call the real Hik-Connect API. Do not run `tests/test_manual.py` of the library.
- Logs are posted in public issues, follow "Log redaction" of docs/architecture.md.
