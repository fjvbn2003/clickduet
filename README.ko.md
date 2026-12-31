# clickduet

[English](README.md) · [그림으로 보기](#오류-319-뒤에-찾은-2번-행) · [빠른 시작](#빠른-시작) · [모니터링과 복구](docs/operations.ko.md) · [Wiki](https://github.com/fjvbn2003/clickduet/wiki) · [기여 안내](CONTRIBUTING.ko.md) · [보안 제보](SECURITY.md) · [![CI](https://github.com/fjvbn2003/clickduet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/fjvbn2003/clickduet/actions/workflows/ci.yml)

**다른 서버에 ClickHouse 테이블 복제본을 유지합니다.** 각 서버에
ClickHouse와 Keeper를 Podman 또는 Docker로 띄웁니다. Keeper 하나가 투표하고
나머지 하나는 변경을 따라갑니다. 복제 파티션을 비교하고, 승격 시 유실 위험을
점검하며, 복귀한 서버에만 남은 삽입 데이터를 따로 살펴볼 수 있습니다.

[오류 319 직후 A에서 ID 두 개, B에서 한 개를 읽은 기록](https://fjvbn2003.github.io/duet-lab/cases/ko/clickduet.html). 재시도 없이도 빠졌던 행이 B에 도착했습니다. 다시 보내기 전에 원래 요청 ID로 양쪽의 행과 내용을 대조하세요. [설치 없이 재생](https://fjvbn2003.github.io/duet-lab/?engine=clickhouse&lang=ko).

## 복제본 두 곳에서 같은 ID 조회하기

`main`에서 **Code → Download ZIP**을 선택하고 압축을 푼 `clickduet-main` 폴더에서 실행하세요. Git으로 받았다면 저장소 최상위 폴더를 사용하세요.

[별도 시험](test/results/two-guest.json)에서 두 VM 사이의 연결을 끊고 A에 `v2`를 썼습니다. Python 3.9 이상으로 양쪽에서 ReplicatedMergeTree 행 하나를 읽은 기록을 재생합니다. 서버 접속이나 설정 변경은 없습니다.

```sh
python3 -I -B test/replay.py --lang ko
```

예상 출력

```text
clickduet  기록 재생
연결  A=v1  B=v1  검사 통과
단절  A=v2  B=v1  peer_unavailable
재연결  A=v2  B=v2  검사 통과
```

연결을 복구한 뒤에야 B에서도 `v2`가 보였습니다. 여기서 대조한 행은 한 건입니다. 삽입에 실패한 것처럼 보여도 같은 ID가 이미 저장됐을 수 있습니다.

### 오류 319 뒤에 찾은 2번 행

[![오류 319 뒤에 A에서 1번과 2번, B에서 1번만 조회됩니다.](docs/recovery.ko.svg)](https://fjvbn2003.github.io/duet-lab/flow.html?tool=clickduet&lang=ko&step=1)

별도 실험에서 `insert_quorum=2`로 2번 행을 한 번만 보냈습니다. 클라이언트가 오류 319를 받았을 때 A에는 이미 2번이 있었고, 재시도 없이 B에도 같은 행이 생겼습니다. 재시도를 결정하기 전에 원래 요청 ID로 양쪽의 행 수와 값을 확인하세요.

[직접 조작하기](https://fjvbn2003.github.io/duet-lab/flow.html?tool=clickduet&lang=ko&step=1) · [짧은 GIF 보기](https://fjvbn2003.github.io/duet-lab/animations/clickduet.ko.gif) · [복구 전 확인 순서](https://github.com/fjvbn2003/duet-lab/wiki/Recovery-decisions-KO)

## 배포 전 확인 사항

> **투표하는 Keeper가 멈추면 쓰기도 멈춥니다.**
> 투표 노드(lead)가 사라져도 대기 노드(follow)는 자동으로 승격되지 않습니다.
> 대기 노드에서 `SELECT`가 성공해도 복제 테이블의 `INSERT`는 거부될 수 있습니다.
> 이전 노드가 성공으로 응답한 행도 대기 노드에 없을 수 있습니다.
>
> 클라이언트 쓰기를 중단하고 이전 노드를 격리하세요. 두 사본을 각각 백업하고
> 앱이 성공 응답을 받은 ID를 대조한 뒤 [수동 복구](docs/recovery.ko.md)를 결정하세요.
> 이전 투표자가 격리에서 풀리면 양쪽에서 서로 다른 쓰기를 받을 수 있습니다.
> [기동 차단 절차](docs/operations.ko.md#정지한-투표-노드-보호)와
> [데이터 확인 시험](test/results/verify-scope.md#한국어)을 읽고 재가입 전에
> `rejoin`과 `salvage`의 영향을 검토하세요.

초기 성능 수치는 한 장비에서 측정했습니다. 호스트 포트, 분산 DDL, systemd 재시작은
[Linux VM 두 대에서 별도로 확인했습니다](#배포-검증).

<a id="누구를-위한-도구인가"></a>

## 서버와 저장소 조건

서버 두 대에 ClickHouse의 복제본을 하나씩 두고, 조정 서비스에도 같은 서버를
쓰는 환경을 가정합니다. 투표 노드를 잃었을 때 운영자가 확인할 때까지 쓰기를
멈출 수 있는지 먼저 확인하세요. 별도 공유 스토리지나 Kubernetes는 필요하지 않습니다.

## Keeper 구성 선택

| 방법 | 한 대가 멈췄을 때 |
|---|---|
| ClickHouse Keeper 세 대 | 세 번째 기계가 필요합니다. 한 서버에 두 대를 올리면 그 서버를 잃을 때 과반도 잃습니다. |
| 투표하는 Keeper 두 대 | 둘 모두 있어야 과반입니다. 한 대라도 멈추면 Keeper 변경을 중단해야 할 때 적합합니다. |
| 한 서버에만 Keeper 한 대 | 그 서버를 잃으면 Keeper 상태가 사라집니다. 남은 서버에는 데이터만 있고 복제 메타데이터가 없습니다. |
| 독립된 서버 두 대에 `Distributed` 테이블로 양쪽에 쓰기 | Keeper는 필요 없지만, 쓰기를 놓친 쪽을 고쳐 주는 것이 없고 양쪽에 걸친 중복 제거도 없습니다. |
| 비동기 복사(`clickhouse-backup`, cron으로 `remote()`) | 복사 주기만큼 데이터가 늦고 대상 사본이 쓰기 요청을 대신 처리하지 못합니다. |

clickduet은 **투표하는 Keeper 한 대와 learner 한 대**를 띄웁니다. learner는
Keeper 로그를 받기만 하고 투표하지 않으므로, 투표자 혼자서 과반입니다. 투표자가
있는 서버를 잃으면 운영자가 먼저 해당 서버를 격리하고 누락된 쓰기를 확인한 뒤
`promote` 실행 여부를 결정합니다. learner가 뒤처졌을 수 있습니다.
[설계와 측정 결과](docs/design.md)를 참고하세요.

[컨테이너 두 개로 비교](test/results/verify-scope.md#한국어)했을 때 B를 중지해도
A는 두 구성에서 모두 `imok`로 답했습니다. 새 클라이언트가 Keeper 값을 바꿀 수
있었던 것은 B가 learner일 때뿐이었습니다. 격리된 시험 장비에서 `make compare`로
확인할 수 있습니다. SQL 삽입은 별도로 시험하세요.

[두 노드 확인을 기다리다 시간 초과가 난 시험](test/results/verify-scope.md#한국어)에서는
클라이언트가 오류를 받았는데도 남은 서버에 행이 보였습니다. 다시 보내기 전에
기존 요청 ID부터 확인하세요. 다른 ID로 보내면 같은 사건이 두 번 집계될 수 있습니다.

## 동작 방식

```
 서버 1 (lead)                                  서버 2 (follow)
 +--------------------------+                   +--------------------------+
 | clickduet        server  |<--- 9000, 9009 -->| clickduet        server  |
 |    | 9181 (노드 내부망)  |                   |    | 9181 (노드 내부망)  |
 | clickduet-keeper  VOTER  |<--- 9234/9235 --->| clickduet-keeper LEARNER |
 +--------------------------+       Raft        +--------------------------+
```

- 테이블은 `ReplicatedMergeTree`입니다. 한 쌍이 정상인 동안 **두 서버 모두
  읽기와 쓰기를 받습니다.** "lead"는 투표하는 Keeper가 어느 쪽에 있는지를
  가리킬 뿐입니다.
- 각 서버는 자기 노드의 Keeper 와만 통신합니다. Keeper의 클라이언트 포트는
  링크를 건너지 않습니다.
- `promote`는 한 쌍의 *epoch*를 올리고 Keeper를 두 Raft 포트 중 다른 쪽으로
  옮깁니다. 돌아온 옛 lead가 승격된 Keeper에 닿지 못하게 하려는 것입니다.
  같은 포트에 두면 옛 투표자의 첫 메시지에 승격된 Keeper가 이미 적용한 로그를
  되돌리다가 종료하는 것을 실측했습니다.

## 빠른 시작

처음에는 실제 계정과 데이터가 없는 시험용 노드 두 대를 사용하세요. [설치와 롤백](https://github.com/fjvbn2003/duet-lab/blob/main/docs/deployment.ko.md)에서 검증한 클라이언트를 준비하는 방법을 확인하세요. 도구를 이전 버전으로 돌려도 엔진 데이터는 복원되지 않습니다.

Podman을 쓰면 `up` 전에 [두 호스트의 컨테이너 DNS](docs/operations.ko.md#podman-네트워크-점검)를
각각 확인하세요. 서버가 같은 호스트의 Keeper를 컨테이너 이름으로 찾습니다.

포트는 기본적으로 `127.0.0.1`에만 게시됩니다. 두 서버를 연결할 때는 아래 예시 주소를
서로 통신할 수 있는 각 서버의 사설망 주소로 바꾸세요. [포트와 업그레이드](docs/operations.ko.md#포트-설정)

서버마다 필요한 것: Podman 또는 Docker, Python 3.6 이상, 이미지
`clickhouse/clickhouse-server:26.8`. 포트 9000, 9009, 9234, 9235는 두 서버
사이에서만 열어 둡니다. 도구는 `bin/clickduet` 파일 하나가 전부입니다. 이
파일을 두 서버에 복사해 `PATH`에 두면 됩니다.

```sh
# 한 서버에서 한 번 만들고, 파일을 다른 서버로 복사합니다
(umask 077; set -C; clickduet secret > pair.secret)

# 서버 1 (192.0.2.11)
clickduet up --node-id 1 --role lead   --advertise 192.0.2.11 --peer 192.0.2.12 --secret-file pair.secret \
  --raft-bind 192.0.2.11 --publish 192.0.2.11:9000:9000 --publish 192.0.2.11:9009:9009

# 서버 2 (192.0.2.12)
clickduet up --node-id 2 --role follow --advertise 192.0.2.12 --peer 192.0.2.11 --secret-file pair.secret \
  --raft-bind 192.0.2.12 --publish 192.0.2.12:9000:9000 --publish 192.0.2.12:9009:9009

clickduet status
clickduet client          # 로컬 관리자 계정의 clickhouse-client
```

```sql
CREATE DATABASE app ON CLUSTER duet;
CREATE TABLE app.events ON CLUSTER duet (ts DateTime, id UInt64, body String)
  ENGINE = ReplicatedMergeTree ORDER BY (ts, id);
```

뷰와 사용자도 `ON CLUSTER duet`으로 만드세요. 나중에 합류하거나 다시 만든 follow에는
복제 테이블만 생깁니다. `up`, `rejoin`, `verify`가
[빠진 항목](docs/operations.ko.md#뷰와-다른-테이블-사용자)을 알려 줍니다.

인터넷이 막힌 서버에는 이미지와 프로그램을 파일 하나로 가져갑니다. 연결된
기계에서 `clickduet bundle`, 서버에서 `clickduet load`를 실행합니다. 장애 대응을
포함한 전체 순서는 [examples/README.md](examples/README.md)에 있습니다.

## 운영 상태 확인

설정이 끝나면 주기적인 점검에는 읽기 전용 `check`를 사용합니다.
Keeper 구성과 epoch, 복제 큐 및 지연을 확인합니다. `status`는 사전 읽기 검사를 통과한 경우에만 쿼럼 쓰기를 시도합니다. 읽기 전용 점검에는 `check`를 사용하세요.

```sh
bin/clickduet check --json
bin/clickduet check --prometheus --max-lag-seconds 59
```

정상은 종료 코드 0, 이상 감지는 1입니다. 위 기준값은 예시입니다.
epoch가 다르면 쓰기 요청을 차단하고 양쪽 서버를 확인합니다. 복구 방법을 정하기 전에 Keeper 데이터와 분리된 파트를 보존합니다.

요청을 알맞은 노드로 보내려면 두 서버에서 `clickduet serve`를 실행하세요. HAProxy 같은 로드
밸런서의 HTTP 상태 검사에 답합니다. [라우팅 안내](docs/routing.ko.md)

[운영 가이드](docs/operations.ko.md)에서 지표와 복구 순서를 확인하거나
[Duet Lab](https://github.com/fjvbn2003/duet-lab/blob/main/README.ko.md)에서
`./duet-lab run clickhouse --report replay.html`로 임시 노드 두 대의 통신 단절을 재현할 수 있습니다.

## 명령

| 명령 | 하는 일 |
|---|---|
| `up` | 이 노드(서버와 Keeper)를 띄우고 한 쌍에 합류합니다. 그사이 상대가 승격되었으면 lead는 Keeper를 띄우지 않습니다. `--image NEW --set-image`로 [이미지를 바꿉니다](docs/operations.ko.md#clickhouse-이미지-바꾸기). |
| `check [--json] [--max-lag-seconds N]` | 읽기 전용 복제 상태 점검. `--prometheus` 출력도 지원합니다. |
| `serve [--listen HOST:PORT]` | 로드 밸런서용 HTTP 상태 검사 `/lead`, `/write`, `/read`, `/read-stale`에 답합니다. 읽기만 합니다. [라우팅 안내](docs/routing.ko.md). |
| `status` | 역할, epoch, Keeper 구성원, 읽기 전용 테이블, 복제 큐, 그리고 쿼럼 INSERT 한 건의 왕복 시간. 정상이면 0, 아니면 1로 끝납니다. |
| `verify [--database D] [--require-table D.T]` | 복제 테이블을 비교합니다. 같은 경우 0, 차이 1, 비교 범위를 확인할 수 없으면 2. [필수 테이블 설정](docs/operations.ko.md#필수-테이블-검증). `--json`, `--wait N`. |
| `promote --plan` | 기존 주 노드를 격리한 후 [승격 후보와 확인 절차](docs/recovery.ko.md)를 검토합니다. |
| `rejoin [--wipe]` | 변경 계획을 확인합니다. `--yes`를 지정하면 이 노드가 상대를 따릅니다. `--wipe`는 기존 데이터를 보존하고 새 저장소에서 복제 테이블을 재구성합니다. 주 노드가 이 노드에만 있는 파트를 기다리는 동안에는 거부합니다. |
| `promote --resume` | 중간에 멈춘 승격을 마저 끝냅니다. `--peer-fenced RECORD`가 필요합니다. [복구 안내](docs/recovery.ko.md#중간에-멈춘-승격)를 보세요. |
| `salvage` | `rejoin`이 빼 둔 파트 안에서 테이블에 없는 행을 셉니다. `--apply`는 그 행을 넣습니다. 사람이 직접 분리한 파티션은 목록에만 보이고 건너뜁니다. `--include-detached`를 붙이면 함께 읽습니다. |
| `join` | follow에서 상대의 복제 테이블을 만듭니다. |
| `guard` | 이 lead가 밀려났으면 1로 끝납니다. systemd 유닛의 `ExecStartPre` 용입니다. |
| `bundle`, `load` | 이미지와 프로그램을 체크섬이 붙은 파일 하나로 오프라인 호스트에 옮깁니다. |
| `quadlet` | Podman 유닛을 생성합니다. 기존 투표 노드는 상대를 확인할 수 없으면 시작하지 않습니다. |
| `down` | 이 노드의 컨테이너를 지웁니다. 데이터와 설정은 남습니다. |
| `client`, `keeper` | 이 노드의 `clickhouse-client`, Keeper 네 글자 명령. |
| `secret`, `version` | 새 공유 비밀값, 버그 보고에 붙일 버전 정보. |

### 운영자 승인 후 승격

장애 중에는 복제 연결이 끊겨도 팔로워를 자동 승격하지 않습니다.
애플리케이션 쓰기를 멈추고 이전 주 노드가 다시 쓰기를 받을 수 없도록
전원이나 독립된 관리 경로로 격리하세요. 운영 기록에 노드 ID와 증거를 남기세요.
작업 기록 번호는 운영자의 확인을 기록할 뿐 실제 격리를 수행하거나 검증하지 않습니다.

팔로워에서 아래 두 명령을 **따로** 실행하세요. 첫 명령이 보여 주는
서버와 Keeper의 컨테이너 ID 및 시작 시각, 에포크와 Keeper 로그 위치를 대조하고, 마지막 백업과 성공 응답 기록을 확인하세요.
손실 가능성을 수용할 수 없다면 중단하세요.

```sh
bin/clickduet promote --plan
```

같은 호스트와 사용자, 같은 옵션으로 5분 안에 한 번만 확인할 수 있습니다.
격리 증거와 승인한 요청을 확인하고 손실 위험을 수용할 때만 다음 블록을 실행하세요.
대화형 터미널에서 안내에 따라 코드를 입력한 뒤 공개해도 되는 기록 번호를 입력합니다.
확신할 수 없다면 Ctrl+C로 입력을 취소하고 쓰기를 중단한 상태로 유지하세요.

```sh
(
  if ! test -t 0
  then
    printf '%s\n' '대화형 터미널에서 실행하세요.' >&2
    exit 1
  fi
  printf '%s\n' '방금 검토한 계획의 일회용 코드를 입력하세요' >&2
  IFS= read -r CODE || exit 1
  test -n "$CODE" || exit 1
  printf '%s\n' '격리를 확인한 작업 기록 번호를 입력하세요' >&2
  IFS= read -r RECORD || exit 1
  test -n "$RECORD" || exit 1
  bin/clickduet promote --confirm "$CODE" --peer-fenced "$RECORD" --accept-data-loss
)
```

[복구 절차 및 업그레이드 주의 사항](docs/recovery.ko.md)을 읽고 기존 노드를
재가입시키세요. 양쪽 상태와 데이터, 성공 응답 기록을 대조한 뒤 쓰기를 재개하세요.

## 장애별 동작

아래는 이전 버전의 실측값입니다. 현재 명령은 [복구 절차](docs/recovery.ko.md)를 따르세요.

ClickHouse 26.8.61.11로 측정했고, 반복한 시나리오는 중앙값입니다. 두 번의
실행을 모두 담은 표는 [docs/scenarios.md](docs/scenarios.md)에 있습니다.

| 상황 | 일어나는 일 | 실측 (1차 / 2차) |
|---|---|---|
| 두 노드 정상 | 양쪽 모두 읽기와 쓰기를 받습니다. | `status`의 쿼럼 INSERT: lead에서 중앙값 47 / 55 ms, follow에서 54 / 49 ms (s01) |
| follow가 죽음 | lead는 쓰기를 계속 받습니다(INSERT 80건 중 80건). follow는 돌아오면 스스로 따라잡습니다. | 컨테이너를 다시 띄운 뒤 5.5 / 3.6 초에 따라잡음 (s03) |
| follow가 없는 동안 lead가 100만 행을 쓰고 병합 | 병합된 파트를 받아 옵니다. | 컨테이너 시작 뒤 5.6 / 5.6 초에 전체 행 확보 (s11) |
| follow가 디스크를 잃음 | `rejoin --wipe --yes`로 새 저장소에 다시 채웁니다. | 200만 행(15.62 MiB): 4.9 / 5.2 초 (s12) |
| lead의 컨테이너가 죽음 | follow의 INSERT는 실패하고 `SELECT`는 계속 됩니다. 절체는 없습니다. | 첫 오류까지 5.2 / 5.1 초, 모든 테이블이 읽기 전용이 되기까지 5.3 / 5.2 초 (5회 중앙값, s04) |
| 링크가 끊김 | lead는 쓰기를 계속 받습니다. follow는 위보다 늦게 읽기 전용이 됩니다. | 17.9 ~ 30.1 초 뒤 읽기 전용, 중앙값 29.9 / 29.9 초. 링크 복구 뒤 0.4 / 1.1 초에 다시 쓰기 가능 (s05) |
| follow에서 `promote` | follow가 lead가 되어 쓰기를 받습니다. | 명령 시작부터 종료 코드 0까지 25.3 / 25.7 초 (3회 중앙값, s06) |
| ... 그때 잃은 것 | 응답까지 받은 단건 INSERT 중 promote 직후 승격 노드에 없던 것. | 184, 178, 180건 중 0, 0, 0건 / 180, 180, 179건 중 0, 0, 3건 (s06) |
| 이전 주 노드를 런타임에서 강제 시작 | **다시 쓰기를 받습니다.** 승격된 Keeper는 영향을 받지 않습니다. | 컨테이너 시작 뒤 5.5 ~ 5.7 초에 첫 INSERT 성공 (s06, s15) |
| 옛 lead에서 `rejoin`, 이어서 `salvage --apply` | 승격 노드를 따르게 됩니다. 상대가 모르는 파트는 따로 빼 두고, 한 쌍에 없던 행만 넣습니다. | `rejoin` 15.6 ~ 29.8 초, 중앙값 16.4 / 29.4 초. 그 뒤 응답받은 행 누락 0, 중복 0 (6회 모두, s08, s09) |
| promote 150 초 뒤에 옛 lead가 돌아옴 | 위와 같이 `rejoin` 됩니다. 승격된 Keeper가 아직 자리를 내주려 하고 있습니다. | `rejoin` 18.6 / 18.8 초, 그사이 쓴 50행이 옛 lead에 있음 (s20) |
| 스플릿 브레인(링크 단절 중 promote, 양쪽이 50행씩 받음) | 양쪽 `status`가 `BOTH NODES SAY LEAD`를 표시합니다. epoch가 낮은 쪽에서 `rejoin`, `salvage --apply`. | 양쪽 150행, 중복 0. 옛 lead가 새 행을 기존 행과 병합해 둔 경우에도 같음 (s10) |
| 계획된 역할 교체 | `down`, `promote`, `rejoin`. 잃는 것 없음. | 어느 노드도 쓰기를 받지 않은 시간 54.6 / 55.0 초 (s14) |
| 한 노드가 내려간 동안 `ON CLUSTER` DDL | 타임아웃 오류로 돌아옵니다. 살아 있는 노드에는 테이블이 생기고, 다른 노드는 돌아와서 실행합니다. | 노드의 컨테이너 시작 뒤 5.6 / 0.7 초에 대기 중이던 문장 실행 (s16) |
| 한 노드가 내려간 동안 `insert_quorum = 2` | INSERT가 실패하지만, 그 행은 로컬 복제본에 들어가 있습니다. | `insert_quorum_timeout`(5초로 설정) 뒤 실패: 5.1 / 5.1 초 (s17) |

lead가 없는 동안 follow에서 애플리케이션이 받는 오류 원문입니다.

```
Code: 999. ... Coordination::Exception: Coordination error: Connection loss. (KEEPER_EXCEPTION)
Code: 242. ... Table is in readonly mode: replica_path=/clickhouse/tables/1/app/w/replicas/n2. (TABLE_IS_READ_ONLY)
```

클라이언트 기본값으로는 `INSERT`가 이렇게 빨리 실패하지 않습니다. 26.8에서
`insert_keeper_max_retries`는 20이고 `async_insert`가 켜져 있어, 같은
`INSERT`가 각각 약 143 초와 120 초 뒤에야 돌아왔습니다(s04). 애플리케이션에
자체 재시도가 있다면 `insert_keeper_max_retries = 0`으로 두십시오.

## 시험 환경

**첫 실행에서 ClickHouse가 Keeper를 찾지 못한다면** 두 호스트의
[컨테이너 DNS](docs/operations.ko.md#podman-네트워크-점검)를 확인하세요.
Ubuntu 24.04 최소 설치에서 Podman은 CNI를 사용했고 `dnsname` 플러그인이 없었습니다.
[설치 전 검사를 추가하자](test/results/ubuntu/first-start.json) 두 곳 모두 설정과 컨테이너, 볼륨을 만들기 전에
멈췄습니다. 플러그인을 설치하고 호스트마다 새 네트워크에서 확인했습니다.

DNS가 동작한 뒤 [통신을 끊자](test/results/ubuntu/two-guest.json) 같은 ID를 조회해도
A에서는 `v2`, B에서는 `v1`이 나왔습니다. 엄격한 부팅 검사를 켜고
[B와 A를 차례로 재부팅](test/results/ubuntu/rolling-reboot.json)하는 시험도 했습니다.
B에서 Podman이 `Up`이라고 표시한 뒤에도 ClickHouse가 한동안 시작 중이었습니다.
`up`은 로컬 `SELECT 1`에 응답이 와야 상대를 확인합니다. 시간이 초과되면
로그를 보존하고 디스크 사용 상태와 서버 로그를 먼저 살펴보세요. 쓰기를 다시 열기 전에는
[필수 테이블을 비교](docs/operations.ko.md#필수-테이블-검증)하고 성공으로 응답한 요청과 대조하세요.

| | |
|---|---|
| clickduet | 0.1.0 |
| ClickHouse | 26.8.61.11, 이미지 `docker.io/clickhouse/clickhouse-server:26.8`, linux/arm64, id `sha256:3ae7c5fd68795510bed0e6dc38d6aeb7d54e60cea1732b16fc3ad787ab5036d6` |
| 런타임 | Docker 29.7.2 (Docker Desktop, 커널 7.0.12-linuxkit, CPU 10개, 7.7 GiB) |
| 호스트 | macOS 26.5.2, Darwin 25.5.0, arm64, bash 3.2.57, Python 3.9.6 |
| 구성 | 두 노드를 한 기계에: 컨테이너 네 개, 링크 역할의 네트워크 하나 |
| 실행 | 시나리오 전체 2회(검사 136개와 135개, 실패 0, 1615초와 1676초), Keeper 탐침 2회(각 10개, 실패 0). 2026-12-14 UTC. 다른 시험 장치의 쉬고 있는 컨테이너 둘이 내내 같은 엔진에서 돌았습니다 |

원자료: [test/results/](test/results/).

## 알려진 한계

- 자동 절체가 없습니다. 설계상 그렇습니다. 사람이 `promote`를 실행합니다.
- lead를 잃고 아무도 승격하지 않은 동안 follow는 읽기 전용입니다.
- 승격 중에 성공한 INSERT도 유실될 수 있습니다. `insert_quorum = 2`는 두 번째
  복제본의 응답을 기다립니다. 시간 초과 후에도 로컬에 행이 남을 수 있으므로(s17)
  재시도 전에 고유한 요청 ID로 대조하세요.
- 새 독립 컨테이너는 자동 재시작하지 않습니다. 이전 유닛은 설치 당시 정책을
  유지합니다. `clickduet up`과 새 유닛은 주 노드의 Keeper 기동 전에 상대를
  확인합니다. 전원과 클라이언트 격리는 별도로 유지하세요.

- `salvage`는 행 전체를 비교합니다. 똑같은 행은 한 번으로 세고, 그사이 한 쌍이
  바꾼 행은 옛 모습으로 다시 들어갑니다. 그사이 새 lead에서 지우거나 DROP 한
  행도 마찬가지입니다.
- 수동 복구 중 쓰기는 중단됩니다. 10만 행으로 진행한 [관리 방식 전환](docs/recovery.ko.md#quadlet에서-수동-복구로-전환)
  시험에서 주 노드 중지부터 승격 완료까지 약 129초가 걸렸습니다. 운영자의
  검토와 재가입, 검증 시간은 따로 확보하세요.
- Raft 포트에는 인증이 없습니다. 상대 서버에서만 닿게 방화벽으로 막으십시오
  ([SECURITY.md](SECURITY.md)).
- 샤드 하나에 복제본 둘입니다. 0.1.0은 노드 사이에 TLS를 쓰지 않습니다.

## 배포 검증

2026년 12월 14일(UTC) 서로 다른 워커의 Rocky Linux 9.8 x86_64 KubeVirt VM 두 대에서
SELinux 강제 모드와 루트리스 Podman 5.8.2를 사용했습니다. 호스트에 공개한 IPv4
포트를 통해 `ON CLUSTER`로 실행한 `CREATE DATABASE`와 `CREATE TABLE`이 양쪽에서
완료됐습니다. 통신을 끊으면 두 값이 달라지고, 다시 연결하면 값이 같아지고
`verify`가 통과했습니다. 양쪽을 사용자 Quadlet 서비스로 전환해 순차 재시작하고,
상대 서비스를 중지한 상태에서 엄격 모드가 시작을 거부하는지도 확인했습니다.

[검증 기록](test/results/operations.md) · [업그레이드 주의점](docs/operations.ko.md#호스트-포트와-재시작) · [기존 CI 실행](https://github.com/fjvbn2003/clickduet/actions/runs/48927753722)

<a id="미실측"></a>

## 아직 시험하지 않은 조건

- rootful Podman, 서버나 Keeper 데이터용 호스트 디렉터리
- 물리 장비 고장, 장거리 통신망, AVX2가 없는 CPU
- 수십 MB를 넘는 데이터, 지속 부하, 분리 중의 스키마 변경, 26.8.61.11 이외의
  ClickHouse 버전과 업그레이드.

## 문서

- [examples/README.md](examples/README.md): 서버 두 대에서 쓰는 순서.
- [docs/routing.ko.md](docs/routing.ko.md): 로드 밸런서로 요청을 알맞은 노드에 보내는 방법.
- [docs/design.md](docs/design.md): 투표자 한 대와 learner 한 대를 고른 근거,
  탐침 결과, `promote`, `rejoin`, `salvage`의 동작, 한계.
- [docs/scenarios.md](docs/scenarios.md): 모든 시나리오와 수치.
- [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md),
  [CHANGELOG.md](CHANGELOG.md).

## 라이선스

MIT No Attribution. [LICENSE](LICENSE)를 보십시오.

## 관련 프로젝트

서비스 노드는 두 대입니다. 자동 승격은 없습니다. 쓰기 역할을 바꿀 때는 기존 쓰기 경로가 차단됐는지 먼저 확인하세요.

[두 VM 시험 결과](test/results/operations.md) · [주 VM 정지와 수동 복구 시험](test/results/manual-recovery.md#한국어) · [만료된 승인 거부와 재합류 시험](test/results/approval-expiry.md#한국어)

[백업 복원 실험](https://fjvbn2003.github.io/duet-lab/recovery.html?engine=clickhouse&lang=ko) · [기존 방식과 비교](https://fjvbn2003.github.io/duet-lab/compare.html?tool=clickduet&lang=ko) · [도구 안내](https://fjvbn2003.github.io/duet-lab/tools.html?tool=clickduet&lang=ko) · [복구 사례 12개](https://fjvbn2003.github.io/duet-lab/cases/ko/)

같은 시리즈의 두 노드 도구: [pgduet](https://github.com/fjvbn2003/pgduet/blob/main/README.ko.md) (PostgreSQL) · [mariaduet](https://github.com/fjvbn2003/mariaduet/blob/main/README.ko.md) (MariaDB) · [valkeyduet](https://github.com/fjvbn2003/valkeyduet/blob/main/README.ko.md) (Valkey) · [etcdduet](https://github.com/fjvbn2003/etcdduet/blob/main/README.ko.md) (etcd) · [weedduet](https://github.com/fjvbn2003/weedduet/blob/main/README.ko.md) (SeaweedFS) · [sqliteduet](https://github.com/fjvbn2003/sqliteduet/blob/main/README.ko.md) (SQLite) · [couchduet](https://github.com/fjvbn2003/couchduet/blob/main/README.ko.md) (CouchDB) · [natsduet](https://github.com/fjvbn2003/natsduet/blob/main/README.ko.md) (NATS JetStream) · [s3duet](https://github.com/fjvbn2003/s3duet/blob/main/README.ko.md) (S3) · [ociduet](https://github.com/fjvbn2003/ociduet/blob/main/README.ko.md) (OCI 이미지) · [gitduet](https://github.com/fjvbn2003/gitduet/blob/main/README.ko.md) (Git). [Duet Lab](https://github.com/fjvbn2003/duet-lab/blob/main/README.ko.md)에서 전체 도구를 비교하고 오프라인 묶음을 받을 수 있습니다.

[문제 제보와 시험 결과 공유](https://github.com/fjvbn2003/clickduet/issues/new/choose) · [브랜치 전략](BRANCHING.md#한국어) · [비공개 보안 제보](SECURITY.md)
