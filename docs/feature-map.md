# SpainClouds Directory feature map

User-facing feature map for `projects/spainclouds-directory` (`smartcloudscode/SpainClouds_Directory`).

## App identity and environment

- Local start command: `npx next dev -p 3199 -H 127.0.0.1` inside an isolated worktree of `projects/spainclouds-directory`.
- Stable app marker: `h1` heading `El directorio de startups cloud, telco y networking en España.` and navbar brand link `SpainClouds Directory`.
- Persistence note: demo mutations persist in browser `localStorage`. Clear `localStorage` between independent reproduction attempts.

## Features

### Public directory search and filters

Lets a visitor search startups by text and narrow results by sector, autonomous community, or specialization with dynamic counters on `/`.

#### How a user gets there

- Open `/` or click navigation link `Directorio`.

#### How the control adapter drives it

- Type a startup name or keyword into the search textbox (`role=textbox`).
- Toggle a checkbox under a filter group (`role=checkbox`) to filter cards.
- Reset by clearing the search textbox, unchecking active checkboxes, and reloading with clean `localStorage`.

#### Stable selectors

- Heading `El directorio de startups cloud, telco y networking en España.`
- Navigation links `Directorio`, `Proponer una startup`, `Contacto`, `Área empresas`
- Search textbox (`input` with search placeholder) and filter checkboxes by accessible label text

#### States to exercise

- Default full startup catalog, filtered matching subset, empty non-matching query, and reset full catalog.

#### Preconditions and setup

- Auth: none.
- Data: bundled `data/startups.json`.
- Services: local Next.js dev server only.

#### Evidence and cross-check

- Screenshot: hero marker, active search and filter controls, and visible startup result cards.
- Video: full interaction from `/` through typing and filtering to updated result count and reset.
- Cross-check: read-only DOM card count and zero browser console or page errors.

#### Gotchas

- `localStorage` overrides from `/admin` or `/proponer` affect merged startup lists. Clear `localStorage` between attempts.

### Startup detail page

Lets a visitor open an individual startup profile from the directory at `/startup/[slug]`.

#### How a user gets there

- From `/`, click any startup card link to navigate to `/startup/[slug]`.

#### How the control adapter drives it

- Click a visible startup card link, confirm URL matches `/startup/` and heading shows the startup name, then navigate back to `/`.

#### Stable selectors

- Startup card links (`a[href^="/startup/"]`) and detail page `h1` heading.

#### States to exercise

- Default loaded detail and navigation back to `/`.

#### Preconditions and setup

- Auth: none.

#### Evidence and cross-check

- Screenshot: startup detail heading and URL.
- Cross-check: HTTP 200 and non-empty startup title matching the clicked card.

### Unified contact and claim form

Lets a visitor submit a general inquiry, claim a company, or report an error on `/contacto`.

#### How a user gets there

- Click navigation link `Contacto` to open `/contacto`.

#### How the control adapter drives it

- Navigate to `/contacto`, verify select `Tipo de solicitud`, select `Empresa del directorio`, and required fields `Nombre`, `Email`, `Mensaje`.
- Do not trigger external `mailto:` navigation during automated checks unless intercepted.

#### Stable selectors

- Navigation link `Contacto`, form labels `Tipo de solicitud`, `Empresa del directorio`, `Nombre`, `Email`, `Mensaje`.

#### States to exercise

- Default form, option selection, and validation state.

#### Preconditions and setup

- Auth: none.

#### Evidence and cross-check

- Screenshot: `/contacto` form rendered with `Tipo de solicitud` options.
- Cross-check: HTTP 200 and zero console errors.

### Legacy claim redirect

Redirects legacy `/reclamar` links to `/contacto`.

#### How a user gets there

- Navigate directly to `/reclamar`.

#### How the control adapter drives it

- Open `/reclamar` and verify the browser lands on `/contacto` with the unified contact and claim form rendered.

#### Stable selectors

- Resulting URL `/contacto` and form label `Tipo de solicitud`.

