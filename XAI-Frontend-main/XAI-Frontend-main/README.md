# AI Governance Middleware Frontend

Frontend foundation for reusable human-in-the-loop and explainability capabilities for AI agents.

## Stack

React, TypeScript, Vite, Tailwind CSS, shadcn/ui, React Router, TanStack Query, Axios, React Hook Form, Zod, Lucide React, Vitest, and React Testing Library.

## Prerequisites and setup

Install Node.js and pnpm. Then run:

```bash
pnpm install
copy .env.example .env.local
pnpm dev
```

Set `VITE_API_BASE_URL` in `.env.local` when backend integration begins. Do not commit local environment files.

## Commands

`pnpm dev` starts Vite. `pnpm build` creates a production build. `pnpm lint`, `pnpm typecheck`, `pnpm test`, and `pnpm format:check` validate the project. `pnpm format` formats source files.

See `CONTRIBUTING.md` and `docs/` for architecture, ownership, standards, and workflow.

## Recorded execution evidence

Explainability and Transparency reports show policy decisions, authorization
consumption, tool start and finish reports, optional sourced explanations,
and project evidence checks. An incomplete receipt indicates a recorded
start without a completion. Legacy evaluations show missing telemetry as
“Not recorded.” The evidence integrity card gives the verified project range
and any external checkpoint coverage. The JSON download includes the same
evidence returned to the view.
