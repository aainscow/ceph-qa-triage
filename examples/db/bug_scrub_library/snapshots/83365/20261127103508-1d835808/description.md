/a/skanta-2026-11-15_00:27:24-rados-wip-bharath8-testing-20261114.052149-main-distro-default-trial/766445

Seen in QA run #83168 (wip-bharath8-testing-20261114.052149-main, sha1 57884a57563909bdead6c1e072b3ec72298dbccb).

  description: rados/thrash-erasure-code/{ceph clusters/fixed-4 erasure-code/{ec_optimizations/off/{off profile/shec-k=4-m=3-c=2} fast/fast} mon_election/classic msgr-failures/few objectstore/{bluestore/{alloc$/{bitmap} base mem$/{low} onode-segment$/{1M} write$/{v2/{compr$/{no$/{no}} v2}}}} pool-migration$/{none-2} rados recovery-overrides/{more-async-recovery} supported-random-distro/{rocky_10} thrashers/fastread thrashosds-health workloads/rados-bench}

Failure: reached maximum tries (800) after waiting for 4800 seconds

h3. Summary

The radosbench task times out waiting for "rados bench" to finish. The write phase is normal (155s), but the cleanup phase (deleting the benchmark objects) takes 6327s because recovery of the thrashed EC pool (pool 3, SHEC k=4 m=3 c=2) is extremely slow and the deletes are blocked on missing objects.

This looks like #72879 (same symptom) but the known root cause of #72879 does not apply here - see "Differences from #72879". This should be treated as a separate issue until proven otherwise.

h3. Timeline

<pre>
2026-11-15T04:17:50.694 ... rados --no-log-to-stderr --name=client.0 --pool=unique_pool_0 bench --concurrent-ios=16 --object-size=65536 --block-size=65536 150 write
2026-11-15T04:20:26.745 ...stdout:Total time run:         155.478
2026-11-15T04:20:26.747 ...stdout:Max latency(s):         45.8234
2026-11-15T04:20:27.766 ...stderr:Cleaning up (deleting benchmark objects)
2026-11-15T05:39:11.137 ERROR:teuthology.run_tasks:Saw exception from tasks.
  File ".../qa/tasks/radosbench.py", line 289, in task
    run.wait(radosbench.values(), timeout=timeout)
teuthology.exceptions.MaxWhileTries: reached maximum tries (800) after waiting for 4800 seconds
...
2026-11-15T06:05:54.967 ...stderr:Removed 147704 objects
2026-11-15T06:05:54.967 ...stderr:Clean up completed and total clean up time :6327.2
</pre>

The bench process did eventually finish its cleanup (at 06:05, 26 minutes after teuthology gave up), so nothing was hung - it was only very slow.

The 6 other jobs in the same run with workloads/rados-bench passed, with cleanup times of 76-350s per bench even when they wrote more objects (e.g. 766287 wrote 304,677 objects and cleaned up in 350s). None of those used the SHEC plugin (they used isa, jerasure and the default profile).

h3. What the logs show

pg dumps in teuthology.log (3355 of them) show the pool was heavily degraded and misplaced when cleanup started, following pool pg_num grow/shrink and an OSD out/in by the thrasher (2 grows, 3 shrinks of unique_pool_0, osd.9 removed and re-added at 04:17-04:18):

<pre>
time      objects  degraded  misplaced  bytes recovered
04:20:24   147603    97300    205812
04:30      142589    96194    195352      1.27 GB
05:00      126487    14623    174304      2.07 GB
05:30      100304        0     43062      3.41 GB
06:00       40362        0     17253      3.65 GB
</pre>

