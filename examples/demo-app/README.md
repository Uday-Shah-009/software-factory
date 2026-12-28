# demo-app
Disposable monorepo: `backend/` (Python, stdlib unittest) and `web/` (plain ES modules, node:test).
- Backend tests: `python -m unittest discover -s backend`
- Web tests: `node --test web/test/app.test.mjs`
