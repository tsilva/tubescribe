# Production delivery

Successful main-push `CI` starts the [Production delivery workflow](../.github/workflows/production-delivery.yml). CI includes the committed-secret scan. The pinned `production-delivery.yml` job runs with `sync_only: true` to synchronize the runtime allowlist. A separate pinned job delivers the two Runvault provider keys. Both jobs use only trusted shared code and recheck CI for the exact current main commit.

After both sync jobs succeed, the pinned `production-sentry-fleet-prebuilt.yml` builds the exact commit on a GitHub Actions runner. It stages the build output as a Vercel Production deployment without assigning domains. Before promotion, it verifies the staged deployment is READY and prebuilt and that Vercel records the expected commit and Actions run. It rechecks the tip of `main` before promoting and then verifies that `tubescribe.tsilva.eu` points to the same deployment. Vercel's automatic Git deployments remain disabled.

Automatic delivery accepts only successful main-push CI from this repository,
for the same SHA as the delivery run and the current head of `main`. The CI
workflow path, immutable repository IDs, run ID and rerun attempt are checked
again against GitHub before secret access. Failed, cancelled, forked, stale or
superseded runs cannot deploy. Manual and secret-change relay dispatches remain
available, but fail immediately if the latest exact-commit CI is not already
successful. CI artifacts and caches are not imported into the trusted sync job.

Infisical remains the source of application secrets. The shared GitHub reader has Viewer access to the assigned production vaults, and the completed rollout requires its server-side OIDC policy to match the exact approved reusable workflow revision, caller repository IDs, owner ID, main branch and Production context. The trusted `apps.json` selects the source vault and destination from the immutable caller repository ID; app files and inputs cannot change that mapping. The reader itself can access all assigned vaults inside the trusted job. Its token and fetched values never leave that job. The Vercel deployment credential remains in this repository's GitHub Production environment.

