We're testing a setup with one cephx identity per (volume, hypervisor), so a cluster can end up with tens of thousands of auth entities. Every auth write seems to get slower as entities are added. With about 35,000 entities, a single ceph auth get-or-create takes over half a second instead of about 10 ms. With several clients creating or updating identities at once, throughput drops to about one write per second, and read commands sent to the leader queue behind those writes.

I think the cause is AuthMonitor::check_health(). It runs on every auth proposal and walks every entity, under the monitor lock, to parse its caps and check its key type. Since the monitor applies auth writes one at a time, that full walk is paid on every write.

There also seems to be a second, smaller issue. The AUTH_BAD_CAPS and AUTH_INSECURE_*_KEY_TYPE checks list every affected entity in their detail, and the whole health map is stored with every proposal. On a cluster where all clients still have aes keys, every client entity ends up listed on every auth write.

We have a patch that keeps per-entity health results and updates them from the incrementals, plus a qa/standalone test. I'll link the PR here. On a benchmark of 35,000 entities, we observed a performance improvement of approx 26x.
