# Platform mode

Platform mode serves Docmost to MCP clients that sign in with OAuth (AWS Cognito, behind mpass-auth-proxy). Each
signed-in user works in Docmost with a token minted for them by Docmost itself. Nobody shares a token, and there is
no fallback to one.

It needs the Pressingly Docmost fork with the MCP token endpoint (`POST /api/mpass/mcp/token`), reachable on an
internal URL that the public SSO edge does not front. Install the `[platform]` extra (the Docker image includes it)
and set `COGNITO_USER_POOL_ID`; `docmost-mcp http` then runs platform mode. `stdio` is unaffected.

## Routes

| Route | Auth | Credential |
|---|---|---|
| `/mcp` | FastMCP's Cognito provider (OAuth 2.0, dynamic client registration, RFC 8414/9728 discovery) | The caller's minted token |
| `/authorize`, `/auth/callback`, `/token`, `/register`, `/.well-known/*` | Public OAuth endpoints | n/a |
| `/http/api-key/mcp` | None at the MCP layer; **only mounted with `DOCMOST_HTTP_API_KEY_ROUTE=true`** | The caller's `X-Docmost-Token` |
| `/healthz` | None | n/a |

The router in front of the server must not add an SSO ForwardAuth to these paths: the Cognito provider is the only
auth layer on `/mcp`.

## How a token is minted

On a user's first call, or when the cached token needs replacing, the server opens a fresh cookieless httpx client
against `DOCMOST_INTERNAL_BASE_URL` and sends:

```http
POST /api/mpass/mcp/token
X-Docmost-Mcp-Mint-Secret: <DOCMOST_MCP_MINT_SECRET>
X-Auth-Request-Access-Token: <Cognito access token>
Content-Type: application/json

{"idToken": "<Cognito id_token>", "scope": "read write"}
```

