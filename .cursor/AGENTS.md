# Apex Holding — agent guidance (ECC lean)

Prefer these specialized agents when the task fits:

- **planner** / **architect** — multi-file features, refactors, system design
- **python-reviewer** / **code-reviewer** — after non-trivial Python/UI changes
- **security-reviewer** — secrets, auth, Slack/webhook, env handling
- **tdd-guide** — new behavior; keep `tests/test_dashboard.py` green
- **code-explorer** — unfamiliar PNCP/cache/dashboard paths
- **silent-failure-hunter** — swallowed errors in fetch/API paths
- **performance-optimizer** — Radar list/filter latency, cache hotspots

Product context: Apex Bidding Intelligence (PNCP live mode, Radar, Favoritas, Pipeline, detail arbitration). Dark/gold brand UI. Do not invent simulated PNCP data in production paths.
