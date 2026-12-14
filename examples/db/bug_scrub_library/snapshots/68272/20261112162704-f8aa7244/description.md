In teuthology some tests are failing because of very slow OSD shutdown procedure.
The connection-related section sometimes executes slowly.
<pre><code class="cpp">
  dout(10) << "Store synced" << dendl;

  op_tracker.on_shutdown();

  ClassHandler::get_instance().shutdown();
  client_messenger->shutdown();
  cluster_messenger->shutdown();
  hb_front_client_messenger->shutdown();
  hb_back_client_messenger->shutdown();
  objecter_messenger->shutdown();
  hb_front_server_messenger->shutdown();
  hb_back_server_messenger->shutdown();

  utime_t duration = ceph_clock_now() - start_time_func;
  dout(0) <<"Slow Shutdown duration:" << duration << " seconds" << dendl;
</code></pre>

The slowness only happens if "osd fast shutdown = false".
The only tests that have this are valgrind related, so overall it does not affect us much.

I inspected last 100 teuthology tests.
There are 205 occurrences of "Slow Shutdown duration".
Most of them finish below 1 second.
Below is the list of those that took more than 10s:
<pre>
2024-09-10T01:12:49.798+0000 adaf640  0 osd.5 0 Slow Shutdown duration:340.881923 seconds
lflores-2024-09-09_22:19:09-rados-squid-release-distro-default-smithi/7898534/remote/smithi165/log/ceph-osd.5.log.gz
--
2024-09-10T01:39:30.224+0000 b5b0640  0 osd.7 0 Slow Shutdown duration:65.925960 seconds
lflores-2024-09-09_22:19:09-rados-squid-release-distro-default-smithi/7898543/remote/smithi181/log/ceph-osd.7.log.gz
--
2024-09-10T01:37:59.168+0000 b5b0640  0 osd.2 0 Slow Shutdown duration:11.482573 seconds
lflores-2024-09-09_22:19:09-rados-squid-release-distro-default-smithi/7898543/remote/smithi038/log/ceph-osd.2.log.gz
--
2024-09-25T02:34:20.906+0000 adaf640  0 osd.7 0 Slow Shutdown duration:262.595250 seconds
skanta-2024-09-25_00:14:38-rados-wip-bharath4-testing-2024-09-24-1154-distro-default-smithi/7918904/remote/smithi149/log/ceph-osd.7.log.gz
--
2024-09-25T06:42:48.623+0000 adaf640  0 osd.1 0 Slow Shutdown duration:42.290634 seconds
skanta-2024-09-25_00:14:38-rados-wip-bharath4-testing-2024-09-24-1154-distro-default-smithi/7918978/remote/smithi016/log/ceph-osd.1.log.gz
2024-09-25T06:42:05.767+0000 adaf640  0 osd.0 0 Slow Shutdown duration:17.740830 seconds
skanta-2024-09-25_00:14:38-rados-wip-bharath4-testing-2024-09-24-1154-distro-default-smithi/7918978/remote/smithi016/log/ceph-osd.0.log.gz
--
2024-09-25T05:43:38.021+0000 adaf640  0 osd.2 0 Slow Shutdown duration:14.546942 seconds
skanta-2024-09-25_00:14:38-rados-wip-bharath4-testing-2024-09-24-1154-distro-default-smithi/7919013/remote/smithi116/log/ceph-osd.2.log.gz
2024-09-25T05:43:21.849+0000 adaf640  0 osd.1 0 Slow Shutdown duration:10.578048 seconds
skanta-2024-09-25_00:14:38-rados-wip-bharath4-testing-2024-09-24-1154-distro-default-smithi/7919013/remote/smithi116/log/ceph-osd.1.log.gz
--
2024-09-25T15:06:37.107+0000 adaf640  0 osd.1 0 Slow Shutdown duration:37.497633 seconds
akupczyk-2024-09-25_12:07:42-rados-wip-guits-squid-2024-09-25-0702-squid-distro-default-smithi/7919640/remote/smithi135/log/ceph-osd.1.log.gz
2024-09-25T15:05:57.246+0000 adaf640  0 osd.0 0 Slow Shutdown duration:198.974980 seconds
akupczyk-2024-09-25_12:07:42-rados-wip-guits-squid-2024-09-25-0702-squid-distro-default-smithi/7919640/remote/smithi135/log/ceph-osd.0.log.gz
--
2024-09-25T15:22:55.022+0000 adaf640  0 osd.1 0 Slow Shutdown duration:99.728573 seconds
akupczyk-2024-09-25_12:07:42-rados-wip-guits-squid-2024-09-25-0702-squid-distro-default-smithi/7919627/remote/smithi079/log/ceph-osd.1.log.gz
--
2024-09-25T15:23:22.913+0000 adaf640  0 osd.4 0 Slow Shutdown duration:11.692494 seconds
akupczyk-2024-09-25_12:07:42-rados-wip-guits-squid-2024-09-25-0702-squid-distro-default-smithi/7919627/remote/smithi194/log/ceph-osd.4.log.gz
2024-09-25T15:28:45.052+0000 adaf640  0 osd.5 0 Slow Shutdown duration:321.629988 seconds
akupczyk-2024-09-25_12:07:42-rados-wip-guits-squid-2024-09-25-0702-squid-distro-default-smithi/7919627/remote/smithi194/log/ceph-osd.5.log.gz
--
2024-09-11T14:09:54.422+0000 adaf640  0 osd.2 0 Slow Shutdown duration:19.335004 seconds
teuthology-2024-09-08_20:00:16-rados-main-distro-default-smithi/7894831/remote/smithi110/log/ceph-osd.2.log.gz
--
2024-09-11T14:09:28.273+0000 adaf640  0 osd.0 0 Slow Shutdown duration:60.305097 seconds
teuthology-2024-09-08_20:00:16-rados-main-distro-default-smithi/7894831/remote/smithi110/log/ceph-osd.0.log.gz
--
2024-09-11T14:11:29.547+0000 adaf640  0 osd.6 0 Slow Shutdown duration:71.745374 seconds
teuthology-2024-09-08_20:00:16-rados-main-distro-default-smithi/7894831/remote/smithi122/log/ceph-osd.6.log.gz
2024-09-11T14:11:59.281+0000 adaf640  0 osd.7 0 Slow Shutdown duration:28.260544 seconds
teuthology-2024-09-08_20:00:16-rados-main-distro-default-smithi/7894831/remote/smithi122/log/ceph-osd.7.log.gz
--
2024-09-11T02:58:21.293+0000 adaf640  0 osd.0 0 Slow Shutdown duration:197.940987 seconds
hyelloji-2024-09-10_17:16:14-rados-wip-hemanth-testing-2024-09-10-0723-distro-default-smithi/7899995/remote/smithi133/log/ceph-osd.0.log.gz
--
2024-09-10T19:38:18.925+0000 adaf640  0 osd.2 0 Slow Shutdown duration:84.854447 seconds
skanta-2024-09-10_15:30:27-rados-wip-bharath7-testing-2024-09-10-1409-distro-default-smithi/7899444/remote/smithi134/log/ceph-osd.2.log.gz
--
2024-09-10T19:36:44.489+0000 adaf640  0 osd.0 0 Slow Shutdown duration:118.550790 seconds
skanta-2024-09-10_15:30:27-rados-wip-bharath7-testing-2024-09-10-1409-distro-default-smithi/7899444/remote/smithi134/log/ceph-osd.0.log.gz
2024-09-10T19:38:58.287+0000 adaf640  0 osd.4 0 Slow Shutdown duration:32.693152 seconds
skanta-2024-09-10_15:30:27-rados-wip-bharath7-testing-2024-09-10-1409-distro-default-smithi/7899444/remote/smithi157/log/ceph-osd.4.log.gz
2024-09-10T19:39:36.208+0000 adaf640  0 osd.5 0 Slow Shutdown duration:34.004795 seconds
skanta-2024-09-10_15:30:27-rados-wip-bharath7-testing-2024-09-10-1409-distro-default-smithi/7899444/remote/smithi157/log/ceph-osd.5.log.gz
2024-09-10T19:40:56.076+0000 adaf640  0 osd.6 0 Slow Shutdown duration:77.261775 seconds
skanta-2024-09-10_15:30:27-rados-wip-bharath7-testing-2024-09-10-1409-distro-default-smithi/7899444/remote/smithi157/log/ceph-osd.6.log.gz
2024-09-10T19:44:04.892+0000 adaf640  0 osd.7 0 Slow Shutdown duration:186.757246 seconds
skanta-2024-09-10_15:30:27-rados-wip-bharath7-testing-2024-09-10-1409-distro-default-smithi/7899444/remote/smithi157/log/ceph-osd.7.log.gz
</pre>
