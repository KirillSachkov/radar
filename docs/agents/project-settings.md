# Project settings

## Workflow

Use the installed Matt Pocock skills as needed. For investigation start with research or wayfinder. Resolve terms with domain-modeling. Draft with to-spec. Keep requirements in SPEC.md and link the revision from the issue. Split approved scope with to-tickets on assignment. For a single ticket use implement, for an explicitly assigned set use implement-spec. Follow tdd, code-review and pr for implementation. Track bugs with diagnosing-bugs. Use [the tracker](issue-tracker.md).

- Workplace: current checkout on a dedicated branch for implementation. Keep other writers' changes intact.
- Delivery route: PR for changes after initial setup. Owner decides merges and rollout.
- Delivery checks: python3 scripts/check.py and git diff --check. Run the affected [behavior checks](../verification.md) for the claim being made.
- Required CI: project-check on the exact revision.
- After merge: clean up only your own temporary resources.
- Verification: reproduce the changed behavior before delivery. Record the revision, input, result, and omissions. Distinguish upstream checks from Radar end-to-end checks.
- Verifier: author checks the work. Independent review for implementation.
- Verification report: local .evidence/ with a sanitized summary on the issue or PR.
- Testing strategy: [acceptance plan](../verification.md). For dependency updates follow [ADR 1](../adr/0001-horizon.md).
