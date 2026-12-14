Every auth write seems to get slower as a cluster gains auth entities. We are testing one cephx identity per (volume, hypervisor), so tens of thousands of entities, and there a single `auth get-or-create` takes more than half a second, and concurrent writes drop to about one per second.

I think it comes from `AuthMonitor::check_health()`: it runs on every auth proposal and parses the caps and checks the key type of every entity, under the monitor lock.

- The first commit keeps the health verdicts of the committed entities that have something to report, and updates them from the incrementals `update_from_paxos()` applies. They are rebuilt after a full load, a reset, or a change of `mon_auth_validate_all_caps`. A pending incremental now replaces the verdict of its entity instead of adding to it, so the health stored with a proposal matches the entities of that proposal.
- The second commit bounds the detail of `AUTH_BAD_CAPS` and `AUTH_INSECURE_*_KEY_TYPE` to `mon_health_max_detail` entities, as PG health checks do. The whole health map is stored with every proposal, and on a cluster where clients still have `aes` keys, every client entity was listed on each auth write. The summary still counts them all.

With both commits backported to 20.2.4, a get-or-create with 35,000 entities went back to about the cost of an empty cluster, and concurrent writes were roughly 10 times faster. `qa/standalone/mon/auth-health.sh` covers bad caps raised, fixed and removed, a leader failover, a monitor restart, the option toggle, and the detail bound.

Fixes: https://tracker.ceph.com/issues/81958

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
  - [ ] Includes [unit test(s)](https://docs.ceph.com/en/latest/dev/developer_guide/tests-unit-tests/)
  - [x] Includes [integration test(s)](https://docs.ceph.com/en/latest/dev/developer_guide/testing_integration_tests/)
  - [ ] Includes bug reproducer
  - [ ] No tests
