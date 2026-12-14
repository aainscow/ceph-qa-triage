<pre>
Two OSDs crashed the same way a minute apart in one rados:thrash-erasure-code job (ec_optimizations on,
balance_reads on, jerasure k=4 m=2 cs=16k, num_zones 1, pool snaps + overwrites, bluestore compression zlib
aggressive), build b6d0b6865a1 = main 0cb54484949 + PRs 73794/74028 (which touch neither EC nor BlueStore):

    ./src/include/interval_set.h: 554: FAILED ceph_assert(len > 0)
     2: ceph-osd(+0x58e16f)
     3: (ECCommon::RecoveryBackend::continue_recovery_op(ECCommon::RecoveryBackend::RecoveryOp&, RecoveryMessages*)+0xc46)
     4: (ECCommon::ReadPipeline::complete_read_op(ECCommon::ReadOp&&)+0x85)
     5: (ECBackend::handle_sub_read_reply(pg_shard_t, ECSubReadReply&, ZTracer::Trace const&)+0x28ee)

Job: http://pulpito.front.sepia.ceph.com/aainscow-2026-11-20_07:53:11-rados:thrash-erasure-code-wip-aainscow-poolmig-bit54-qa2-261119-distro-default-smithi/774863/
osd.15 (smithi182) at 08:20:41, osd.8 (smithi101) at 08:21:34. The thrasher then timed out waiting for osd.8's
admin socket, which is the job's recorded failure reason.

Both primaries were in continue_recovery_op's READING case, building the PushOp for the shard they had read
from their own store: a clone (snap 0x65 / 0x6a) of about 2.9 MB, second 1 MiB of recovery, shard 0 read
locally at shard offset 262144~262144, read_result buffers_read = {0:{262144~262144(262144)}}; the first
PushOp of the iteration (osd.8, shard 1 from osd.12) was fine, the one built from the local read asserted.

shard_extent_map_t::get_sparse_buffer (ECUtil.h) does, for every bufferptr of the shard's bufferlist,
    if (!bp.is_zero_fast()) { iset.insert(off, bp.length()); ... }
is_zero_fast() is true only for a raw_zeros-backed ptr, so a zero-length ptr backed by anything else reaches
interval_set::insert with len 0 and aborts. bufferlist allows zero-length nodes: push_back() drops them but
append(const ptr&, off, len) does not, and substr_of() copies a mid-list zero-length node through
(howmuch = 0). ZlibCompressor::decompress appends `out.append(ptr, 0, have)` without checking have, and its
inner loop runs an extra inflate() whenever a round fills the 4 KiB output exactly; when the compressed input
spans more than one bufferptr that extra round yields have = 0 in the middle of the output, so a compressed
BlueStore blob can come back with a zero-length node inside the data. A standalone probe against the main build (zero_ptr_probe.cc, attached) shows the chain:
    bufferlist::append(ptr,0,0): length 0 buffers 1 zero-length nodes 1
    zlib: plain 4096 -> out buffers 2, zero-length node at index 1 (trailing; same for 8192 and 65536)
    zlib, compressed input split into two ptrs: 49 of 2329 split points put the zero-length node mid-list,
    and substr_of(whole) / substr_of(first 4096) carry it through.
BlueStore assembles a compressed blob's input from one bufferptr per physical extent, so a fragmented
compressed blob whose extent boundary falls on a 4 KiB output boundary returns data with a zero-length node
inside; get_sparse_buffer then aborts the primary.

No run of this facet on main since the zones merge (0cb54484949, 2026-11-13) was found in paddles; the last
main thrash-erasure-code runs (mattywilliams 2026-11-16 on 2b393475d95 of 11-05, aainscow 11-09, mattywilliams
10-30) have no job with this assert, so this is either rare or newly reached.

Suggested fixes (any one prevents the abort; the first two fix the cause):
  1. ZlibCompressor: only append when have > 0 (three sites), and the same check in the other compressors.
  2. bufferlist::append(const ptr&, off, len): return when len == 0, as push_back() already does.
  3. get_sparse_buffer: skip zero-length ptrs (the EC side should not abort on a legal bufferlist).
A recreate unit test: decompress a compressed buffer split into two ptrs at the right point, feed the result
to get_sparse_buffer (or build the bufferlist directly with append(ptr, 0, 0)).
</pre>

Raised by Claude Code (https://claude.com/claude-code).
