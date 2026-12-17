# Security Policy

## Reporting a vulnerability

Please report security issues privately, not in a public issue or pull request.

- Use GitHub private vulnerability reporting: open the repository's **Security** tab and choose
  **Report a vulnerability**, or go to
  <https://github.com/Pressingly/docmost-mcp-server/security/advisories/new>.
- If that option is not available, open an issue titled "Security contact request" with no details, and a
  maintainer will reply with a private channel.

Include the affected version or commit, the mode (stdio, HTTP, platform), the Docmost version, and the steps.

We aim to acknowledge a report within three business days and keep you updated until it is fixed.

## In scope

- Any way to act in Docmost as a different user, or with more permissions than the caller's own token allows.
- Leaking a token, a session, or another user's data across requests.
- Sending `X-Auth-Request-*`, `X-Mpass-Edge-Secret` or `X-Docmost-Mcp-Mint-Secret` to Docmost on a steady-state call.
- Bypassing a disabled tool flag or a confirmation step.

## Known Docmost behaviour

- **The minted token is the user's own Docmost role.** Docmost has no per-space token scopes: `read` or
  `read write` is the only narrowing the token carries, and Docmost then applies the user's own space and page
  permissions. The tool surface, the module flags and `DOCMOST_READ_ONLY` are the other narrowing.
- **Minting revokes the user's previous MCP token.** Docmost keeps one MCP session per user, so two MCP replicas,
  or two deployments sharing one Docmost, would revoke each other's tokens. Run a single replica.
- **The mint endpoint trusts its shared secret.** `POST /api/mpass/mcp/token` must be reachable only on the
  internal network: the SSO edge must 404 `/api/mpass/mcp/` on the public host. The server only ever sends the
  secret on that one request, from a fresh cookieless client.
- **An MCP token on the public host is refused.** Docmost rejects these tokens when SSO identity headers are
  present, so the server always calls the internal URL.
- **Delete is not offered.** Docmost does not open its delete routes to OAuth-scoped tokens.

## Deployment notes

- **The shared-token route acts as the token's owner.** `/mcp` in community http mode is only served with
  `DOCMOST_HTTP_SHARED_TOKEN_ROUTE=true`; every caller who can reach the port then acts as the owner of
  `DOCMOST_HTTP_TOKEN`.
- **Platform mode does not serve the personal-token route by default.** `/http/api-key/mcp` would replay a caller's
  token to the internal Docmost URL, past the SSO proxy and the corporate gate. It is only mounted when
  `DOCMOST_HTTP_API_KEY_ROUTE=true`, with a startup warning. Do not rely on a router rule to hide it: a path-prefix
  exclusion can be bypassed with an encoded path such as `/http%2Fapi-key/mcp`.
- **`MCP_JWT_SIGNING_KEY` derives the storage keys.** Rotating it (or `OIDC_CLIENT_SECRET`) signs every client out and
  re-mints every Docmost token. Give each deployment its own key.

## Out of scope

- Prompt injection that only makes the model misuse tools the user already holds, unless it bypasses a
  confirmation step or a disabled flag.
- Issues in Docmost itself; report those to the Docmost project.
