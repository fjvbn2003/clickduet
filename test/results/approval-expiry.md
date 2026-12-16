# What happens to an expired ClickHouse recovery plan?

[한국어](#한국어) · [Recorded events and SHA-256 digests](approval-expiry.json) · [Recovery procedure](../../docs/recovery.md)

**Stop if you cannot keep A isolated.** A connection timeout only tells you
what B can reach. Supplying an incident ID records your decision. It cannot
turn off A or prevent a restart.

B rejected an expired plan and kept its original role. We tested ClickHouse
26.8.61.11 once on 2026-12-15 UTC. Three service pairs shared two KubeVirt
VMs on different workers. Both VMs ran Rocky Linux 9.8 x86_64 with
Python 3.9.25, SELinux enforcing and rootless Podman 5.8.2.
They communicated over WireGuard. Automatic restart was off.

| Question | What we checked |
| --- | --- |
| Could B prepare a promotion plan while A responded? | B refused. We had written `v1` on A and read it on both guests. |
| What if A stopped? | B reported `peer_unavailable` and exited with code 1. We could still read `v1`. Acknowledging possible data loss alone did not promote B. |
| What if we waited longer than 300 s? | The first plan was 515 s old by wall time and 514 s by the monotonic clock before use. Confirmation exited 1. B still had `v1` and kept its role. |
| What allowed recovery? | With A still off, we reviewed another plan, compared the value, confirmed isolation and explicitly accepted possible loss. B retained `v1` and accepted `v2`. |
| What happened when A returned? | No old container started. We rejoined A by hand, checked both values, wrote `v3` to B and read all three values on each guest. |

We sent `SIGKILL` to the test services on A, set its VM to `Halted` and
checked that its instance and launcher pod were gone. We checked again
before confirming the new plan. The role change was an operator decision.
Only one value was acknowledged before the interruption. Loss under
load remains unmeasured here. The operator isolated A outside the CLI.

The interval from confirmation to the test write and readback was 23.10 s.
The rejoin step took 49.25 s. These intervals exclude detection,
operator review, client reconnection and final verification. Set recovery
objectives with a timed drill on your own application. We also repeated
the final checks with the CLI pinned in the Duet Lab release candidate.
The promotion used the CLI identified below.

### Compare your CLI with the one tested

From the repository root, run `sha256sum bin/clickduet` on Linux or
`shasum -a 256 bin/clickduet` on macOS. Compare the first field with
`cli_sha256` in the recorded events. The value for this trial was

```text
988a250f2c3ee6fe7865593a8521fecba08b6b50bd9c9fb7a46be74277fc9ef0  bin/clickduet
```

A match identifies the CLI bytes. Check the server version and configuration
separately. If the hash differs, repeat the drill with your build.

## 한국어

[측정 기록과 SHA-256](approval-expiry.json) · [수동 복구 절차](../../docs/recovery.ko.md)

**A를 계속 격리할 수 없으면 중단하세요.** B에서 연결에 실패해도 A가
다른 클라이언트의 쓰기를 받을 수 있습니다. 작업 번호는 운영자의 결정을
기록할 뿐 A를 끄거나 재시작을 막지 않습니다.

B는 유효 시간이 지난 계획을 거부하고 기존 역할을 유지했습니다.
2026년 12월 15일(UTC)에 한 번 시험한 환경은 ClickHouse 26.8.61.11입니다.
서로 다른 워커에 있는 KubeVirt VM 두 대에 서비스 세 쌍을 함께 배치했습니다.
두 VM 모두 Rocky Linux 9.8 x86_64, Python 3.9.25, SELinux 강제 모드와
루트 권한 없는 Podman 5.8.2를 사용했습니다. 노드 간에는 WireGuard를
사용했고 자동 재시작은 설정하지 않았습니다.

| 확인한 상황 | 관찰 결과 |
| --- | --- |
| A가 응답하는 중에 계획 요청 | B가 거부했습니다. 두 노드에서 `v1`을 읽었습니다. |
| A를 멈춘 뒤 손실 수용 옵션만 지정 | B는 `peer_unavailable`로 종료 코드 1을 반환했습니다. `v1`을 읽을 수 있었고 승인 없는 승격을 거부했습니다. |
| 승인 유효 시간 300초 경과 | 시스템 시계로 515초, 단조 시계로 514초가 지난 첫 계획의 승인을 거부했습니다. 종료 코드는 1이고 B의 역할과 `v1`은 그대로였습니다. |
| 새 계획을 검토한 뒤 승인 | A의 격리와 기존 값을 재확인하고 손실 가능성을 수용했습니다. B는 `v1`을 유지하고 `v2`를 기록했습니다. |
| A를 다시 켠 뒤 수동 재합류 | 이전 컨테이너는 실행되지 않았습니다. 재합류 후 두 값을 양쪽에서 확인하고 B에 `v3`을 썼습니다. 양쪽에서 세 값을 모두 읽었습니다. |

A의 시험 프로세스에 `SIGKILL`을 보낸 뒤 VM을 `Halted`로 설정했습니다.
가상 머신 인스턴스와 실행 파드가 사라진 것을 확인하고 새 승인 직전에
한 번 더 확인했습니다. 운영자가 직접 역할 전환을 결정했습니다. 장애 전에
성공한 쓰기는 한 건입니다. 이 실험에서 부하가 걸린 상태의 유실량은
측정하지 않았습니다. A의 격리는 운영자가 CLI 외부에서 수행했습니다.

승인 후 시험용 쓰기와 재조회까지 23.10초, 재합류 단계에는 49.25초가
걸렸습니다. 장애 탐지, 운영자 판단, 클라이언트 재연결, 최종 검증 시간은
빠져 있습니다. 실제 서비스의 복구 목표는 애플리케이션으로 직접 측정하세요.
최종 검사는 Duet Lab 사전 릴리스의 CLI로도 반복했습니다.

### 승격 때 사용한 CLI와 내 파일 대조하기

저장소 최상위에서 Linux는 `sha256sum bin/clickduet`, macOS는
`shasum -a 256 bin/clickduet`을 실행합니다. 첫 번째 값을 측정 기록의
`cli_sha256`과 대조하세요. 이번 승격에 사용한 파일의 출력은 다음과 같습니다.

```text
988a250f2c3ee6fe7865593a8521fecba08b6b50bd9c9fb7a46be74277fc9ef0  bin/clickduet
```

해시가 같으면 CLI 파일의 내용이 같습니다. 서버 버전과 설정은 별도로 확인하세요.
해시가 다르다면 도입할 버전으로 다시 훈련하세요.
