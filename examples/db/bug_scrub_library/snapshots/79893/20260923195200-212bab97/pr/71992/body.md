A laggy PG can serve neither reads nor writes until its lease is renewed.  Without a backoff its ops accumulate in waiting_for_readable while still holding osd_client_message_size_cap budget, and once that throttle is full the OSD stops reading from every client connection -- so one laggy PG makes all of the other PGs on that OSD unreachable as well.  Backing off hands the op back to the client instead, which keeps the rest of the OSD serving while the affected PG waits for its lease.

Related-to: https://tracker.ceph.com/issues/79893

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
  - [ ] Includes [integration test(s)](https://docs.ceph.com/en/latest/dev/developer_guide/testing_integration_tests/)
  - [x] Includes bug reproducer
  - [ ] No tests
