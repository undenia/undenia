# Governance

Undenia is an open source project licensed under Apache 2.0. This document describes how decisions are made.

## Principles

- **Open by default** — discussions, design proposals and the roadmap are public.
- **Merit and trust** — responsibility is earned through sustained, quality contributions.
- **Neutral evidence** — the code that produces and verifies evidence stays open source. It will never be moved under a proprietary license.

## Roles

| Role | Who | Can |
| --- | --- | --- |
| Contributor | Anyone who opens an issue or pull request | Propose changes |
| Reviewer | Contributors with a track record on a component | Review and approve pull requests on that component |
| Maintainer | Listed in [MAINTAINERS.md](MAINTAINERS.md) | Merge, release, triage, accept design proposals |

### Becoming a reviewer or maintainer

A maintainer nominates the person in a public issue. The nomination is accepted if a majority of maintainers approve within two weeks and none objects with a stated reason. Inactive maintainers (six months without activity) move to emeritus status.

## Decision making

1. Day-to-day changes: lazy consensus through pull request review.
2. Significant changes (event format, cryptography, trust model, new component): a design proposal in [`design/`](design/), open for comments at least one week.
3. If consensus cannot be reached, maintainers vote; a simple majority decides.

## Company involvement

Undenia is currently operated by Dharana, which also sells the hosted Undenia platform. During the early phase, the company holds the maintainer seats. Our goal is to broaden maintainership and, once the project is mature, to place it under a neutral foundation such as the CNCF.

## Changes to this document

Changes to governance require a pull request approved by two thirds of maintainers.
