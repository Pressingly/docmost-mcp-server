# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Documentation

- Release runbook in `CONTRIBUTING.md` ([FOSS-881](https://pm.moneta.askii.ai/moneta/browse/FOSS-881/)):
  annotated `vX.Y.Z-rc.N` / `vX.Y.Z` tags pushed atomically with a `release/<tag>` branch. Boolean settings
  documented with the values they accept.

### Added

- Docmost MCP server v1 ([FOSS-881](https://pm.moneta.askii.ai/moneta/browse/FOSS-881/)): read tools for spaces,
  pages, search and comments; two-step create, update and move for pages and add or edit for comments.
- Community mode (stdio and HTTP with a caller-supplied token) and platform mode (Cognito OAuth with per-user
  tokens minted by the Docmost fork's `POST /api/mpass/mcp/token`), fail-closed tool visibility, encrypted Valkey
  storage and JSON audit logs.
