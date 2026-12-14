# clickduet 운영 가이드

[두 VM 순차 재부팅 결과](../test/results/operations.md#rolling-reboot) · [관찰 기록](../test/results/rolling-reboot.json)

[English](operations.md) · [빠른 시작](../README.ko.md#빠른-시작) · [보안](../SECURITY.md)

## 복제가 정상인지 확인하기

노드를 시작한 계정으로 실행합니다. 예시는 기본 컨테이너와 설정을 사용합니다. 설치할 때 변경했다면 `--name`과 `--conf` 옵션을 동일하게 지정합니다.

```sh
bin/clickduet check --json --timeout 5
bin/clickduet check --prometheus --max-lag-seconds 59
```

`check`는 기존 상태만 읽습니다. 실제 테스트 쓰기가 허용될 때 `status`를 사용합니다. 데이터 자체는 `verify`로 별도 비교합니다. 부하가 클 수 있으므로 쓰기가 적은 시간에 실행합니다.

| 신호 | 해석 |
| --- | --- |
| 종료 코드 0 | 지정한 기준을 통과했습니다. |
| 종료 코드 1 | 오류 원인을 확인합니다. 형식이 유효한 장애 보고서도 수집해야 합니다. |
| 그 외 코드 또는 보고서 누락·형식 오류 | 수집 실패로 처리하고 설정, 권한, 런타임을 확인합니다. |
| JSON 스키마 1 | `tool`, `healthy`, `nodes`(`local`, `peer`), `reasons`, 숫자형 `metrics`가 있습니다. 빠진 측정값은 알 수 없는 상태입니다. |
| Prometheus | `duet_healthy{tool="clickduet"}`은 1 또는 0입니다. `duet_node_up`은 응답 여부를, `duet_fault`는 현재 발생한 오류만 표시합니다. 도구별 측정값은 `duet_clickduet_`로 시작합니다. |

위 임계치는 예시입니다. `--timeout`은 개별 조회마다 1~999초로 지정하며 기본은 5초입니다. 전체 명령에는 별도 시간 제한을 둡니다. 조회 권한이 부족해도 응답 실패로 표시될 수 있습니다.

저장된 로컬 설정과 실제 서버 매크로를 대조합니다. 두 서버의 ID와 역할, epoch 일치 여부, Keeper 구성, 학습자 연결과 양쪽 복제 상태를 확인합니다.

- `local_lead`는 투표권을 가진 Keeper가 있는 호스트에서 1입니다. `queue_size`는 두 노드의 복제 큐 항목 수를 더한 값입니다.
- `lag_seconds`는 복제 테이블의 최대 절대 지연입니다. 기본 상한은 59초입니다. 큐에 항목이 남아 있어도 임계치 이내일 수 있습니다.
- 시작할 때 지정한 `--name`과 `--conf`를 그대로 사용합니다. 로컬 서버가 응답하지 않으면 이 서버를 통해 상대를 조회할 수도 없습니다.

## 주기적으로 수집하기

이 저장소 옆에 [Duet Lab](https://github.com/fjvbn2003/duet-lab/blob/main/README.ko.md)을 받아 두고 같은 운영 계정에서 매분 아래 명령을 실행합니다. node_exporter에 미리 설정한 전용 디렉터리에 수집 계정의 쓰기 권한과 내보내기 프로세스의 읽기 권한이 필요합니다.

```sh
../duet-lab/duet-lab collect --pair west --directory /var/lib/node_exporter/textfile_collector \
  bin/clickduet --max-lag-seconds 59
```

[수집기 설정과 경보 규칙](https://github.com/fjvbn2003/duet-lab/tree/main/monitoring)은 점검 실패와 파일 누락, 갱신 지연을 다룹니다. 경보를 받으면 원인을 조사합니다. 이 신호만으로 역할 변경이나 복구를 자동 실행하지 마세요.

## 복구 순서

컨테이너를 시작·중지하는 작업은 같은 OS 계정과 컨테이너 이름에 한해 로컬 잠금으로 보호합니다. 다른 장비나 계정에서는 동시에 작업할 수 있습니다. 작업 전 양쪽 담당자와 일정을 조율하고, 별도 백업과 두 노드의 역할, 마지막으로 확인한 애플리케이션 쓰기를 기록합니다.

1. 어느 서버가 쓰기를 받는지 확인하고 양쪽 epoch와 Keeper 구성을 비교합니다. 쓰기를 중지하고 이전 투표 노드를 격리한 다음 재합류를 검토합니다. 서버와 Keeper의 볼륨, 설정, 분리된 파트를 보존합니다.
2. 리드 서버에 접속할 수 없으면 별도 관리 경로로 두 서버를 확인합니다. 팔로 서버에서 동의 옵션 없이 실행한 `promote`는 위험을 설명합니다. 이전 서버가 응답한 쓰기의 양은 알 수 없습니다. 유실 가능성을 감수하기 전에 이전 서버를 격리합니다.
3. 복귀한 서버의 `rejoin`을 검토하고 실행한 후 `salvage`로 확인합니다. 조회 시 임시 테이블을 사용합니다. `--apply`는 삽입만 있고 중복 행을 합쳐도 되는 경우에 한해 검토합니다. 변경과 삭제, 의도한 중복, 스키마 차이는 직접 검토합니다.
4. 두 노드의 epoch가 같은지, 큐가 비었는지, 복제 테이블이 같은지 양쪽에서 확인합니다.

```sh
bin/clickduet keeper mntr
bin/clickduet check --json
bin/clickduet verify --wait 60
```

### 호스트 포트와 재시작

각 서버가 자신의 [분산 DDL 작업](https://github.com/ClickHouse/ClickHouse/blob/26.8/src/Interpreters/DDLTask.cpp#L357-L390)을 인식해야 합니다. IPv4 주소로 설정하면 노드별 고정 별칭이 생성됩니다. 컨테이너 안에서 자신의 별칭은 루프백을, 상대 노드의 별칭은 해당 호스트 IP를 가리킵니다. 서버 간 데이터 전송에는 기존 주소를 사용합니다.

기존 구성의 업그레이드 전에는 쓰기와 DDL을 중지하고 `system.distributed_ddl_queue`에서 미완료 작업을 확인해 정리합니다. 양쪽 볼륨과 설정 디렉터리를 백업합니다. 기존 설정과 볼륨으로 컨테이너를 다시 만듭니다. 직접 관리 중이면 `down` 후 `up`을 사용합니다. 한 대씩 재시작하며 매번 상태를 확인하고 두 대가 모두 끝나면 테스트용 데이터베이스에서 DDL을 확인합니다. 시간이 초과된 DDL을 재시도하기 전에는 실제 스키마를 먼저 봅니다.

Podman에서 `up`으로 설치한 노드에 `quadlet --strict-boot`로 유닛을 쓰면 상대를 확인할 수 없을 때 투표 노드의 시작을 막습니다. systemd에 넘기기 전에 직접 관리하던 컨테이너를 중지합니다. 관리 주체는 노드마다 하나로 정하고 역할이나 epoch가 바뀌면 두 유닛을 다시 생성해 systemd에 반영합니다. 런타임 자체의 재시작은 이 검사를 건너뛸 수 있습니다.

## 먼저 연습하기

[Duet Lab](https://github.com/fjvbn2003/duet-lab/blob/main/README.ko.md)에서 `./duet-lab run clickhouse --report report.html`로 통신 단절, 데이터 차이와 복구를 재현합니다. 임시 Docker 컨테이너를 직접 생성하므로 운영 서버 주소가 필요 없습니다.

## 서비스 종료와 재시작

`down`은 컨테이너 이름과 구성 정보를 확인하고, 중지된 컨테이너만 ID로
제거합니다. 이미 없는 컨테이너는 정상으로 처리합니다. 런타임에 연결할 수 없거나
중지를 확인하지 못하면 실패합니다. 이때 상대 노드를 승격하지 마십시오.
기존 쓰기 경로를 차단하고 실제 프로세스와 서비스 관리자 상태를 확인하십시오.

systemd로 관리하는 서비스는 `systemctl --user`로 제어합니다.
직접 실행하는 CLI와 자동 재시작 정책이 동시에 컨테이너를 관리하지 않도록 하십시오.
유닛 파일을 갱신한 뒤에는 `systemctl --user daemon-reload`를 실행합니다.
