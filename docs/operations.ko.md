# clickduet 운영 가이드

[운영자 승인 및 복구 절차](recovery.ko.md)

[두 VM 순차 재부팅 결과](../test/results/operations.md#rolling-reboot) · [관찰 기록](../test/results/rolling-reboot.json)

[English](operations.md) · [빠른 시작](../README.ko.md#빠른-시작) · [라우팅](routing.ko.md) · [보안](../SECURITY.md)

## Podman 네트워크 점검

**두 호스트에서 각각** 컨테이너를 구동할 계정으로 실행하세요. 기본 이름으로
새 시험 환경을 만든다면 먼저 `podman --remote=false network create clickduet-net`으로
전용 네트워크를 한 번 만듭니다. 이미 있다면 소유 관계를 먼저 확인하세요.
문제 해결을 위해 사용 중인 네트워크를 삭제하지 마세요. `--name NAME`에 대한
기본값은 `NAME-net`입니다. `--network`를 지정했다면 로컬 서버와 Keeper가
함께 쓰는 네트워크 이름으로 바꾸세요.

```sh
podman --remote=false info --format '{{.Host.NetworkBackend}}'
podman --remote=false network inspect --format '{{.DNSEnabled}}' clickduet-net
```

첫 줄은 백엔드 이름입니다. 두 번째 [조회](https://docs.podman.io/en/v4.9.3/markdown/podman-network-inspect.1.html)가
`true`인지 확인하세요. `false`나 오류가 나오면 시작을 보류합니다. Ubuntu 24.04
최소 설치에서 Podman 4.9와 CNI를 쓸 때 `golang-github-containernetworking-plugin-dnsname`을
설치하고 새 네트워크에서 시험했습니다. Netavark는 `aardvark-dns`를 확인하세요.
플러그인을 설치해도 기존 네트워크의 설정은 그대로일 수 있습니다.

Podman에서 새 노드를 만들 때 `clickduet up`이 서버와 Keeper가 함께 쓰는
네트워크를 검사합니다. 기본 네트워크나 `--network`로 지정한 네트워크 중 적어도
하나는 `DNSEnabled=true`여야 합니다. 확인하지 못하면 비밀값을 저장하거나
컨테이너를 시작하기 전에 멈춥니다. 이때 새로 만든 네트워크는 남을 수 있습니다.
백엔드를 고친 다음에는 새 전용 네트워크를 준비하고 처음 실행한 명령에
`--network NAME`을 붙여 다시 시도하세요.

기존 노드는 저장해 둔 설정을 씁니다. 시작하기 전에 양쪽에서 DNS를 확인하세요.
`true`가 나와도 두 호스트 사이의 통신이 끊겼을 때 서버가 자기 호스트의
`NAME-keeper`를 찾는지는 따로 봐야 합니다.
`Cannot use any of provided ZooKeeper nodes`가 나오면 서버 컨테이너 안에서
이름이 풀리는지, 로컬 네트워크와 Keeper가 정상인지 확인하세요. 기존 데이터와
설정은 그대로 두세요. DNS 오류만 보고 상대 노드를 승격하면 안 됩니다.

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

## 필수 테이블 검증

두 노드의 애플리케이션 쓰기와 DDL을 멈춥니다. 필수 이름은 신뢰할 수 있는 배포 명세에서
가져옵니다. 다음 예에서는 주문 테이블과 감사 이력이 모두 있어야 합니다.

```sh
bin/clickduet check --json
bin/clickduet verify --database shop --require-table shop.orders \
  --require-table shop.audit --wait 60 --json
```

`--database`로 비교할 DB를 고르고 필수 이름마다 `--require-table`을 반복합니다.
정확한 이름을 사용하고 DB와 테이블 사이에 점 하나를 넣습니다. 선택한 DB의 나머지
검사 대상도 모두 비교합니다. `--database`를 생략하면 모든 대상 DB를 확인합니다.

| 종료 코드 | 의미 |
| --- | --- |
| 0 | 필수 테이블을 포함한 검사 결과가 같습니다. 실제 테이블의 행 수는 0일 수 있습니다. |
| 1 | 한쪽에만 있는 테이블 등 차이가 있을 수 있습니다. 진단 메시지와 상태를 확인하세요. |
| 2 | 비교할 수 없습니다. 지정 DB에 user `Replicated*MergeTree` table이 있는지, 비교 목록이 비었는지, 양쪽 모두에서 빠진 필수 테이블이나 조회 오류가 있는지 확인하세요. |

`structure`에는 호환되지 않는 테이블과 이유가 표시됩니다.
`table_definition`은 엔진과 키, `columns`는 열 순서·이름·타입·기본값 차이입니다.
`keeper_path`는 Keeper 경로가 다를 때, `replica_name`은 복제본 이름이 같을 때,
`replica_count`는 등록된 복제본이 두 개가 아닐 때 표시됩니다.
등록돼 있어도 오프라인일 수 있습니다. 실제 Keeper 접속 대상과 복제 대기열,
TTL, 프로젝션, 전체 DDL을 별도로 확인하세요.

### 뷰와 다른 테이블, 사용자

새 follow의 `up`과 `rejoin --wipe`는 lead의 복제 테이블만 만듭니다. 구체화된 뷰와 일반
뷰, 딕셔너리, 다른 엔진의 테이블, SQL 사용자와 역할은 복사하지 않습니다. 명령은 마지막
줄에 빠진 항목을 알려 줍니다. `verify`는 한쪽에만 있는 항목을 모두 보여 주며, JSON
출력에서는 `not_replicated`에 들어갑니다. 권한(GRANT), 쿼터, 행 정책, 설정 프로필, SQL
함수, named collection은 복사하지도 않고 알려 주지도 않습니다.

구체화된 뷰(materialized view)가 한쪽에만 있고 그 뷰가 읽는 테이블은 양쪽에 있으면
`verify`가 1로 끝납니다. 뷰가 없는 노드에 넣은 행은 뷰의 대상 테이블에 반영되지 않고, 그
상태가 복제돼 양쪽 테이블에 똑같이 빠집니다. 뷰의 정의는 비교하지 않습니다. 다음 항목은
실패로 처리하지 않고 목록에만 보여 줍니다.

- `refreshable MaterializedView`: 주기적으로 갱신되는 뷰입니다. 한 노드에서만 돌리려는
  의도일 수 있습니다.
- `local-source MaterializedView`로 표시되는 뷰는 읽는 테이블이 모두 시스템 테이블이거나
  상대 노드에 없는 테이블입니다. 한 노드에만 있는 Kafka 테이블이 그 예입니다.
- 그 밖의 객체와 사용자

예를 들어 한쪽에만 있는 큐와 양쪽에 있는 `shop.orders`가 입력 목록에 함께 나온다면
증분 뷰가 한쪽에만 있을 때 `verify`는 1로 끝납니다. 입력 목록의 행에서 테이블 이름이
빠졌다면 `CANNOT COMPARE`와 종료 코드 2가 나옵니다. 양쪽 `system.tables`를 확인하고
다시 비교한 뒤 어느 쪽에 쓸지 결정하세요.

시나리오 `s12`에서 B의 디스크를 비우고 200만 행을 복구했습니다. 그런데
`rejoin --wipe` 출력 끝에 두 줄이 남았습니다.

```text
app.n_mv     MaterializedView exists only on the peer
app_reader                       user exists only on the peer
```

B에 뷰를 다시 만들자 `verify`가 `IDENTICAL`로 바뀌었습니다. `app_reader`는
여전히 목록에 있었습니다. 행 수가 맞아도 앱에서 접속할 수 있는지, 새 INSERT가
뷰의 대상 테이블에 반영되는지 따로 확인하세요. 이 시험에서는 `app.w`에 21행이
있을 때 대상 테이블의 합계도 양쪽에서 21이었습니다.

클라이언트가 follow를 쓰기 전에 빠진 항목을 만드세요. 뷰가 `DEFINER`로 사용자를 지정할 수
있으므로 사용자부터 만듭니다. 두 노드가 켜져 있을 때 `CREATE USER IF NOT EXISTS ...
ON CLUSTER duet`을 실행하면 사용자가 없는 노드에만 추가됩니다. 비밀번호는 똑같이 지정하고,
권한도 `ON CLUSTER duet`으로 다시 주세요.

lead에서 아래 문장으로 뷰의 생성 문장을 출력해 follow에서 실행합니다.

```sql
SHOW CREATE TABLE app.daily_mv FORMAT TSVRaw;
```

`POPULATE`가 없으면 이전 행을 다시 넣지 않습니다. 대상이 복제 테이블이면 기존 행은 이미
들어와 있습니다. 뷰가 없어서 빠진 행은 원본 테이블에서 대상 테이블을 다시 계산해야 합니다.

`TO`가 없는 뷰는 `.inner_id.UUID`라는 테이블에 행을 저장합니다. 이 테이블이 복제 테이블이
아니면 follow의 뷰는 빈 상태로 시작합니다. 복제 테이블이면 follow에 이미 만들어져 있어 위
문장이 실패합니다. 이때는 lead에 모든 행이 있는 상태에서, follow에서만
``DROP TABLE app.`.inner_id.UUID` SYNC``로 follow의 사본을 지웁니다. 그다음 lead에서 UUID가
포함된 생성 문장을 출력해 follow에서 실행하면 행을 다시 받아 옵니다.

```sql
SELECT create_table_query FROM system.tables
WHERE database = 'app' AND name = 'daily_mv'
SETTINGS show_table_uuid_in_table_create_query_if_not_nil = 1 FORMAT TSVRaw;
```

두 서버는 따로 읽습니다. 중간에 변경한 후 되돌린 내용은 놓칠 수 있고 집계 해시가
충돌할 수도 있습니다. 트래픽을 다시 열기 전에 승인한 쓰기 내역과 업무 규칙을
별도로 대조하세요. 비교 결과로 쓰기 서버를 자동 전환하지 않습니다.
[재현 시험](../test/results/verify-scope.md#한국어)

## 결과가 확정되지 않은 삽입 처리

`insert_quorum = 2`에서 시간 초과가 나도 한쪽에 행이 남을 수 있습니다.
[s17 시험](scenarios.md#s17-insert_quorum--2)에서는 클라이언트가 오류 319를
받았을 때 A에 이미 행이 있었습니다. 아무 행도 남지 않을 수도 있습니다.

1. 요청마다 고유한 업무 ID를 정합니다. 전송 전에 ID와 보낼 내용을 두 노드
   밖에 기록합니다. 시간 초과가 나면 미확정 상태로 남깁니다.
2. 해당 ID의 재시도를 멈춥니다. 안전하게 확인할 수 있을 때 두 로컬 테이블의
   ID와 본문을 대조하고 복제 완료 후 다시 확인합니다. 지연되거나 끊긴 B에서
   보이지 않아도 누락으로 단정하지 마세요. 중복이나 본문 차이가 있으면 조사를
   마칠 때까지 중단합니다.
3. 애플리케이션에서 중복 처리를 차단합니다. ClickHouse의
   [삽입 중복 제거](https://clickhouse.com/docs/guides/developer/deduplicating-inserts-on-retries)에
   의존한다면 설정과 유효 범위를 확인하고 같은 요청만 동일한 블록과 토큰으로
   재시도합니다. 연결된 뷰도 별도로 확인합니다. 결과를 알 수 없으면 대조 대기
   목록에 남겨 두세요.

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
2. 리드 서버에 접속할 수 없으면 별도 관리 경로로 두 서버를 확인합니다. 팔로 서버에서 `promote --plan`과 [승인 절차](recovery.ko.md)를 검토합니다. 이전 서버가 응답한 쓰기의 양은 알 수 없습니다. 유실 가능성을 감수하기 전에 이전 서버를 격리합니다.
3. 복귀한 서버에서 `rejoin`을 검토하고 `rejoin --yes`를 실행한 후 `salvage`로 확인합니다. 조회 시 임시 테이블을 사용하고 `rejoin`이 빼 둔 파트만 읽습니다. 직접 분리한 파티션은 건너뛴다고 표시합니다. `--apply`는 삽입만 있고 중복 행을 합쳐도 되는 경우에 한해 검토합니다. 변경과 삭제, 의도한 중복, 스키마 차이는 직접 검토합니다.
4. 두 노드의 epoch가 같은지, 큐가 비었는지, 복제 테이블이 같은지 양쪽에서 확인합니다.

```sh
bin/clickduet keeper mntr
bin/clickduet check --json
bin/clickduet verify --wait 60
```

### 호스트 포트와 재시작

각 서버가 자신의 [분산 DDL 작업](https://github.com/ClickHouse/ClickHouse/blob/26.8/src/Interpreters/DDLTask.cpp#L357-L390)을 인식해야 합니다. IPv4 주소로 설정하면 노드별 고정 별칭이 생성됩니다. 컨테이너 안에서 자신의 별칭은 루프백을, 상대 노드의 별칭은 해당 호스트 IP를 가리킵니다. 서버 간 데이터 전송에는 기존 주소를 사용합니다.

기존 구성의 업그레이드 전에는 쓰기와 DDL을 중지하고 `system.distributed_ddl_queue`에서 미완료 작업을 확인해 정리합니다. 양쪽 볼륨과 설정 디렉터리를 백업합니다. 기존 설정과 볼륨으로 컨테이너를 다시 만듭니다. 직접 관리 중이면 `down` 후 `up`을 사용합니다. 한 대씩 재시작하며 매번 상태를 확인하고 두 대가 모두 끝나면 테스트용 데이터베이스에서 DDL을 확인합니다. 시간이 초과된 DDL을 재시도하기 전에는 실제 스키마를 먼저 봅니다.

Podman에서 `up`으로 설치한 노드에 `quadlet`으로 유닛을 쓰면 상대를 확인할 수 없을 때 투표 노드의 시작을 막습니다. systemd에 넘기기 전에 직접 관리하던 컨테이너를 중지합니다. 관리 주체는 노드마다 하나로 정하고 역할이나 epoch가 바뀌면 두 유닛을 다시 생성해 systemd에 반영합니다. 런타임 명령으로 컨테이너를 직접 기동하지 마세요.

## 정지한 투표 노드 보호

독립 컨테이너는 `up`으로 기동합니다. 투표용 Keeper는 `--conf` 밑에
`.keeper-start`, 복구 시에는 `.keeper-recovery`라는 빈 디렉터리를 잠시
만들어 `/run/clickduet-start`에 읽기 전용으로 연결합니다. 런타임 호출이
끝나면 원본 경로가 사라집니다. 서버와 학습 노드는 이 보호 대상에서 제외됩니다.
관리자 권한, 이전 컨테이너와 서비스, 복사한 볼륨이나 허위 격리 기록으로
검사를 우회할 수 있습니다. 별도로 네트워크와 전원 경로를 격리하세요.

1. 정상인 두 노드에서 점검 시간에 교체합니다. 애플리케이션 트래픽과 DDL을
   멈추고 양쪽의 에포크와 필요한 테이블을 확인합니다. 독립 백업과 복원을
   시험합니다. 설정, 볼륨, 이미지 ID, 로그를 보관하고 관리 주체를 하나로 제한합니다.
2. 독립 컨테이너를 학습 노드부터 한 대씩 교체합니다. `down`을 실행해 기존
   컨테이너 ID가 사라졌는지 확인한 뒤 원래 이름, 설정, 볼륨, 런타임을 유지해
   `up`을 실행하세요. `--wipe`나 단독 기동으로 검사를 통과하려 하지 마세요.
3. `status`와 `verify --require-table database.table --wait 60`으로 실제 테이블을
   확인한 뒤 투표 노드에서 반복합니다. 이때 중단 시간이 필요합니다. 정상 합류
   시에는 내부 확인 테이블과 로컬 복제 테이블이 쓰기 가능한 상태가 되기를
   기다립니다. 쓰기 가능 여부로 모든 행의 도착을 알 수는 없습니다. 트래픽을
   열기 전 클라이언트의 승인 기록과 대조하세요.
4. 사용자 서비스의 경우 [Quadlet 복구 절차](recovery.ko.md)를 따르세요.
   생성된 Keeper 유닛은 별도로 기동 전에 검사합니다. 동일한 저장소를 두고
   CLI와 서비스 관리자가 동시에 기동하면 안 됩니다.

로컬 런타임에서 보이는 경로를 사용하세요. 쉼표, 큰따옴표나 줄바꿈을 넣지 마세요.
강제 종료, 전원 장애나 런타임 시간 초과 시 다음 절차를 멈추고 트래픽을 차단합니다.
다른 기동 경로를 막고 진행 중인 작업이나 지연된 요청이 없는지 확인합니다.
양쪽의 실제 프로세스, ID, 에포크, 마운트와 로그를 조사하세요. 두 디렉터리를
수동으로 만들지 마세요. 소유자가 방치된 빈 디렉터리임을 확인한 경우에만
`rmdir`로 제거할 수 있습니다. 링크, 바뀐 경로나 내용물이 있으면 중단하세요.
디렉터리가 없거나 명령이 실패했다는 사실만으로 서버 격리를 판단할 수 없습니다.

## ClickHouse 이미지 바꾸기

`up`은 노드를 처음 구성할 때 정한 이미지를 계속 씁니다. 다른 `--image`를 주면
`--set-image`가 있고 두 컨테이너가 모두 제거된 상태일 때만 받아들입니다.
`CLICKDUET_IMAGE`는 첫 `up`의 기본값으로만 쓰입니다.

1. `status`와 `verify`로 두 노드를 확인하고 백업합니다.
2. follow에서 `down`을 실행한 뒤 `up --image NEW --set-image`를 실행합니다. `status`와
   `verify`가 통과할 때까지 기다립니다.
3. lead에서 반복합니다. 재시작하는 동안에는 쓰기를 받지 못합니다.

새 이미지를 받지 못하면 `up`이 실패하고 새 이름은 저장된 채로 남습니다. 다시 실행하거나
`up --image OLD --set-image`로 되돌리세요.

Quadlet에서는 먼저 두 유닛을 멈추고 `quadlet --image NEW --set-image`로 유닛을 새로
씁니다. 저장된 이미지와 다른 이미지로 만든 컨테이너가 있으면 `version`이 알려 줍니다.

시나리오 s24는 같은 이미지에 붙인 다른 태그를 씁니다. ClickHouse 버전을 바꾸는 시험은 하지
않았고, Quadlet 절차도 실행하지 않았습니다. 두 버전을 함께 돌릴 때의 주의 사항은 릴리스 노트에서
확인하세요.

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

### Quadlet 계획 정지

**서버를 먼저 멈추고 종료를 확인한 뒤 Keeper를 멈춥니다.** 기동 시에는
Keeper가 상대를 조회할 수 있도록 서버가 먼저 켜집니다. systemd에 두 유닛의
정지를 한 번에 요청하면 Keeper가 먼저 멈출 수 있습니다. [두 VM 시험](../test/results/operations.md#stopping-the-server-first)에서는
이후 서버의 종료 시간이 초과됐습니다. 한 명령에서 이름만 바꿔 적어도
필요한 순서를 보장할 수 없습니다.
[Ubuntu 24.04에서 함께 재시작한 시험](../test/results/operations.md#ubuntu-2404)에서는
두 서버가 각각 60초 뒤 상태 137로 종료된 뒤 다시 실행됐습니다. 두 VM에서
순서대로 정지했을 때는 모두 정상 종료됐습니다. 재부팅 후에는 SSH로 접속이
되더라도 노드 간 통신과 양쪽 데이터 검사를 통과하기 전까지 다음 작업을 보류하세요.

생성된 두 rootless 유닛이 모두 실행 중인 호스트 한 대에서 사용합니다.
작업자를 한 명으로 정하고 애플리케이션 접속과 외부 자동 재기동을 차단합니다.
복원 가능한 백업을 보존하세요. 정기 점검이라면 복제 완료를 기다리고 두
사본을 비교합니다. [수동 복구](recovery.ko.md#quadlet에서-수동-복구로-전환)
중이라면 이전 주 노드를 계속 격리하고 복구 점검표를 따르세요.

유닛 소유 계정으로 저장소 최상위에서 실행합니다. `NAME`을 원래의
`--name` 값으로 바꿉니다. 기본값은 `clickduet`입니다. 먼저 계획을 봅니다.

```sh
python3 -B examples/stop-quadlet.py --name NAME
```

노드 번호와 서버, Keeper 순서가 표시되고 `Preview only. No service was stopped.`가
나옵니다. 호스트와 두 유닛이 작업 기록과 일치할 때만 다음 명령을 실행합니다.

```sh
python3 -B examples/stop-quadlet.py --name NAME --apply
```

성공하면 종료 코드는 0이고 계획에 이어 다음 두 줄이 표시됩니다.

```text
Stopped and checked NAME.service
Stopped and checked NAME-keeper.service
```

[예제](../examples/stop-quadlet.py)는 로컬 유닛과 Podman 라벨, 컨테이너 ID를
확인합니다. 두 유닛이 비활성이고 `Result=success`와 `ExecMainStatus=0`이며
이름과 ID 양쪽으로 컨테이너가 사라져야 합니다. 호스트 격리와 동시 기동
차단은 운영자가 담당합니다. 원래 볼륨이 남아 있는지 확인하고 로그를 봅니다.

```sh
journalctl --user -b -u NAME.service -u NAME-keeper.service --no-pager
```

**시간 초과, 유닛 실패, 상태 125·137, 서비스 누락 등 하나라도 예상과 다르면
중단하세요.** 한 유닛만 정지했을 수 있습니다. 확인 없이 재시도하거나, 정지를
위해 서비스를 다시 켜거나, 상대를 승격하지 마세요. 트래픽 차단을 유지하고
Podman과 두 유닛의 로그를 조사합니다. 정지한 유닛에 대한 재실행은 거부됩니다.

정기 점검일 때만 한 대씩 재부팅합니다. `-b -1`로 이전 부팅의 로그를 보고
상대의 부팅 ID가 그대로인지 확인합니다. 터널과 아래 SQL 경로, `check`,
`verify`, 양쪽의 애플리케이션 기준값을 확인한 뒤 다음 장비로 넘어갑니다.
시험에서는 B 재부팅 직후 첫 터널 확인이 실패해 멈춘 뒤 조회만 다시 했습니다.
수동 복구 중이면 재부팅 없이 [복구 절차](recovery.ko.md#quadlet에서-수동-복구로-전환)로
돌아갑니다.

## 연결 복구 직후의 점검

B의 로컬 `SELECT 1`이 성공해도 A에서 B에 접속할 수 있는지는 알 수 없습니다.
관리형 서비스를 다시 시작할 때 A의 인증된 SQL 세션에서 아래 쿼리로
기동 전 검사와 같은 경로를 확인하세요.

```sql
SELECT macro, substitution
FROM clusterAllReplicas('duet_peer', system.macros)
WHERE macro IN ('duet_node', 'duet_role', 'duet_epoch')
ORDER BY macro
SETTINGS connect_timeout_with_failover_ms = 1500,
         connections_with_failover_max_tries = 1
```

저장된 설정과 노드 번호, 역할, 세대를 대조합니다. 읽기가 실패하거나
예상과 다르면 Keeper를 정지한 채 원인을 조사하세요. 이 쿼리만으로
시작을 승인할 수 없습니다. [기동 전 검사](recovery.ko.md)를 유지하세요.
[Quadlet 시험](../test/quadlet.sh)은 읽기 경로가 복구된 뒤에 기동 전 검사를
실행합니다. 거부된 유닛이 스스로 재시도하지 않았는지도 확인합니다.

`status`는 연결 오류가 나면 상대 노드 정보를 최대 세 번까지 조회합니다.
실제 역할과 epoch가 로컬 상태 파일과 일치하는지 검사하고, Keeper 구성이
지정된 투표 노드 하나와 학습 노드 하나인지 확인합니다. 읽기 검사에서
이상을 발견하면 쿼럼 쓰기를 건너뜁니다. 응답을 받지 못한 시험 쓰기를
반복하지 않습니다. 상시 점검은 두 노드에서 읽기 전용 `check`로 수행하세요.

양쪽이 모두 리더라면 두 노드에서 클라이언트 쓰기를 즉시 막습니다.
분리된 파트와 데이터, 메타데이터 사본을 보관한 뒤 실제 노드 ID와 epoch,
애플리케이션 기록을 대조합니다. 두 사본의 차이와 백업을 확인한 뒤 복구 기준을
정하세요. epoch가 커도 이미 응답한 쓰기가 모두 남아 있다는 보장은 없습니다.
시간 초과만으로 복구 기준을 정하거나 승격하지 마세요.

## 포트 설정

새 설치 시 기본 호스트 주소는 `127.0.0.1`입니다. 해당 포트는 9000, 8123, 9009, 9181, 9234/9235입니다.
원격 복제에는 [빠른 시작](../README.ko.md#빠른-시작)처럼 각 서버의 실제 사설망
주소를 지정하세요. `--publish`를 하나 이상 주면 기본 매핑 전체를 대체합니다.
호스트 주소 없이 포트만 넘기면 모든 인터페이스에 열릴 수 있습니다.

서버의 `--publish`와 별도로 Keeper의 `--raft-bind`에 링크 주소를 지정합니다.
예제는 9000과 9009를 연결하고 8123은 게시하지 않습니다. 9181은 호스트의
로컬 전용입니다. 역할 전환에 따라 바뀌는 9234와 9235는 상대 서버에서만
접근하도록 제한합니다. 두 노드 간 평문 통신을 암호화된 전용망으로 보호합니다.

`--run-arg`, `--server-run-arg`, `--keeper-run-arg`는 네트워크와 자원 등
허용된 옵션만 받습니다. `--add-host`, `--network`, `--user`, `--memory`, `--cpus`,
`--ulimit` 등을 값과 함께 사용합니다. 전체 목록은 실행 파일의 `EXTRA_OPTIONS`에
있습니다. 컨테이너 교체, 이름, 기동 정책, 진입점이나 게시 포트는 이 옵션들로
덮어쓸 수 없습니다. 저장된 추가 인수도 점검합니다. 호스트 네트워크는 사용할 수 없습니다.

기존 설정은 그대로 유지됩니다. `up`으로 저장된 매핑과 다른 값을 지정하면
중단합니다. 점검 시간에 트래픽을 멈추고 두 노드의 상태와 백업을 확인한 뒤
비공개 설정 파일인 `state.json`을 따로 보관하세요. 한 번에 한 노드씩, 학습
노드부터 관리 서비스를 중지하거나 독립 컨테이너를 `down`으로 제거합니다.
`publish` 및 `raft_bind`만 검토하여 수정하고 소유자와 접근 권한을 유지하세요. `up --dry-run`
또는 `quadlet --dry-run`으로 확인하고 해당 관리 방식으로 다시 만드세요.
새 유닛은 재생성 후 사용자 서비스 관리자를 다시 로드해야 합니다. 통신과 데이터
검증을 마쳐야 다음 노드를 변경할 수 있습니다.

런타임의 `port` 출력과 방화벽, 다른 컨테이너에서 가능한 경로도 점검하세요.
로컬 사용자나 같은 브리지에 연결된 컨테이너에는 이 제한이 충분하지 않습니다.
[Docker의 포트 게시 설명](https://docs.docker.com/engine/network/port-publishing/)에
따르면 28.0.0 미만에서는 같은 L2 네트워크에서도 로컬 포트에 접근할 수 있습니다.
[Podman 포트 설정](https://docs.podman.io/en/latest/markdown/podman-run.1.html)도
확인하고 필요한 상대와 클라이언트만 허용하세요.
