# Portal app (`docker/ui/app`)

The React single-page app behind the customer and staff portal. Vite builds it; the nginx image in `docker/ui/` serves it and proxies `/api/` to the API.

The full guide is [`docker/ui/CLAUDE.md`](../CLAUDE.md). Start there before changing code.

## Stack

React 19, TypeScript 6, Vite 8, React Router 7, TanStack Query 5, Tailwind CSS 4. Versions are in `package.json`.

## Commands

Run from this directory.

```bash
npm ci                                                   # install exactly package-lock.json
VITE_API_PROXY_TARGET=http://localhost:8088 npm run dev  # dev server on http://localhost:5173, against the compose API
npm run build                                            # type-check and bundle (tsc -b && vite build)
npm run lint                                             # ESLint (not in CI; fails on some existing code)
node scripts/check-theme-tokens.mjs                      # light and dark colour tokens are in sync
node scripts/run-ivr-tests.mjs                           # IVR builder self-tests
node scripts/run-layout-test.mjs                         # SIP ladder layout test
```

- Set `VITE_API_PROXY_TARGET`. Without it the dev proxy keeps the `/api` prefix, which the API does not serve.
- `npm run build` is the check that the Docker image and CI run. Do not use `tsc --noEmit`: `tsconfig.json` is a solution file, so that command checks no files and always passes.
- Starting the API locally: [`docs/agents/LOCAL_DEV.md`](../../../docs/agents/LOCAL_DEV.md).

## Layout

| Path | What |
|---|---|
| `index.html` | Entry page; sets the theme before first paint |
| `src/main.tsx`, `src/App.tsx` | Providers; the route map and guards |
| `src/pages/` | One folder or file per page |
| `src/components/` | Shared components: `auth/`, `layout/` (sidebar, layout kit), `ui/` (primitives, `Select`), `sip-ladder/` |
| `src/flow/` | The Visual IVR flow builder |
| `src/api/`, `src/types/` | API client modules and their types |
| `src/contexts/` | Auth and theme state |
| `src/config/` | Feature flag and product catalog |
| `src/styles/` | Theme tokens and page CSS |
| `scripts/` | Theme check and self-test runners |
| `public/` | Static images |

## Rules in one screen

- Put every React hook above every early `return`.
- Use theme tokens for colour, never a literal. Check light and dark.
- Use the themed `<Select>`, never a native `<select>`.
- Customer pages read `effectiveCustomer`. Test them as an admin in "View as Customer".
- Never show a customer staff-only data.

Reasons and details: [`docker/ui/CLAUDE.md`](../CLAUDE.md).
