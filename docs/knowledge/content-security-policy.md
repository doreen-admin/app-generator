# Content Security Policy (report-only)

Every page response carries `Content-Security-Policy-Report-Only` with a nonce created for that request. The browser reports what the policy would block and blocks nothing. The enforced header from `lib/security-headers.ts` (`Content-Security-Policy: frame-ancestors 'none'`) is a separate header and is unchanged.

## How it works

- `proxy.ts` calls `generateNonce()` (`lib/csp.ts`, 128 random bits) for each page request, builds the policy with `cspReportOnlyFromEnv()` and sets the policy on the response. Before next-intl runs, `setCspRequestHeaders()` (`lib/csp.ts`) puts the nonce (`x-nonce`) and the policy on the request headers; next-intl copies the request headers into the forwarded request. Next.js reads the nonce from a `Content-Security-Policy` or `Content-Security-Policy-Report-Only` request header and stamps its own inline scripts (the Turbopack bootstrap, the `self.__next_f` Flight data) with it. The policy is set under both names because on Vercel the report-only request header does not reach the page render, while `x-nonce` does. With only the report-only name, Next.js wrote its inline scripts without a nonce on Vercel and every page load reported `script-src-elem` / `inline` with the app's own origin as `source`, though `next start` stamped them. The request header named `Content-Security-Policy` is never sent to the browser and enforces nothing; the response keeps only the report-only policy and the enforced `frame-ancestors` header.
- `app/layout.tsx` reads `x-nonce` and passes it to `AppRouterCacheProvider` (`options.nonce`), so the `<style>` tags that Material UI (Emotion) inserts carry the nonce.
- `app/layout.tsx` also passes the nonce to `CspNonceProvider` (`components/_standard/CspNonceProvider.tsx`). Client components read it with `useCspNonce()`. Libraries that render their own inline `<style>` outside Emotion need it. MUI X DataGrid is one: it renders its CSS-variables block as a separate `<style>` element and stamps it with its `nonce` prop. Every DataGrid wrapper (`DataGridClient`, `FieldsDataGrid`, `OrderedFieldsDataGrid`, `FieldsViewGrid`) passes `nonce={useCspNonce()}`. A grid without that prop is reported as `style-src-elem` / `inline` (Issue #1382).
- The provider keeps the first nonce it receives. The browser checks inline elements against the policy of the first document load, and a later server re-render (`router.refresh()`, a Server Action) carries a new nonce that this policy does not list.
- API routes, Auth.js routes and static files do not pass through this part of the proxy and get no policy.

The policy:

| Directive | Value |
|-----------|-------|
| `default-src` | `'self'` |
| `script-src` | `'self'`, the nonce, `CSP_EXTRA_SCRIPT_SRC` (and `'unsafe-eval'` in `next dev` only) |
| `style-src` | `'self'`, the nonce |
| `style-src-attr` | `'unsafe-inline'` (React renders `style={{ ... }}` as style attributes) |
| `img-src` | `'self'`, `data:`, `blob:`, `CSP_EXTRA_STORAGE_SRC` |
| `media-src` | `'self'`, `blob:`, `CSP_EXTRA_STORAGE_SRC` |
| `connect-src` | `'self'`, `CSP_EXTRA_STORAGE_SRC` |
| `font-src` | `'self'`, `data:` |
| `object-src` | `'none'` |
| `base-uri` | `'none'` |
| `form-action` | `'self'` |
| `report-uri` | `/api/security/csp-report` |

## Violation reports

`POST /api/security/csp-report` accepts the `application/csp-report` and `application/reports+json` formats without a session. It is rate limited per IP (`csp:report`, 120 per minute), accepts bodies up to 16 KiB and answers 204. It logs one `[csp:violation]` warning through `lib/logger.ts` per report with only `directive`, `blocked`, `page`, `source` and `disposition`. `blocked` and `page` keep scheme, host and path. `source` is the origin (scheme, host and port) of the report's `source-file` (`sourceFile` in the Reporting API format): the code that caused the violation. It is left out when the report has no source file. Query strings, fragments, referrers, the path of the source file, line and column numbers and script samples are dropped (`lib/csp-report.ts`).

`source` tells the causes of a violation apart:

- the app's own origin: the page or one of its scripts. An inline `blocked` with the app's origin is an inline `<script>` / `<style>` in the page without the request nonce, or one that a script on the page inserted.
- another host (for example `https://vercel.live`, the Vercel Toolbar on preview deployments): a third-party script. Allow it in the policy, or turn it off.
- `chrome-extension://<id>`, `moz-extension://<id>`, `safari-web-extension://<id>`: a browser extension of the visitor. The policy cannot prevent it; leave such reports out when reading the log.

The browser does not always attribute an inline element to the code that inserted it. It can report the document URL instead, so the app's own origin does not rule out an extension. Open the page with extensions off to tell the two apart.

Read the log for violations before the policy is enforced. Enforcing it (sending the same policy as `Content-Security-Policy`) is a separate decision, made after the reports show no violations.

## Widening the policy

Set the origins in the environment (space- or comma-separated; entries that are not plain schemes or origins are dropped):

- `CSP_EXTRA_SCRIPT_SRC` — origins of external scripts (an analytics tag, a payment widget).
- `CSP_EXTRA_STORAGE_SRC` — origins that serve or receive files (for example `https://storage.googleapis.com` for a GCS bucket, or the Vercel Blob host). Added to `img-src`, `media-src` and `connect-src`.

A hand-written page that needs more (an iframe, a font host) edits `buildCspReportOnly()` in `lib/csp.ts`. A hand-written inline `<script>` or `<style>` must carry the request nonce: read it with `(await headers()).get(CSP_NONCE_HEADER)` in a Server Component and pass it as the `nonce` attribute (`<Script nonce={nonce}>`). In a Client Component, use `useCspNonce()` from `components/_standard/CspNonceProvider.tsx`. Any new `<DataGrid>` (or another library with a `nonce` prop) must receive it.

## Tests

`lib/csp.test.ts`, `lib/csp-report.test.ts`, `app/api/security/csp-report/route.test.ts` and `cypress/e2e/csp_report_only.cy.ts` (header and nonce on public and signed-in pages, the DataGrid `<style>` on a list page carrying the document nonce, the unchanged enforced header, the report route). `components/_standard/CspNonceProvider.test.tsx` and the DataGrid wrapper tests check that the nonce reaches the grid's `<style>`.

Two things to know when testing this in Cypress:

- Cypress strips CSP headers from the pages it visits, so a `securitypolicyviolation` listener in a Cypress spec never fires. Compare an element's `nonce` property with the nonce Next.js stamped on its own scripts (`script[nonce]`) instead. Read the property, not the attribute, because browsers hide the attribute value.
- MUI X DataGrid renders nothing on the server (`GridRoot` returns `null` during SSR). Its `<style>` exists only after the page loads in the browser, so a `cy.request` check of the served HTML cannot see it.
