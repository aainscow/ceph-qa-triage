h2. Summary

On a Rook-deployed Ceph 19.2.2 (squid) cluster, a single silently-hung TCP connection between two OSDs on the cluster network causes a cluster-wide client I/O freeze lasting ~15–30 minutes, after which all parked ops release in a single burst. No OSD is ever marked @down@ and no @HEALTH@ condition reflects the true cause; only @slow ops@ / laggy PGs appear. This is an amplification: one stalled replication connection on a couple of PGs takes an entire primary OSD (and thus a large fraction of client I/O) offline.

h2. Environment

Ceph v19.2.2 (squid), BlueStore, replicated pools size=3
Deployed via Rook 1.16.9 (Kubernetes)
12 OSDs (osd.0–osd.11), 256 PGs, RBD workloads (RBD PVCs)
@osd_client_message_cap@ = 256 (default), separate public/cluster networks, msgr2

h2. Observed behavior / mechanism

A TCP connection carrying replication + PG-lease traffic between a primary and one replica OSD hangs silently, no RST/FIN; one endpoint simply stops ACKing for ~15–30 min. Kernel default @net.ipv4.tcp_retries2=15@ means the kernel does not surface the error for ~15 min, so Ceph's messenger never faults/reconnects the connection.
OSD heartbeats stay green (they use the dedicated @hb_front@/@hb_back@ messengers on separate sockets), so no OSD is marked down and @mon_osd_min_down_reporters@ / voting never engages.
The affected PG(s) cannot renew the read-lease (@MOSDPGLease@/@MOSDPGLeaseAck@ ride the stalled cluster connection) → PG goes @laggy@ / "waiting for readable" and stops serving.
Clients keep sending ops to those PGs; each op occupies a slot in the per-OSD @throttle-osd_client_messages@ (cap 256). Within a minute the cap saturates.
Once the client-message cap is exhausted, the messenger stops reading from ALL client sockets on that OSD. Now even the many healthy PGs whose primary is that OSD become unreachable — not broken, just unread.
Client threads block in @D@ state; on RBD PVCs, worker threads all wedge and the pod stops issuing I/O entirely (observed as 0 traffic / 0 %util). Other OSDs go idle from starvation, not blockage.
When the hung socket eventually recovers, everything releases in one burst.

h2. Evidence (perf dump, @ceph tell osd.* perf dump@)

Local op path is healthy everywhere (rules out disk/BlueStore):

@osd.op_latency.avgtime@ ≈ 2–6 ms, @osd.subop_latency.avgtime@ ≈ 0.5–1.2 ms across all OSDs.
But the per-OSD client-message throttle is saturating millions of times, and only on specific primaries:

@throttle-osd_client_messages.max@ = 256 (all OSDs)
@throttle-osd_client_messages.get_or_fail_fail@:
** osd.0 = 25,033,644
** osd.10 = 14,822,900
** osd.2 = 14,247,123
** osd.6 = 10,269,251
** vs osd.1 = 6,919, osd.4 = 10,160, osd.7 = 3,462 (essentially never)

@wait.sum@ on that throttle is 0, i.e. the messenger fails fast and stops reading rather than blocking, which is exactly why all client sockets on the OSD stall. Heavy @msgr_created_connections@ churn (up to ~1.1M created vs ~25 active) is also present on some OSDs, indicating repeated reconnects.

Node kernel logs (dmesg + @journalctl -k@) for all storage hosts show no disk/NVMe errors, no @hung_task@, no OOM, no NIC link-down/reset over the incident window, consistent with a silent one-directional TCP stall rather than a hardware fault.

h2. Why this is a Ceph-level concern

The trigger (a silently half-open TCP connection) is below Ceph, but Ceph's handling turns a 2-PG replication stall into a whole-OSD, cluster-wide client outage because:

the read-lease cannot be revoked from a peer whose heartbeats still pass (known limitation), and
@osd_client_message_cap@ back-pressure is per-OSD and global to all client sockets — there is no per-PG/per-client fairness, so laggy PGs starve healthy ones on the same OSD.