- Both tokens come from the same Cognito token response that FastMCP stored for this session (never from the
  copy sealed into the MCP client's own token), so a refresh changes both at once. A session holding an id_token
  but no access token fails closed before any request.
- This follows outline-mcp and zammad-mcp: identity comes from the id_token, and the raw access token rides in
  `X-Auth-Request-Access-Token`, the header oauth2-proxy sets on the browser path, so Docmost's corporate-ID gate
  reads the same token for both. Only the mint client sends it; the steady-state client refuses every
  `X-Auth-Request-*` header.
- Docmost verifies both against Cognito, checks the corporate gate on the access token, finds the user by
  `cognito:username` and never creates one. It answers `{access_token, token_type, expires_in, scope}`.
- `scope` is `read`, or `read write` when any write module is on. The granted scope must be non-empty and inside
  the request, or the mint fails closed. A `narrow_scopes(claims, scopes)` hook in `ceiling.py` may only remove.
- Minting revokes the user's previous MCP token in Docmost.

Refusals map to messages the user sees through `get_me`:

| Docmost | Meaning |
|---|---|
| 404 | Endpoint off on this Docmost |
| 401, secret | `DOCMOST_MCP_MINT_SECRET` differs from Docmost's |
| 401, `invalid_id_token` | Sign in again |
| 403, `invalid_access_token` / `token_subject_mismatch` | Sign in again |
| 403, `missing_access_token` | The header was stripped: `DOCMOST_INTERNAL_BASE_URL` must reach Docmost directly |
| 403, other | No linked Docmost account yet ("open Docmost once in your browser") or the corporate gate refused |
| 503 | Docmost could not reach the Cognito key set |

Unverified users (exactly `<cognito:username>@DEFAULT_EMAIL_DOMAIN`, or a value without `@`) are refused before the
mint. With `DOCMOST_REAL_EMAILS_ONLY=true` (deployments without a synthetic domain) only real addresses pass.

## Cache and lifetime

- The token is cached under `docmost-mcp:token:v1:<namespace>:<sha256(cognito:username)>`, Fernet-encrypted with a
  key derived from `OIDC_CLIENT_SECRET` (or `MCP_JWT_SIGNING_KEY`). The namespace is a short hash of
  `OIDC_CLIENT_ID` and `DOCMOST_INTERNAL_BASE_URL`.
- Docmost caps a token at `min(DOCMOST_MCP_TOKEN_TTL, id_token exp, access token exp)`, about an hour. The cache
  keeps it until 60 seconds before expiry, then mints again with the session's current Cognito tokens. FastMCP
  refreshes the Cognito pair 120 seconds before it expires, so that mint always has room. A token whose Cognito
  pair has not changed is kept to its real expiry instead, since a new mint from the same pair could not outlive
  it and would only revoke it.
- A Cognito refresh that issued newer tokens re-mints on the next call. A caller holding older tokens keeps a newer
  mint to its real expiry instead of replacing it, so two in-flight requests cannot revoke each other's tokens in
  turn.
- A 401 re-mints once and retries the request once; if another request already replaced the token, that one is
  reused. A 403 is returned as is.
- Every decision writes one JSON line on the `docmost_mcp.audit` logger: `token.minted` (with the reason),
  `token.renew_reused`, `token.denied` (with the reason) and `token.refused`, each with the identity hash, tier and
  scopes. Never a token, a secret or an email.

## Tool visibility

The tier comes from the minted scope: `write` lists every tool, `read` lists the read tools, and a failed mint lists
only `get_me`, which explains why. It is memoised for 60 seconds per identity. Docmost still enforces every space
and page permission.

## Settings

| Variable | Default | Purpose |
|---|---|---|
| `COGNITO_USER_POOL_ID`, `COGNITO_AWS_REGION` | required | Turn platform mode on |
| `OIDC_CLIENT_ID` | required | Cognito app client; must equal Docmost's `DOCMOST_MCP_ID_TOKEN_AUDIENCE` |
| `OIDC_CLIENT_SECRET` or `MCP_JWT_SIGNING_KEY` | one required | Client secret, and the root of the storage keys |
| `OIDC_ISSUER_URL` | unset | Use a generic OIDC issuer instead of Cognito |
| `MCP_BASE_URL` | required | Public URL of this server |
| `DOCMOST_INTERNAL_BASE_URL` | required | Docmost on the internal network; every call goes here |
| `DOCMOST_PUBLIC_URL` | internal URL | Base for links shown to users |
| `DOCMOST_MCP_MINT_SECRET` | required | Shared with Docmost; 32+ printable ASCII characters, not `CHANGE_ME*` |
| `DEFAULT_EMAIL_DOMAIN` | required unless `DOCMOST_REAL_EMAILS_ONLY` | Synthetic domain of unverified users |
| `DOCMOST_REAL_EMAILS_ONLY` | `false` | Only real addresses pass the mint (deployments without a synthetic domain) |
| `MCP_OAUTH_STORAGE_URL` | unset (memory) | Valkey URL for OAuth state, tokens and confirmations |
| `MCP_ALLOWED_CLIENT_REDIRECT_URIS` | required | Redirect URI patterns for client registration; empty refuses to start |
| `MCP_ALLOW_ANY_REDIRECT_URI` | `false` | Explicit opt-out of the allow-list (startup warning) |
| `MCP_ALLOWED_ORIGINS` | `*` | CORS origins |
| `COGNITO_UPSTREAM_AUTH_URL` / `COGNITO_UPSTREAM_TOKEN_URL` | discovered | Route `/authorize` and `/token` through mpass-auth-proxy |
| `MCP_ACCESS_TOKEN_TTL_SECONDS` | `86400` | Lifetime of the token issued to the MCP client |
| `MCP_OIDC_SCOPES` | `openid` | Upstream scopes |
| `MCP_LOG_LEVEL` | `INFO` | JSON log level |
| `DOCMOST_HTTP_API_KEY_ROUTE` | `false` | Also serve `/http/api-key/mcp` (startup warning) |

Boolean settings accept `true`, `false`, `1`, `0`, `yes`, `no`, `on` and `off` in any case. An empty value uses
the default in the table; any other value stops the server at startup, naming the variable, rather than being read
as `false`.

Run one replica: the confirmation limits are per process, and Docmost keeps one MCP token per user.
