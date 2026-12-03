---
name: Claim / Propose a Benchmark Adapter
about: Coordinate adding a new Harbor benchmark adapter to rsi_harbor/adapters/
title: "[Adapter] <Benchmark Name> (<Domain>)"
labels: adapter
---

## Target Benchmark
- **Benchmark & Upstream Repo:**
- **Domain:** (`swe` / `data` / `tool` / `formal` / `optim` / `interactive`)
- **Harbor Integration Mode:** (`import-harbor` from Harbor Registry / custom `BaseBenchmarkAdapter`)
- **Owner / Collaborator:** `@handle`

## Milestones
- [ ] Starter seeds (5–8 tasks) passing 7-stage coupled gate (`python -m rsi_harbor validate`)
- [ ] Week-1 Pilot (`rsi` vs `static` vs `naive` G0→G2) verified
- [ ] Full run (30–40 seeds × 5 arms + held-out + blind audit) submitted via PR to `RulerRevolt/website`
