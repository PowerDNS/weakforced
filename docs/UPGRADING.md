# Upgrading

Steps to follow when upgrading a running wforce cluster, newest release
first. Read the section for every release you skip. See the
[CHANGELOG](https://github.com/PowerDNS/weakforced/blob/master/CHANGELOG.md)
for the full list of changes.

## Upgrading from 3.2.x (unreleased)

### Stats DB counts of busy keys

A bug present since 1.0.0 made the stats DBs (`newStringStatsDB`,
`newShardedStringStatsDB`) undercount keys that are read or written
often, e.g. the IP address or login of a steady client or of a slow
password-guessing attack. Such keys typically counted about half of
their real value, sometimes much less, and differently on each node.
Keys used now and then, and short bursts, were mostly not affected.

The counts are now exact, so busy keys count up to about twice as high
as before. Policies whose thresholds were tuned on real traffic with an
earlier version may now trigger more often:

* review those thresholds, in particular for steady senders;
* after upgrading, watch how often each policy triggers (for example
  the allow status metrics, `wforce_allow_status_total`) and compare
  with before.

Thresholds set from the policy's intent (e.g. "more than 600 failed
logins per hour") now behave as configured.

### Replication receive-queue drops

Replication messages dropped because a node's receive queue was full
are now counted in `wforce_replication_rcvd_queue_error_total` on that
node. They used to be counted in
`wforce_replication_send_queue_error_total`, in the series for the
sibling's IP address without a port. Alerts or dashboards on dropped
replication messages should include both metrics.

### Replication batching (`setSiblingBatch`)

Replication events can now be packed several to a packet with
`setSiblingBatch()`. Batching is off by default, and with it off the
replication packets are the same as in 3.2.x, so nodes of both versions
can run side by side. Older versions reject packets with more than one
event, so batching must only be enabled once every node that receives
replication runs the new version.

1. Upgrade every node without changing the config, one at a time if
   you like. This includes:
   * every wforce node that is a sibling of another, in all sites;
   * `replfwd`, if you use it;
   * nodes that are started later, e.g. by autoscaling.

   Check the version of each node with the `wforce_build_info` metric
   (and `replfwd_build_info` for replfwd), whose `version` label is
   the version the node runs; nodes still on 3.2.x don't have it. Or
   use `showVersion()` on the console, e.g.
   `wforce -c -e 'showVersion()'`.

2. Enable batching on each node by adding to the config file:

        setSiblingBatch(1400, 1)

   It applies to all siblings, so where it goes in the config file
   doesn't matter. A delay of 1 ms gives most of the benefit; see
   `setSiblingBatch` in wforce.conf(5) for the parameters.

   It can also be enabled on a running node from the console, e.g.
   `wforce -c -e 'setSiblingBatch(1400, 1)'`; keep it in the config
   file as well so it survives a restart. Nodes can be enabled one at a
   time, as all of them already accept batches after step 1.

3. Check the replication metrics:
   * `wforce_replication_sent_total` now counts packets, not events,
     so it drops;
   * `wforce_replication_sent_events_total` (new) counts the events
     sent, so it stays the same; divided by
     `wforce_replication_sent_total{status="ok"}` it gives the average
     number of events per packet;
   * `wforce_replication_rcvd_total{status="ok"}` still counts
     events, so it stays the same (or rises if events were being
     dropped before);
   * `wforce_replication_rcvd_total{status="error"}` stays at 0, and
     no "Invalid replication operation received" lines are logged. If
     they appear, a sibling still runs an older version.

   Dashboards or alerts that compare sent with received replication
   messages should use `wforce_replication_sent_events_total` instead
   of `wforce_replication_sent_total`, as the latter now counts
   packets.

To roll back, first disable batching on every node, with
`setSiblingBatch(0, 0)` on the console or by removing it from the config
and restarting, and only then downgrade. A downgraded node rejects the
batches the other nodes still send, and those events are lost.
