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

The mgr balancer in upmap mode can abort ceph-mgr with
`OSDMap.cc: FAILED ceph_assert(osd_weight.count(oid))` in `OSDMap::calc_deviations()`
(https://tracker.ceph.com/issues/48896). This happens when CRUSH maps a PG to an OSD
whose CRUSH weight is 0.

**How it happens.** straw2 returns the first item of a bucket when every item in it has
weight 0. The chosen leaf is then checked only against the OSD's reweight (in/out), not
its CRUSH weight. Take a rule with several `take` steps, such as the legacy stretch-mode
rule `take site1; chooseleaf ...; emit; take site2; chooseleaf ...; emit`. If every OSD
of one site is crush-reweighted to 0 while it is still in, the first OSD of that site
goes into every up set. `build_pool_pgs_info()` counts the PGs on that OSD, but
`get_osds_weight()` leaves the OSD out of the weight map. The other site keeps
`osd_weight_total` above 0, so the existing early return does not fire, and
`calc_deviations()` asserts. With one OSD per `take`, the PGs stay full size and
active+clean, so the balancer aborts the active mgr on every run. The same core shows up
now and then in `qa/standalone/mon-stretch/mon-stretch-uneven-crush-weights.sh`, which
sets both OSDs of one zone to CRUSH weight 0.

**When it can happen.** Zero CRUSH weight alone is not enough. Adding OSDs at weight 0, or draining an OSD or a host, does not trigger it with the rules Ceph creates (`take default` followed by `chooseleaf` over hosts): straw2 never picks a zero-weight item while any sibling has weight. It also needs a manually created CRUSH rule whose `take` reaches only zero-weight items. Examples are a rule with one `take` per site (as written for stretch clusters) while a whole site is crush-reweighted to 0 but still in, or, from reading straw2 but not tested, a device-class rule whose class has only zero-weight OSDs.

**Fix.** `calc_pg_upmaps()` logs an error and returns without changes when an OSD in an
up set has no weight under the pool's rule. Upmaps cannot move those PGs to a weighted
OSD in the same subtree. `total_pgs` also counts the copies on the unweighted OSD, so
the targets for the rest of the pool would be wrong too. The mgr balancer and
`osdmaptool --upmap` call `calc_pg_upmaps()` for one pool at a time, so other pools are
still balanced.

**Relation to https://github.com/ceph/ceph/pull/53736** (closed without merging). That
PR kept zero-weight OSDs in the weight map. As its author found while writing a test,
this only moves the abort to `ceph_assert(target > 0)`: a zero weight gives a zero
target, and `calc_deviations()` divides by the target. He also could not find how a
zero-weight OSD gets into an up set, so there was no reproducer. This PR leaves the
weight map and both asserts as they are. Instead it skips the pool when its mapping does
not follow its weights, and the new unit test reproduces the trigger.

One commit, `osd/OSDMap: skip calc_pg_upmaps when an up OSD has no weight`, with the fix and
`OSDMapTest.BUG_48896`. The test builds a two-datacenter rule with one `take` per datacenter, sets
both OSDs of dc-0 to CRUSH weight 0 (still in), and checks that every PG still maps to osd.0. It
then runs `calc_pg_upmaps()` and checks that no PG is upmapped to a zero-weight OSD.

Testing (Debug build):
- `unittest_osdmap --gtest_filter=OSDMapTest.BUG_48896` without the `OSDMap.cc` change aborts with
  `FAILED ceph_assert(osd_weight.count(oid))` in `calc_deviations()`. With the fix it
  passes.
- Full `unittest_osdmap` with the fix: all 46 tests pass. Only the new test reaches the new
  early return.

## Contribution Guidelines
- To sign and title your commits, please refer to [Submitting Patches to Ceph](https://github.com/ceph/ceph/blob/main/SubmittingPatches.rst).

- If you are submitting a fix for a stable branch (e.g. "quincy"), please refer to [Submitting Patches to Ceph - Backports](https://github.com/ceph/ceph/blob/master/SubmittingPatches-backports.rst) for the proper workflow.

- When filling out the below checklist, you may click boxes directly in the GitHub web UI.  When entering or editing the entire PR message in the GitHub web UI editor, you may also select a checklist item by adding an `x` between the brackets: `[x]`.  Spaces and capitalization matter when checking off items this way.

## Checklist
- Tracker (select at least one)
  - [x] References tracker ticket
  - [ ] Very recent bug; references commit where it was introduced
  - [ ] New feature (ticket optional)
  - [ ] Doc update (no ticket needed)
  - [ ] Code cleanup (no ticket needed)
- Component impact
  - [ ] Affects [Dashboard](https://tracker.ceph.com/projects/dashboard/issues/new), opened tracker ticket
  - [ ] Affects [Orchestrator](https://tracker.ceph.com/projects/orchestrator/issues/new), opened tracker ticket
  - [x] No impact that needs to be tracked
- Documentation (select at least one)
  - [ ] Updates relevant documentation
  - [x] No doc update is appropriate
- Tests (select at least one)
  - [x] Includes [unit test(s)](https://docs.ceph.com/en/latest/dev/developer_guide/tests-unit-tests/)
  - [ ] Includes [integration test(s)](https://docs.ceph.com/en/latest/dev/developer_guide/testing_integration_tests/)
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

🤖 Generated with [Claude Code](https://claude.com/claude-code)
