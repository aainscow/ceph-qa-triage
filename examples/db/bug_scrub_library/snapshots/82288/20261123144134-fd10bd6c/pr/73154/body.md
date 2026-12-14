<!--
  - Please give your pull request a title like

      [component]: [short description]

  - Please use this format for each git commit message:

      [component]: [short description]

      [A longer multiline description]

      Fixes: [ticket URL on tracker.ceph.com, create one if necessary]
      Signed-off-by: [Your Name] <[your email]>

    For examples, use "git log".
-->

Rebased onto main (4c0b3de3d37) now that https://github.com/ceph/ceph/pull/69112 has merged; three commits.

Design decision (Alex, 2026-11-23): a no-argument `osd pool migrate` creates its target from the pool creation defaults, as `osd pool create <name>` does, not as a copy of the source pool; `--inherit-params` is the explicit opt-in that copies the source. This replaces the behaviour that a14cc693bd6 kept on main ("a migration with no arguments gives its target the source pool's settings"), and pools.rst, which said both things, now says one.

With this PR:

- `ceph osd pool migrate <pool>` with no options creates the pool that `ceph osd pool create` would create with no options, from the pool creation defaults (`ceph osd pool default get`), as any other migrate does. Migrating an erasure coded pool with no options gives a replicated pool of the default size.
- A migration to the layout the pool already has moves every object for nothing but a new pool id, so it needs `--yes-i-really-mean-it`. The check compares the requested layout with the pool (`pool_has_layout()`); it used to fire on every no-argument migrate.
- `ceph osd pool migrate <pool> --inherit-params` gives the new pool all of the source pool's settings, its layout, zones and replica and the settings that `osd pool create` does not take (flags, EC optimizations, min_size, pool options, applications, quotas), so the migration copies every object without changing the pool. It takes no other pool parameter (EINVAL). On a pool that is already being migrated it succeeds without changing anything.
- A migrate of a pool prepared in the same pending update as an earlier migrate of it waits for that update (https://tracker.ceph.com/issues/82286). It used to rename the pool a second time, find the earlier migration's target under the pool's name, answer that the pool already exists and drop the pool's pending rename, so the update made two pools of the same name.

`ceph_test_rados`, `src/test/librados/list.cc` and the standalone tests that relied on the old copy pass `--inherit-params`. When `ceph_test_rados --migration-pg-count` or `--migration-enable-ec-optimizations` changes one setting it sends the pool's own type, erasure code profile and EC optimizations, or size, with the change, so that only that change is made.

The commit "qa/standalone: fix TEST_osd_pool_create_migrate_from" waits for the merge from 32 PGs to 2 instead of sleeping 10 s, and reads the source pool's id from the JSON dump, which lists the source of a migration.

Dropped from the earlier version of this PR: the rerun-after-election fix, which main has (https://tracker.ceph.com/issues/82287, resolved).

Tested on main 4c0b3de3d37: full build; `unittest_pool_create_params` (132) and `unittest_osd_monitor` (118) pass; of the ten migrate tests of `qa/standalone/mon/osd-pool-create.sh`, nine pass (`TEST_pool_migrate_takes_the_defaults`, `TEST_pool_migrate_inherit_params`, `TEST_pool_migrate_twice_in_one_update`, `TEST_pool_migrate_takes_create_arguments`, `TEST_pool_migrate_gives_target_own_rule_and_profile`, `TEST_pool_migrate_keeps_shared_rule_and_profile`, `TEST_pool_migrate_name_clash`, `TEST_pool_migrate_changes_profile_contents`, `TEST_pool_migrate_again_to_layout`); `TEST_osd_pool_create_migrate_from` ran out of scratch disk on the test host and is being rerun elsewhere with `ceph_test_rados --migrate-pool`.

## Checklist
- Tracker (select at least one)
  - [ ] References tracker ticket
  - [ ] Very recent bug; references commit where it was introduced
  - [x] New feature (ticket optional)
  - [ ] Doc update (no ticket needed)
  - [ ] Code cleanup (no ticket needed)
- Component impact
  - [ ] Affects [Dashboard](https://tracker.ceph.com/projects/dashboard/issues/new), opened tracker ticket
  - [ ] Affects [Orchestrator](https://tracker.ceph.com/projects/orchestrator/issues/new), opened tracker ticket
  - [x] No impact that needs to be tracked
- Documentation (select at least one)
  - [x] Updates relevant documentation
  - [ ] No doc update is appropriate
- Tests (select at least one)
  - [ ] Includes [unit test(s)](https://docs.ceph.com/en/latest/dev/developer_guide/tests-unit-tests/)
  - [x] Includes [integration test(s)](https://docs.ceph.com/en/latest/dev/developer_guide/testing_integration_tests/)
  - [ ] Includes bug reproducer
  - [ ] No tests

<details>
<summary>Show available Jenkins commands</summary>

- `jenkins test classic perf` [Jenkins Job](https://jenkins.ceph.com/view/all/job/ceph-perf-classic/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-perf-pull-requests/config/definitions/ceph-perf-pull-requests.yml)
- `jenkins test crimson perf` [Jenkins Job](https://jenkins.ceph.com/view/all/job/ceph-perf-crimson/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-perf-pull-requests/config/definitions/ceph-perf-pull-requests.yml)
- `jenkins test signed` [Jenkins Job](https://jenkins.ceph.com/job/ceph-pr-commits/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-pr-commits/config/definitions/ceph-pr-commits.yml)
- `jenkins test make check` [Jenkins Job](https://jenkins.ceph.com/job/ceph-pull-requests/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-pull-requests/config/definitions/ceph-pull-requests.yml)
- `jenkins test make check arm64` [Jenkins Job](https://jenkins.ceph.com/job/ceph-pull-requests-arm64/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-pull-requests-arm64/config/definitions/ceph-pull-requests-arm64.yml)
- `jenkins test submodules` [Jenkins Job](https://jenkins.ceph.com/view/all/job/ceph-pr-submodules/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-pr-submodules/config/definitions/ceph-pr-commits.yml)
- `jenkins test dashboard` [Jenkins Job](https://jenkins.ceph.com/view/all/job/ceph-dashboard-pull-requests/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-dashboard-pull-requests/config/definitions/ceph-dashboard-pull-requests.yml)
- `jenkins test dashboard cephadm` [Jenkins Job](https://jenkins.ceph.com/view/all/job/ceph-dashboard-cephadm-e2e/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-dashboard-cephadm-e2e/config/definitions/ceph-dashboard-cephadm-e2e.yml)
- `jenkins test api` [Jenkins Job](https://jenkins.ceph.com/view/all/job/ceph-api/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-pr-api/config/definitions/ceph-pr-api.yml)
- `jenkins test docs` [ReadTheDocs](https://readthedocs.org/projects/ceph/) | [Github Workflow Definition](https://github.com/ceph/ceph/blob/main/.readthedocs.yml)
- `jenkins test ceph-volume all` [Jenkins Jobs](https://jenkins.ceph.com/view/ceph-volume%20PR/) | [Jenkins Jobs Definition](https://github.com/ceph/ceph-build/blob/main/ceph-volume-cephadm-prs/config/definitions/ceph-volume-pr.yml)
- `jenkins test windows` [Jenkins Job](https://jenkins.ceph.com/job/ceph-windows-pull-requests/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-windows-pull-requests/config/definitions/ceph-windows-pull-requests.yml)
- `jenkins test rook e2e` [Jenkins Job](https://jenkins.ceph.com/view/all/job/ceph-orchestrator-rook-e2e/) | [Jenkins Job Definition](https://github.com/ceph/ceph-build/blob/main/ceph-rook-e2e/config/definitions/ceph-orchestrator-rook-e2e.yml)

You must only issue one Jenkins command per-comment. Jenkins does not understand
comments with more than one command.
</details>

🤖 Raised by [Claude Code](https://claude.com/claude-code).
