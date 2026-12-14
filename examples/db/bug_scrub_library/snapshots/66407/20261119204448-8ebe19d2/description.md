Context and situation:
To prevent a bunch of unneeded discussion, I am doing "odd" things with PGs and that really isn't the issue here.  So I will avoid talking about it.
In my case, I have norebalance set and have added a new OSD.  For the moment, I don't want any PG movement, so I have a script that will go though all PG groups and:
* Save their acting location.
* Run rm-pg-upmap-items and allow ceph to calculate new locations.
* Run osd pg-upmap-items to map their acting location to their target location.
 
What I have found is that a small percentage of PGs will not completely accept the mapping.  This percentage is about equal to the size of the new OSD relative to the possible target OSDs.

So I am assuming that this could be:
* An expected behavior that I simple do not understand (alright, I can live with that).
* A behavior that is caused by an OSD with zero PGs on it and not being marked as out causing the math to "force" the issue (not necessarily an issue then, even if it's unexpected behavior).
* An actual bug that should be addressed (why I am posting today).

Here is an example with a PG group:

<pre><code class="shell">
#Clear the current mapping:
root:/dev/shm# ceph osd rm-pg-upmap-items 26.73
clear 26.73 pg_upmap_items mapping
</code></pre>

<pre><code class="shell">
#Recheck out state
root:/dev/shm# ceph pg dump > dump.json
root:/dev/shm# grep 26.73 dump.json | grep -e '.*\[.*,.*,.*,.*,.*,.*\].*\[.*,.*\].*' | cut -d '[' -f 2-10 | cut -d ']' -f 1-2

#Reformatted Output:
#Target:
1,14,12,10,18,16,4,6,7,3,19,5
#Acting:
13,19,12,18,21,20,4,6,11,3,10,5
</code></pre>

<pre><code class="shell">
#Lets remap all pending moves back to the current acting OSD:
root:/dev/shm# ceph osd pg-upmap-items 26.73 1 13 14 19 12 12 10 18 18 21 16 20 4 4 6 6 7 11 3 3 19 10 5 5
from osd.12 == to osd.12, from osd.4 == to osd.4, from osd.6 == to osd.6, from osd.3 == to osd.3, from osd.5 == to osd.5, set 26.73 pg_upmap_items mapping to [1->13,14->19,10->18,18->21,16->20,7->11,19->10]
</code></pre>

<pre><code class="shell">
#Get the new map:
root:/dev/shm# ceph pg dump > dump.json
root:/dev/shm# grep 26.73 dump.json | grep -e '.*\[.*,.*,.*,.*,.*,.*\].*\[.*,.*\].*' | cut -d '[' -f 2-10 | cut -d ']' -f 1-2

#Reformatted Output:
#Target:
13,14,12,10,21,20,4,6,11,3,19,5
#Acting:
13,19,12,18,21,20,4,6,11,3,10,5
</code></pre>
