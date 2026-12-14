<pre>
Found testing https://github.com/ceph/ceph/pull/69112 (pool migration, not yet merged).

'ceph osd pool migrate' with no options created a copy of the source pool and needed
--yes-i-really-mean-it, while a migrate with any option took the defaults for every option not given.
pools.rst said that options not given came from the source pool. Even the copy lost the settings that
'osd pool create' does not take: EC optimizations, min_size, flags, pool options, applications and
quotas.

Tests and tools relied on the copy, and some were broken anyway:
- TEST_osd_pool_create_migrate_from could not pass: EPERM for the missing confirmation, then EBUSY
  because it slept 10 s for a merge from 32 PGs to 2, and the plain 'ceph osd dump' it read the source
  pool's id from does not list the source of a migration.
- ceph_test_rados --migration-pg-count and --migration-enable-ec-optimizations sent only that option,
  so an EC pool was migrated to a replicated one, or the migrate was refused, and ceph_test_rados aborted.

Fix: a migrate with no options creates the pool that 'osd pool create' would create with no options;
--inherit-params gives the new pool all of the source pool's settings (for now with no other
parameter); the docs, tests and ceph_test_rados follow. https://github.com/ceph/ceph/pull/73154
</pre>
