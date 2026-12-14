<pre>
2021-01-15T02:47:33.304 INFO:tasks.ceph.mgr.x.smithi104.stderr:/home/jenkins-build/build/workspace/ceph-dev-new-build/ARCH/x86_64/AVAILABLE_ARCH/x86_64/AVAILABLE_DIST/centos8/DIST/centos8/MACHINE_SIZE/gigantic/release/16.0.0-9032-ga83a843c/rpm/el8/BUILD/ceph-16.0.0-9032-ga83a843c/src/osd/OSDMap.cc: In function 'int OSDMap::calc_pg_upmaps(ceph::common::CephContext*, uint32_t, int, const std::set<long int>&, OSDMap::Incremental*)' thread 7ff80fa55700 time 2021-01-15T02:47:33.304700+0000
2021-01-15T02:47:33.304 INFO:tasks.ceph.mgr.x.smithi104.stderr:/home/jenkins-build/build/workspace/ceph-dev-new-build/ARCH/x86_64/AVAILABLE_ARCH/x86_64/AVAILABLE_DIST/centos8/DIST/centos8/MACHINE_SIZE/gigantic/release/16.0.0-9032-ga83a843c/rpm/el8/BUILD/ceph-16.0.0-9032-ga83a843c/src/osd/OSDMap.cc: 4712: FAILED ceph_assert(osd_weight.count(i.first))
2021-01-15T02:47:33.305 INFO:tasks.ceph.mgr.x.smithi104.stderr: ceph version 16.0.0-9032-ga83a843c (a83a843c46a3fed51788b9b4ff9b5613bb5a855e) pacific (dev)
2021-01-15T02:47:33.305 INFO:tasks.ceph.mgr.x.smithi104.stderr: 1: (ceph::__ceph_assert_fail(char const*, char const*, int, char const*)+0x158) [0x7ff83682c3ca]
2021-01-15T02:47:33.305 INFO:tasks.ceph.mgr.x.smithi104.stderr: 2: /usr/lib64/ceph/libceph-common.so.2(+0x2765e4) [0x7ff83682c5e4]
2021-01-15T02:47:33.305 INFO:tasks.ceph.mgr.x.smithi104.stderr: 3: (OSDMap::calc_pg_upmaps(ceph::common::CephContext*, unsigned int, int, std::set<long, std::less<long>, std::allocator<long> > const&, OSDMap::Incremental*)+0x1216) [0x7ff836c79846]
2021-01-15T02:47:33.306 INFO:tasks.ceph.mgr.x.smithi104.stderr: 4: ceph-mgr(+0x2561ac) [0x564b276141ac]
2021-01-15T02:47:33.306 INFO:tasks.ceph.mgr.x.smithi104.stderr: 5: /lib64/libpython3.6m.so.1.0(+0x19cde7) [0x7ff83f821de7]
2021-01-15T02:47:33.306 INFO:tasks.ceph.mgr.x.smithi104.stderr: 6: _PyEval_EvalFrameDefault()
2021-01-15T02:47:33.306 INFO:tasks.ceph.mgr.x.smithi104.stderr: 7: /lib64/libpython3.6m.so.1.0(+0xf9754) [0x7ff83f77e754]
2021-01-15T02:47:33.307 INFO:tasks.ceph.mgr.x.smithi104.stderr: 8: /lib64/libpython3.6m.so.1.0(+0x179de0) [0x7ff83f7fede0]
2021-01-15T02:47:33.307 INFO:tasks.ceph.mgr.x.smithi104.stderr: 9: /lib64/libpython3.6m.so.1.0(+0x19d087) [0x7ff83f822087]
2021-01-15T02:47:33.307 INFO:tasks.ceph.mgr.x.smithi104.stderr: 10: _PyEval_EvalFrameDefault()
2021-01-15T02:47:33.307 INFO:tasks.ceph.mgr.x.smithi104.stderr: 11: /lib64/libpython3.6m.so.1.0(+0x179bf8) [0x7ff83f7febf8]
2021-01-15T02:47:33.307 INFO:tasks.ceph.mgr.x.smithi104.stderr: 12: /lib64/libpython3.6m.so.1.0(+0x19d087) [0x7ff83f822087]
2021-01-15T02:47:33.308 INFO:tasks.ceph.mgr.x.smithi104.stderr: 13: _PyEval_EvalFrameDefault()
2021-01-15T02:47:33.308 INFO:tasks.ceph.mgr.x.smithi104.stderr: 14: /lib64/libpython3.6m.so.1.0(+0x179bf8) [0x7ff83f7febf8]
2021-01-15T02:47:33.308 INFO:tasks.ceph.mgr.x.smithi104.stderr: 15: /lib64/libpython3.6m.so.1.0(+0x19d087) [0x7ff83f822087]
2021-01-15T02:47:33.308 INFO:tasks.ceph.mgr.x.smithi104.stderr: 16: _PyEval_EvalFrameDefault()
2021-01-15T02:47:33.308 INFO:tasks.ceph.mgr.x.smithi104.stderr: 17: /lib64/libpython3.6m.so.1.0(+0xfa0c6) [0x7ff83f77f0c6]
2021-01-15T02:47:33.309 INFO:tasks.ceph.mgr.x.smithi104.stderr: 18: _PyFunction_FastCallDict()
2021-01-15T02:47:33.309 INFO:tasks.ceph.mgr.x.smithi104.stderr: 19: _PyObject_FastCallDict()
2021-01-15T02:47:33.309 INFO:tasks.ceph.mgr.x.smithi104.stderr: 20: /lib64/libpython3.6m.so.1.0(+0x10d8f0) [0x7ff83f7928f0]
2021-01-15T02:47:33.309 INFO:tasks.ceph.mgr.x.smithi104.stderr: 21: _PyObject_FastCallDict()
2021-01-15T02:47:33.309 INFO:tasks.ceph.mgr.x.smithi104.stderr: 22: PyObject_CallMethod()
2021-01-15T02:47:33.310 INFO:tasks.ceph.mgr.x.smithi104.stderr: 23: (PyModuleRunner::serve()+0x66) [0x564b27610e86]
2021-01-15T02:47:33.310 INFO:tasks.ceph.mgr.x.smithi104.stderr: 24: (PyModuleRunner::PyModuleRunnerThread::entry()+0x1e5) [0x564b27611765]
2021-01-15T02:47:33.310 INFO:tasks.ceph.mgr.x.smithi104.stderr: 25: /lib64/libpthread.so.0(+0x814a) [0x7ff83540d14a]
2021-01-15T02:47:33.310 INFO:tasks.ceph.mgr.x.smithi104.stderr: 26: clone()
</pre>

/a/nojha-2021-01-15_01:03:38-rados-wip-38730-2021-01-14-distro-basic-smithi/5786839

previous occurrence https://tracker.ceph.com/issues/42052
