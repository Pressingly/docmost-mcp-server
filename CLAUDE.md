# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project

`docmost-mcp-server`: an MIT-licensed MCP server for the Docmost wiki, built on FastMCP. Every Docmost call carries
a per-user `Authorization: Bearer` token, never a shared admin token.

- `docmost_mcp/__main__.py`: `docmost-mcp stdio|http`.
- `docmost_mcp/server.py`: `build_server(settings)` registers tools; `build_http_app(mcp)` serves `/mcp` and
  `GET /healthz`.
- `docmost_mcp/client/`: the async Docmost client (POST under `/api`, unwraps the `{data}` envelope). It refuses
  cookies and raises before sending any `X-Auth-Request-*`, `X-Mpass-Edge-Secret` or `X-Docmost-Mcp-Mint-Secret`
  header. Keep both guarantees.
- `docmost_mcp/tools/`: one module per Docmost domain, each with `register(mcp, context)`.
- `docmost_mcp/credentials/`: where each request's token comes from in community mode.
- `docmost_mcp/platform/` (FOSS-881): Cognito OAuth plus per-user tokens minted by the Docmost fork's
  `POST /api/mpass/mcp/token`, entered from `__main__` when `COGNITO_USER_POOL_ID` is set. See
  `docs/platform-mode.md`. App-specific code stays in `mint.py` and `ceiling.py`.
- `docmost_mcp/tiers.py`: `tier:*` tags (`none`, `read`, `write`) and the one `auth=` check.
- `docmost_mcp/shaping.py`: compact output, `<untrusted_content>` framing, page links. `confirmations.py`: two-step
  confirm tokens. `positions.py`: fractional-index keys for page moves.

## Commands

```bash
uv sync --all-extras
uv run ruff format .
uv run ruff check .
uv run pytest --cov=docmost_mcp --cov-fail-under=80
docker build --platform linux/amd64 .
```

## Branch policy

| Branch | Role |
|---|---|
| `foss-main` | **Production and the default branch.** Prod images are built from here. |
| `foss-sandbox` | **Staging.** Everything lands here first and is verified on staging. |

- Work goes feature branch, then a PR into `foss-sandbox`, then a promotion PR from `foss-sandbox` into
  `foss-main`. Never commit or push directly to either branch, and never target `foss-main` from a feature branch.
- Promotion PRs use a **merge commit**, never squash or rebase.
- Releases are tags: `vX.Y.Z-rc.N` on `foss-sandbox` builds a staging image, `vX.Y.Z` on `foss-main` builds the
  prod image (with approval). Never build images on a server.

## Isolation rule

- The community core (`client/`, `credentials/`, `tools/`, `server.py`) imports nothing from `platform/`.
- Platform-only logic lives in `platform/`, reached by a one-line hook when `COGNITO_USER_POOL_ID` is set.
- Disabled tool modules never register. Each module has one `DOCMOST_ENABLE_*` flag, read through
  `env_flags.env_flag`.
- Use only Docmost core API routes. Never read or copy Docmost enterprise (`ee/`) source.

## Tool conventions

- `snake_case` verb_noun names.
- Register through `context.tool(title, <spec>, module=..., tier=...)` with a spec from `tools/context.py`: it sets
  all four `ToolAnnotations` hints, the `tier:*` and `module:*` tags and the tier check. `tests/test_tools.py`
  enforces it.
- Every write is a `prepare_*` tool plus a confirming tool that takes only the confirmation token.
- Writes are never retried once the request may have been sent; reads may be.
- Tools return an `Error: ...` string instead of raising.
- Text written by Docmost users is untrusted: return every free-text value through `shaping.untrusted_field` or
  `frame_untrusted`, never raw.
- Validate responses with `Model.parse(...)` inside the tool's `try`.

## Commits and PRs

- [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): subject`, imperative, lowercase, no
  trailing period.
- No AI attribution in commits: no `Co-Authored-By` trailer, no "Generated with" line.
- PR descriptions have `## Description`, an optional `## Testing` and a closing `## AI disclosure` section, written
  as bullet points.