The shared [trust contract](https://github.com/tsilva/.github/blob/main/.github/actions/production-delivery/README.md) describes the protected entry points and the immutable jobs. Source/destination mappings, credential handling and boundary tests are maintained centrally. The privileged job runs only the shared code.

The workflow does not run on pull requests or forks, export `.env` files, upload secret artifacts, delete secret variables, or change preview/development variables. All required source keys and destination targets are checked before writes. Failed CI or sync prevents deployment. Existing production remains live on failure.

Automatic secret-change delivery uses a standalone Cloudflare Worker with a private GitHub App, independent of application deployments. Each vault's signed General webhook is restricted to `prod`, `/`, and `secrets.modified`. The relay receives event metadata and never fetches application secrets. It verifies raw-body HMACs and timestamps, stores pending routing metadata durably, coalesces bursts and retries dispatches during GitHub outages. A per-repository installation token starts only the fixed entry workflow on `main`. The relay endpoint is `https://production-deployment-relay.tsilva-production-delivery.workers.dev/infisical`. Webhook activation and per-app live verification are required before calling the automatic path operational.

Use **Actions → Production delivery → Run workflow → main** to retry delivery
after CI has passed for the exact current commit. In the delivery log, match
**Verified staged prebuilt deployment** and **tubescribe.tsilva.eu is serving**
to the same deployment ID. A relay acknowledgement confirms durable acceptance,
and a GitHub dispatch acknowledgement confirms that the run was accepted.
Deployment credentials expire after one year and need rotation before expiry.

Native Infisical syncs are disabled after this workflow has successfully replaced them. Updating a deployment credential in GitHub does not replace application keys in Infisical.

The GitHub Production environment, project-scoped deployment credential, existing application CI and disabled direct Vercel Git deployments remain required.

After the Production alias is verified, an unprivileged dependent job runs the
existing three-sample Lighthouse audit against the public Production URL.
The standalone **Lighthouse CI** workflow remains manually dispatchable and
continues to use the same audit settings and sample timings.

TubeScribe's private R2 archive uses `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` from
the root of `tubescribe-production` in `prod`. Scope the Cloudflare token to the
`tubescribe` EU bucket. GitHub Actions syncs both keys as write-only Vercel
Production Secrets before the prebuilt release. Rotate the source pair in
Infisical and verify a saved archive resource through the live reader.

Neon Realtime uses the TubeScribe Infisical project's dedicated `/neon-realtime`
folder in `prod`. The pinned delivery workflow syncs `NEON_REALTIME_SECRET` as
a write-only Secret and `NEON_REALTIME_URL` as public Config to Vercel Production
before the build. Rotate the source credential in this folder
and verify Production delivery for the expected commit. See
[the Realtime reader](guide.md#neon-realtime-reader) for its scope and verification limits.

Production credentials must differ from Development and Preview; explicitly public configuration stays Config, while private credentials stay write-only Secret. Require Separate Values remains enabled.

Vercel Production domain assignment and required integration checks, including Clerk DNS verification, must succeed before release is reported live. A READY build alone is insufficient. Backend PostgreSQL, media/S3, local processing and protected administration remain governed by [the hosting guide](guide.md#vercel-hosting-with-local-processing).

The account-independent sign-in shell at `/` and bundled branding files can be
cached by Vercel for 60 seconds. Branding includes the fixed `/brand/` entries in
the static-asset map and their `/favicon.ico` alias, not arbitrary files.
Browser and downstream-CDN headers remain `no-store`. Only successful GET/HEAD
responses for those fixed public files are eligible, without query parameters,
an Authorization header, or a shared dashboard access token. The shell contains
public bootstrap configuration, never library records or account identity. Private
data, configuration endpoints, return-target URLs, scripts and styles continue to
bypass caches. Verify deployed shell and branding cache status and private-route
denial after changing this policy.

The sign-in HTML preloads Clerk's pinned browser scripts and its existing shared UI
chunks. Shared chunks use low fetch priority and the same request mode as the UI
loader; these hints do not execute code. The browser bootstrap retains its hints
for older cached documents, and matching requests are coalesced by the browser.

The optional [Workflow backend](guide.md#owner-selected-cloud-processing) preserves
this delivery contract. The pinned provider job delivers `OPENROUTER_API_KEY` and `APIFY_TOKEN`
from their separate Production folders. The trusted runtime job reads
`TUBESCRIBE_DATABASE_URL` and `CRON_SECRET` from `tubescribe-production` at
`prod` path `/` and delivers both as Production-only Vercel Secrets. Rotate
them in Infisical. Verify the direct database destination before changing
the URL and coordinate any external maintenance callers with cron rotations.
Provision the media image or snapshot separately. Keep
`TUBESCRIBE_PROCESSING_BACKEND` unset until those bindings and the cloud smoke test
pass. Deployment code never activates subscriptions or changes billing. A cloud
cutover additionally requires verified automatic discovery, manual-only admission,
saved-result recovery, and signed-in transcript and summary delivery before
retiring the Mac services.

## Sentry release monitoring

The Production build supplies `PUBLIC_SENTRY_DSN` from public Config. The shared workflow seals browser source maps, then uploads them to `tsilva/tubescribe` under the exact deployment commit using the trusted Production job. Promotion requires Sentry to confirm the upload. The app build and Vercel runtime never receive the upload key.

## Production analytics

The shared delivery workflow syncs `PUBLIC_GA_MEASUREMENT_ID` from the
Production vault root as Vercel Config. The root dashboard exposes a Google
Analytics opt-in on `tubescribe.tsilva.eu` when the value is configured. GA4
loads after opt-in and reports a page view for the site root.

## Provider-managed Production bindings

The owner approved the following exceptions for this project's Production
environment on 2026-12-16. The integration owns provisioning and rotation.
Keep these bindings outside the Infisical sync. Review any new key or change
of scope separately. The approval covers only the names listed here.

### Neon

Vercel's Neon integration supplies these Production-only bindings. Treat the
entire set as private, including connection metadata bundled with credentials.
The application uses `TUBESCRIBE_DATABASE_URL` first and falls back to
`DATABASE_URL_UNPOOLED` or `POSTGRES_URL_NON_POOLING`. The app-owned override,
`CRON_SECRET` and Neon Realtime credentials remain outside this exception.

- `DATABASE_URL`
- `DATABASE_URL_UNPOOLED`
- `NEON_AI_GATEWAY_BASE_URL`
- `NEON_AI_GATEWAY_TOKEN`
- `NEON_DATA_API_URL`
- `NEON_PROJECT_ID`
- `PGDATABASE`
- `PGHOST`
- `PGHOST_UNPOOLED`
- `PGPASSWORD`
- `PGUSER`
- `POSTGRES_DATABASE`
- `POSTGRES_HOST`
- `POSTGRES_PASSWORD`
- `POSTGRES_PRISMA_URL`
- `POSTGRES_URL`
- `POSTGRES_URL_NON_POOLING`
- `POSTGRES_URL_NO_SSL`
- `POSTGRES_USER`

### Clerk

The native Clerk integration supplies the server-only `CLERK_SECRET_KEY`
and public `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` for Production. Preserve the
separate Preview instance. Never expose the server key to the browser.

On 2026-12-16 the owner approved an exception for the native Clerk
Production binding `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`. It is a public
browser identifier. Vercel stores it as a write-only Secret and does not
permit conversion to Config in place. The audit records its storage type.
Keep the integration connected and the separate Preview binding intact.
This approval does not cover other keys or environments.

## Protected delivery through Cloudflare

Keep Vercel Authentication enabled on `tubescribe.tsilva.eu`.
The repository is public, but the deployed app requires Vercel sign-in.
Set both `Cloudflare-CDN-Cache-Control` and `CDN-Cache-Control` to
`no-store` on every path in `vercel.json`, including static files.

After deployment or rollback, request `/` and a same-origin path twice without
cookies or redirect following. Both must redirect to Vercel SSO with
`Cache-Control: no-store`. Reject a cache hit, a challenge or public content.
This preserves the separate Vercel-only policy for the sign-in shell and branding.

## Public assets behind a protected application

Keep Vercel Authentication enabled on all deployments. The shared release
workflow publishes the following files to `assets-tubescribe.tsilva.eu`
using immutable release URLs. Reader scripts and styles are public.
Keep user archives and the sign-in bootstrap on the application side.

Require matching asset hashes, CORS and cache headers before promotion.
After deployment or rollback, verify signed-in rendering and CDN cache hits.
Signed-out visits to the app must still redirect to Vercel SSO with
`no-store` and no shared cache hit. Retain prior assets for rollback.
