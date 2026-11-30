---
summary: Provides a reusable execution checklist for sequencing work, tracking blockers, and recording completion gates.
read_when:
  - creating an execution checklist from an approved spec
  - splitting a large execution checklist into phase files
---

# <Feature Slice Name> Tasks

## Status

- Active tasks: <Task IDs or none>
- Blockers: <Blockers or none>
- Updated: YYYY-MM-DD

## Task Checklist

List tasks in dependency order. Include project-relative paths and link to requirements or acceptance criteria where applicable. Follow `docs/specs/AGENTS.md` for task IDs and phase splitting.

- [ ] **<Task ID>** <Action> — depends on <Task IDs or none> — check with <Command or observable condition>

## Phase Routing

When phase checklists live in separate files, link to them and record cross-phase dependencies and exit conditions. Omit this section for a single checklist.

## Completion Gates

List the final checks and link to the agreed validation and acceptance criteria.

- [ ] <Completion gate and required evidence>
