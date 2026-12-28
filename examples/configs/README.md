# Example configurations

Hand-written examples of what `/factory setup` produces. You normally never copy these: onboarding writes
`repositories.local.yaml` and `factory.local.yaml` for you after you confirm the plan. Paths are placeholders.

| Example | Shape |
|---|---|
| `react-fastapi/` | Two repositories (React frontend, FastAPI backend with PostgreSQL), Playwright gate, impact approval always |
| `monorepo/` | One repository serving backend and frontend, per-slot test commands |
| `enterprise/` | Several backend services and one frontend, a security gate, tighter budgets, TestSprite through MCP |
| `onboarding-answers.json` | The answers file `/factory setup` writes and `op onboard` reads |