Recovery ran at roughly 0.45 MB/s overall between 04:30 and 06:00 (about 2.4 GB in 90 minutes). Some individual PGs made no progress for a long time, e.g. PG 3.d stayed in active+recovery_wait+undersized+degraded+remapped with 14623 degraded objects from 04:30 until it went clean between 05:15 and 05:30. PGs 3.13 and 3.14 (both with osd.1 in the acting set) were the last to recover and were still recovering until about 06:05. PG 3.17 sat in backfill_toofull from at least 04:30 to 05:15 although every OSD had about 98% free space (consistent with "osd debug reject backfill probability: .1" in this job's config).

dump_blocked_ops (run by the thrasher's do_dump_ops) on osd.1 shows the bench cleanup deletes waiting for missing objects within minutes of cleanup starting:

<pre>
2026-11-15T04:23:08 ... osd.1 dump_blocked_ops
  "description": "osd_op(client.4759.0:149145 3.13s0 3:c8da762f:::benchmark_data_trial132_29361_object1438:head [delete] snapc 0=[] ondisk+write+known_if_redirected+supports_pool_eio e184)",
  "initiated_at": "2026-11-15T04:22:35.143762+0000",
  "age": 33.712256170000003,
  "flag_point": "waiting for missing object"
</pre>

Health samples show SLOW_OPS on osd.1 at 05:00 (1 slow op, 36s), 05:10 (164s) and 05:30 (1248s).

h3. Differences from #72879

#72879 was root-caused to CPU starvation caused by software compression combined with debug-20 logging, which made OSD op threads miss their suicide/heartbeat timeouts, so OSDs were marked down and repeatedly re-peered. The fix was PR #66384 (merged 2025-12-03). The relevant commits (e.g. 7264ee9e434 "osd: reset_tp_timeout should reset timeout for all shards") are in the tested branch.

This job differs:

* No compression: compr$/{no$/{no}} (#72879 failures were with bluestore compression).
* No OSD flapping seen: in the 16 / 16 up OSDs reported by every health sample I checked (04:20-06:05), and mon quorum a,b,c was full throughout. I could not look for "wrongly marked me down" because the OSD logs are missing (see below), so short flaps are not excluded.
* The EC profile is SHEC k=4 m=3 c=2 with erasure-code/ec_optimizations/off and fast/fast (ec fast read true), thrashers/fastread. #72879 was seen with the default thrasher and other profiles.
* The first recorded blocked ops are waiting for missing objects, not stuck in peering.

The error-injection and EC combination in this job is unusual, so if there is a code bug it is likely tied to this specific combination. Please only dupe other occurrences of this failure here if they use a very similar configuration.

h3. Test configuration that is probably relevant (all deliberately aggressive)

<pre>
debug osd: 20, debug bluestore: 20, debug rocksdb: 10, debug bluefs: 20, debug ms: 1
osd debug reject backfill probability: 0.1
osd max backfills: 3
osd_async_recovery_min_cost: 1   (recovery-overrides/more-async-recovery)
osd mclock profile: high_recovery_ops
osd op queue: debug_random, osd op queue cut off: debug_random
ms inject socket failures: 5000 (msgr-failures/few)
bluestore allocator: bitmap, onode segment size 1M, write v2
thrashosds: chance_pgnum_grow 1, chance_pgnum_shrink 1, chance_pgpnum_fix 1, min_in 4, bdev_inject_crash 2
thrasher side threads: do_sighup (0.1s), do_optrack_toggle (2s), do_noscrub_toggle (2s), do_dump_ops
</pre>

h3. What is not known

The OSD and mon logs were not archived, so the root cause of the slow recovery is NOT known. /var/log/ceph on trial058 filled up ("problem writing to /var/log/ceph/ceph-osd.1.log: (28) No space left on device", first seen at 04:52:29, about 35 minutes after the bench started), and the teardown "gzip -5 ... /var/log/ceph" failed with the same error. The job has no remote/*/log directory. Only syslog, audit.log and data/mon.a.tgz were archived. The ENOSPC and the later teardown errors (tar of /var/lib/ceph/mon/ceph-b, selinux audit log copy, syslog) are consequences of the job running for ~1h50m with debug 20, not the cause of the timeout.

It is also not known whether this reproduces, or whether it happens on main (this was seen once, in a QA run whose PRs do not touch recovery).

h3. How to recreate

The goal is to get the OSD logs. The timeout in qa/tasks/radosbench.py is not configurable from the yaml. It is derived from the workload time:

<pre>
        timeout = config.get('time', 360) * 30 + 300     # radosbench.py:286, 150 * 30 + 300 = 4800
</pre>

Suggested approach (not yet tried):

# Schedule the same job (same description, in particular the shec-k=4-m=3-c=2 profile, ec_optimizations/off, fast/fast, thrashers/fastread, workloads/rados-bench, msgr-failures/few, rocky_10) on a test branch. For example, filter on the job description keywords with "teuthology-suite --filter-all" and repeat it a number of times (-n), since reproducibility is not known.
# On that test branch, change radosbench.py to use a timeout of about 1000s (e.g. "timeout = 1000") so the job fails and archives its logs well before /var/log/ceph fills up (ENOSPC started about 35 minutes into the workload; a passing bench takes 150s write + 76-350s cleanup, so 1000s should still leave margin). Do not reduce 'time' in the yaml instead: that shortens the write phase and changes the workload.
# When a job fails with the timeout, check that remote/*/log/ceph-osd.*.log.gz are present, then look at the primary of the stuck PG (osd.1 in this job, PGs 3.13/3.14) for "waiting for missing object", recovery/backfill reservation messages, and any "wrongly marked me down" / heartbeat_map timeout messages.

h3. Related

* Related to #72879 (same symptom; different root cause - see above).
* Not related: #83026 has the same failure_reason text but a different cause (thrasher assertion in test_pool_min_size with the minsize_recovery thrasher).
