# Repository Guidelines

## Project Structure

- `frontend/app/` contains Next.js routes. Reuse `components/`, `styles/`, and local assets under `public/icons/`.
- `backend/app/` contains the FastAPI application and PDF worker. Add Alembic revisions in `backend/migrations/versions/` and pytest cases in `backend/tests/test_*.py`.
- `compose.yaml` runs the demo. Deployment scripts live in `deploy/`.
- `openapi.yaml` defines the HTTP contract under `/api/v1`. Keep it aligned with `docs/spec/api.md` and its JSON examples.
- `docs/spec/` holds requirements, Figma links and screenshots.
- `docs/architecture/` holds design decisions and evaluations. Update the matching PNG when changing a `.mmd` source.
- `docs/case/` holds approved examples. Read `docs/security.md` before changing data handling.

## Development and Validation

Run from the root with Docker Compose, Node 24, and uv.

```sh
docker compose up -d --build --wait
(cd frontend && npm ci && npm run generate && npm run typecheck && npm run lint && npm run build)
(cd backend && uv sync --locked && uv run ruff check && uv run ruff format --check && uv run pytest)
uv run scripts/smoke.py
uvx --from openapi-spec-validator==0.9.0 openapi-spec-validator --schema 3.1 openapi.yaml
python3 -m json.tool docs/architecture/model-profiles.json > /dev/null
git diff --check
git diff --cached --check
```

The smoke test writes a demo PDF and draft. Use a disposable instance. API tests need local PostgreSQL tools or a dedicated `TEST_DATABASE_URL`. Regenerate `frontend/lib/contract.d.ts` from OpenAPI.

## Style and Naming

Write product documentation and UI copy in Russian. Use lowercase ASCII paths with hyphens. Preserve conventional names like `README.md`.

Use four spaces in Python, two in TypeScript, LF endings, two-space indentation for YAML and JSON, and one JSON object per line in JSONL. Follow existing API conventions such as `getCard` for operation IDs and `input_version` for fields.

## Testing Guidelines

Match changes to `FR-xx` requirements in `docs/spec/README.md` and manual scenarios `AT-01`–`AT-29` in `docs/spec/acceptance.md`. Mark untested cases explicitly. No code coverage threshold is configured.

Pair questions in `docs/architecture/eval/queries.jsonl` with `expected.jsonl` by ID. Tune on `D01`–`D04`, freeze settings for `E01`–`E12`, and run `S01`–`S04` without a model. Keep the answer key out of prompts and retrieval indexes.

Use approved test data only. Keep production documents, credentials, and model weights outside Git.

## Commits and Pull Requests

Use imperative English subjects, e.g. `Document report release checks`.

In pull requests, summarize the change, link relevant issues or requirement IDs, and report validation results. Highlight breaking API changes. Include updated screenshots or Figma links for design changes.
