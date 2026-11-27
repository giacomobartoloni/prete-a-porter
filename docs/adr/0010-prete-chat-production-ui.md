---
status: accepted
agent: codex
---

# ADR-010: Make prete-chat the production chat

Production users will use prete-chat as the single chat interface at the public chat hostname. The default Compose stack will start it, while the legacy Next.js frontend, OpenWebUI, and LibreChat remain explicit development or rollback options with separate data stores. This favors a consistent production experience while preserving the other clients for local evaluation; existing accounts and conversations will not be migrated.
