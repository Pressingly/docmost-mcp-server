# Contributing

Thanks for helping. Issues and pull requests are welcome.

## Reporting a bug

Search the existing issues first. A useful report includes:

- the server version or commit, and the mode (stdio, HTTP, platform);
- the Docmost version;
- the MCP client (Claude Desktop, Claude.ai, MCP Inspector, ...);
- the smallest steps that reproduce it, with tokens and personal data removed.

Security issues go through [SECURITY.md](SECURITY.md), not public issues.

## Development setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run ruff format .
uv run ruff check .
uv run pytest --cov=docmost_mcp --cov-fail-under=80
```

CI runs the same checks on every pull request. Tests must not need a live Docmost: use `httpx.MockTransport`.

## Branches

| Branch | Role |
|---|---|
| `foss-sandbox` | Staging. Every change lands here first. |
| `foss-main` | Default branch and production. Updated only by a promotion PR from `foss-sandbox`. |

Open your pull request against `foss-sandbox`.

## Releases

Images are built by tag-triggered Cloud Build jobs that DevOps owns; nothing in this repo builds or pushes an image.

| Tag | Cut from | Builds |
|---|---|---|
| `vX.Y.Z-rc.N` | `foss-sandbox` | The staging image (`:$SHORT_SHA` and `:latest` in the sandbox registry) |
| `vX.Y.Z` | `foss-main`, after the promotion PR merges | The production image, after a manual approval |

A tag builds nothing until DevOps has created the `foss-docmost-mcp` registry repos and both triggers, and a tag
pushed earlier uses up its number, so check that they exist first. Before tagging `vX.Y.Z`, the PR that lands on
`foss-sandbox` ahead of the promotion moves `[Unreleased]` in `CHANGELOG.md` to `## [X.Y.Z] - YYYY-MM-DD`, so the
tagged commit carries it.

Tags are annotated and immutable. Push each one in the same atomic push as a `release/<tag>` branch at the same
commit, so the branch and the tag can never disagree:

```bash
tag=v26.12.0-rc.1
git fetch origin
git tag -a "${tag}" -m "${tag}" origin/foss-sandbox
git push --atomic origin "${tag}^{commit}:refs/heads/release/${tag}" "refs/tags/${tag}"
```

For a production release, tag `origin/foss-main` instead, once the promotion PR (a merge commit, never squash) has
merged. Pin the pushed image by its `:$SHORT_SHA` tag on hosts, never `:latest`.

## Commits and pull requests

- Commit subjects follow [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): subject`,
  imperative, lowercase, no trailing period, e.g. `feat(tools): add search_pages`.
- Keep pull requests small and focused, with tests for new behaviour.
- Every new tool declares all four MCP annotations, returns an error string instead of raising, and wraps text
  that came from Docmost users as untrusted content.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