#### States to exercise

- Direct navigation redirect to `/contacto`.

#### Preconditions and setup

- Auth: none.

#### Evidence and cross-check

- Screenshot: redirected `/contacto` view.
- Cross-check: final pathname equals `/contacto` with zero console errors.

### Startup proposal form

Lets a visitor propose a new startup on `/proponer`, including a free-text sector when selecting `Otro`.

#### How a user gets there

- Click navigation link `Proponer una startup` or open `/proponer`.

#### How the control adapter drives it

- Open `/proponer`, inspect `ProposalForm` fields, test selecting an existing sector and `Otro`, and check validation feedback.

#### Stable selectors

- Heading `Proponer una startup` and `ProposalForm` controls inside `.formCard`.

#### States to exercise

- Default form, existing sector selected, `Otro` sector selected, and validation error state.

#### Preconditions and setup

- Auth: none. Clear `localStorage` between attempts.

#### Evidence and cross-check

- Screenshot: `/proponer` heading and form state.
- Cross-check: HTTP 200 and zero console errors.

### Company private area

Lets a company with manually provisioned credentials access its private workspace on `/area-empresas`.

#### How a user gets there

- Click navigation link `Área empresas` or open `/area-empresas`.

#### How the control adapter drives it

- Open `/area-empresas` and inspect the `CompanyAccessClient` unauthenticated prompt or login handoff.

#### Stable selectors

- Heading `Área de empresas` and `CompanyAccessClient` controls.

#### States to exercise

- Unauthenticated landing state and access form validation.

#### Preconditions and setup

- Auth: unauthenticated check requires no credentials. Authenticated checks require local test credentials and must never use production secrets.

#### Evidence and cross-check

- Screenshot: `/area-empresas` heading and access client.
- Cross-check: HTTP 200 and zero console errors.

### Login page

Provides authentication entry on `/login` via `LoginClient`.

#### How a user gets there

- Open `/login` directly or follow an auth redirect from `/admin` or `/area-empresas`.

#### How the control adapter drives it

- Open `/login`, verify login form inputs render, and check invalid-input validation without using real production credentials.

#### Stable selectors

- `LoginClient` form inputs and submit button inside `main.container.section`.

#### States to exercise

- Default login form and client-side validation error state.

#### Preconditions and setup

- Auth: none for form rendering.

#### Evidence and cross-check

- Screenshot: `/login` form rendered.
- Cross-check: HTTP 200 and zero console errors.

### Admin dashboard

Lets editors review and manage directory startups on `/admin` via `AdminClient`.

#### How a user gets there

- Open `/admin`.

#### How the control adapter drives it

- Open `/admin` unauthenticated to verify access gating, or with local demo session state to inspect the startup management list.

#### Stable selectors

- `AdminClient` container and startup edit links to `/admin/startups/[slug]`.

#### States to exercise

- Unauthenticated gate state and authenticated list state when local demo session is active.

#### Preconditions and setup

- Auth: editor session required for management actions. Clear `localStorage` between runs.

#### Evidence and cross-check

- Screenshot: `/admin` gate or dashboard view.
- Cross-check: HTTP 200 or expected auth redirect and zero console errors.

### Admin startup editor

Lets editors update a single startup record on `/admin/startups/[slug]` via `AdminStartupEditClient`.

#### How a user gets there

- From `/admin`, click a startup edit link or open `/admin/startups/[slug]`.

#### How the control adapter drives it

- Open `/admin/startups/<known-slug>` and verify the auth gate or edit form fields for that slug.

#### Stable selectors

- `AdminStartupEditClient` form fields and save controls.

#### States to exercise

- Unauthenticated gate state, valid slug load, and unknown slug handling.

#### Preconditions and setup

- Auth: editor session required for edits. Clear `localStorage` between runs.

#### Evidence and cross-check

- Screenshot: `/admin/startups/[slug]` gate or edit form.
- Cross-check: HTTP 200 or expected auth redirect and zero console errors.
