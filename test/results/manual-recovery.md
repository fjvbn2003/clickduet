# Operator recovery after losing one guest

[Raw observations and full CLI SHA-256](manual-recovery.json) · [Recovery steps](../../docs/recovery.md) · [한국어 복구 절차](../../docs/recovery.ko.md)

Two independent trials on 2026-12-14 UTC. Two Rocky Linux 9.8 guests
on different KubeVirt workers, SELinux enforcing, rootless Podman 5.8.2,
WireGuard between the guests. Three isolated pairs shared those two
hosts. No supervisor was configured to restart the containers.

| Run | CLI SHA-256 prefix | Delay before first probe | Confirm to write | Rejoin | A values | B values |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | `000a820feb99` | 189 s | 20.58 s | 9.13 s | 3 / 3 | 3 / 3 |
| 2 | `000a820feb99` | 71 s | 20.91 s | 16.85 s | 3 / 3 | 3 / 3 |

1. Write `v1` to A. Confirm both copies are healthy and match. A plan
   on B must fail while A still answers.
2. Send `SIGKILL` to the test processes on A, then halt its guest.
   Independently confirm the VM is stopped, restart is blocked and its
   instance and launcher are gone. The delay above starts at the kill
   request and ends before the first service probe in the group.
3. B reports `peer_unavailable` with exit 1 and still reads `v1`.
   It keeps its role, even when asked to accept loss without confirmation.
   Planning alone also leaves its role unchanged.
4. Review on B. Recheck A's fence. Explicitly approve this test only.
   Confirm B's role and old value, write `v2` and read both values.
   The confirmation interval includes these checks. It excludes the
   outage, isolation work, human decision and client reconnection.
5. Restore power with the same disk. Require a different boot ID and
   zero running test containers. Re-establish the private network.
   Preview rejoin and explicitly authorize it. Check both nodes.
   Write `v3` to B and confirm the expected three values on both copies.

The fixture used a `ReplicatedMergeTree` table and synchronous
`INSERT` requests from a single client. We read the rows in ID order,
checked the `duet_role` macros and waited for the isolated replica to
become read-only in `system.replicas`. A Keeper log position alone
cannot establish that an inserted part survived. This case used the
normal rejoin path and did not wipe the former leader's storage.

Rejoin timing starts after boot and private networking. It ends before
the final two-sided health and data checks. The first trial required a
second guest start to restore bridge connectivity. These are two samples
with one already replicated write before failure and no in-flight
client traffic. They establish neither zero loss nor a recovery objective.

## 한국어

두 번 모두 기존 주 노드를 정지하고 독립적으로 격리를 확인했습니다.
남은 노드는 자동 승격하지 않았고 첫 값을 읽을 수 있었습니다. 운영자가
복구를 승인한 뒤 두 번째 값을 기록했습니다. 원래 디스크로 돌아온 노드를
수동으로 다시 붙인 뒤 세 번째 값을 썼고 양쪽에서 세 값을 확인했습니다.

표의 승인 소요 시간은 승인 명령부터 두 번째 값의 읽기 확인까지입니다.
장애 감지, 격리, 운영자 판단과 클라이언트 전환 시간은 제외했습니다.
장애 전에 이미 복제된 값 한 건으로 실행한 시험입니다. 부하 중의 무손실이나
복구 시간을 보장하지 않습니다.
