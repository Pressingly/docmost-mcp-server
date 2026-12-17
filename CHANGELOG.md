# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [26.12.1] - 2026-12-17

### Security

- The OIDC client id and the Cognito user pool id are masked as `<redacted>` in every log line, FastMCP's
  included, and the startup line names the deployment by its namespace hash instead
  ([FOSS-881](https://pm.moneta.askii.ai/moneta/browse/FOSS-881/)).

## [26.12.0] - 2026-12-17

### Added

- Docmost MCP server v1 ([FOSS-881](https://pm.moneta.askii.ai/moneta/browse/FOSS-881/)): read tools for spaces,
  pages, search and comments; two-step create, update and move for pages and add or edit for comments.
- Community mode (stdio and HTTP with a caller-supplied token) and platform mode (Cognito OAuth with per-user
  tokens minted by the Docmost fork's `POST /api/mpass/mcp/token`), fail-closed tool visibility, encrypted Valkey
  storage and JSON audit logs.
- Release runbook in `CONTRIBUTING.md` ([FOSS-881](https://pm.moneta.askii.ai/moneta/browse/FOSS-881/)):
  annotated `vX.Y.Z-rc.N` / `vX.Y.Z` tags pushed atomically with a `release/<tag>` branch, and the values boolean
  settings accept.

[unreleased]: https://github.com/Pressingly/docmost-mcp-server/compare/v26.12.1...HEAD
[26.12.1]: https://github.com/Pressingly/docmost-mcp-server/compare/v26.12.0...v26.12.1
[26.12.0]: https://github.com/Pressingly/docmost-mcp-server/releases/tag/v26.12.0
