# 요청을 알맞은 노드로 보내기

[English](routing.md) · [모니터링](operations.ko.md) · [수동 복구](recovery.ko.md) · [처음으로](../README.ko.md)

`clickduet serve`는 노드 한 대의 상태를 HTTP 상태 검사로 알려 줍니다. 두 노드에 모두 묻는
로드 밸런서는 [수동 승격](recovery.ko.md)이나 `rejoin` 뒤에도 설정을 고치지 않고 새 lead를
따라갑니다. `serve`는 읽기만 합니다. 노드를 승격하거나 클라이언트를 옮기거나 설정을 바꾸지
않습니다.

## 두 서버가 돌아와도 쓰기를 닫아 둘 때

이 문서 아래의 [HAProxy 설정](#haproxy)은 서버가 알려 준 역할을 따라갑니다.
**앱을 다시 열 때 별도 승인이 필요하다면** [Duet Lab의 승인 실습](https://github.com/fjvbn2003/duet-lab/blob/957ee88004d012a9788ded8b22fd4506c4ae1f8b/examples/approved_route/README.ko.md)을 먼저 해 보세요.
대상은 A 한 곳입니다. 검사에 실패하면 연결을 끊고 B로 넘기지 않습니다.
두 서버가 다시 정상이어도 운영자가 확인할 때까지 `HELD`가 유지됩니다.

A만 `/lead` 검사에 통과하고 B는 503과 `no: not_lead`를 반환하는 상황을 연습합니다.
`/read`는 양쪽에서 통과해야 합니다. 삽입했던 행이 두 서버에 모두 있는지와
복제 큐에 남은 작업도 따로 확인하세요.

안내에 따라 HAProxy 3.2.31과 Lua 5.4.9를 준비한 뒤 Duet Lab의 최상위 폴더에서
아래 명령을 실행하세요. 첫 명령은 로컬에서 응답을 흉내 냅니다. 61초 전의 승인
번호가 거절되는지, 열려 있던 연결이 끊기는지 확인합니다. 다음 명령은
설명용 주소로 설정만 출력합니다.

```sh
python3 -B examples/approved_route/rehearse.py clickduet A --expiry --lang ko
python3 -B examples/approved_route/config.py clickduet A --a 192.0.2.11 --b 192.0.2.12
```

한쪽만 점검해도 이 경로는 중단됩니다. 프록시를 우회하는 직접 접속은 따로 막아야 합니다.

## 라우팅은 격리가 아닙니다

> - **승격하기 전에 이전 lead부터 격리하세요.** 절차는 [수동 복구](recovery.ko.md)에
>   있습니다. 승격 뒤에 두 lead가 서로를 볼 수 없으면 양쪽 모두 200을 답합니다. 어느 쪽도
>   상대의 상태를 알 수 없습니다.
> - 503은 로드 밸런서가 새 연결을 보내지 않게 할 뿐입니다. 서버 주소를 아는 클라이언트는
>   여전히 직접 INSERT할 수 있습니다.
> - **이미 열린 세션은 누군가 끊을 때까지 남습니다.** 로드 밸런서가 끊어야 합니다
>   (HAProxy에서는 `on-marked-down shutdown-sessions`).
> - 응답은 보통 `--interval`만큼 지난 상태입니다. 이 노드에 대한 조회가 멈추면 조회를 포기할
>   때까지 마지막 응답이 남습니다. 그래도 `--stale-after`보다 오래 남지는 않습니다.

## 실행하기

서버마다 하나씩, 노드를 시작한 계정으로 실행합니다.

```sh
bin/clickduet serve                              # 127.0.0.1:8124 에서 응답
bin/clickduet serve --listen 192.0.2.11:8124     # 로드 밸런서가 다른 장비에 있을 때
curl -i http://127.0.0.1:8124/lead
```

로그인과 TLS가 없습니다. 이 포트에 닿는 사람은 누구나 상태를 볼 수 있습니다. 유휴 연결 64개만
열어도 최대 5초 동안 로드 밸런서의 검사를 막을 수 있습니다. 루프백이나 사설 주소를 쓰고
방화벽에서 로드 밸런서만 허용하세요. IPv6 주소는 `--listen '[::1]:8124'`처럼
대괄호로 묶습니다. `--name`과 `--conf`는 다른 명령과 같은 값을 지정합니다.

| 경로 | 200을 답하는 조건 | 그 밖에는 |
| --- | --- | --- |
| `/lead` | `/write`가 200이고 이 노드가 lead입니다. lead가 둘인 경우가 아니면 많아야 한 대입니다. | 503 |
| `/write` | 이 노드가 INSERT를 받습니다. 이 노드의 Keeper가 세션을 열고, 읽기 전용인 복제 테이블이 없으며, 더 새로운 lead가 알려지지 않았습니다. | 503 |
| `/read` | `/write`와 조건이 같고, 복제 지연이 `--max-lag-seconds` 이내입니다. | 503 |
| `/read-stale` | 이 노드가 `SELECT`에 답하고, 밀려난 lead가 아닙니다. 행이 얼마나 오래됐는지는 모를 수 있습니다. | 503 |
| `/state` | 항상 답합니다. 역할, epoch, 지연, 응답이 지난 시간, 모든 원인을 담은 JSON입니다. | |

`GET`, `HEAD`, `OPTIONS`의 상태 코드는 같습니다. 다른 경로는 404, 다른 메서드는 405, 8 KiB를
넘는 요청은 431, 5초 넘게 걸리는 요청은 408입니다. 동시에 64개까지 연결을 받고, 넘는 연결은
바로 닫습니다.

경보에는 [`check`](operations.ko.md#복제가-정상인지-확인하기)를 쓰세요. `check`는 두 노드를 비교합니다.
여기 있는 경로는 두 노드를 비교하지 않습니다.

## 어느 경로를 쓸까

**INSERT는 `/lead`로 보내세요.** 정상일 때는 두 노드가 모두 INSERT를 받으므로 두 서버가 함께
`/write`에 200을 답해도 정상입니다. 로드 밸런서는 이 상태를 서로 끊긴 두 lead와 구별할 수
없습니다. 두 서버가 함께 `/lead`에 200을 답하는 것은 언제나 잘못된 상태입니다. 이때 로드
밸런서가 새 클라이언트를 거부할 수 있습니다.

이렇게 해도 잃는 것은 적습니다. follow는 lead의 Keeper가 응답하는 동안에만 INSERT를 받습니다.
두 서버에 `/write`를 쓰면 링크가 끊겼을 때 follow에 연결된 클라이언트도 끊깁니다. `/write`가
도움이 되는 경우는 하나입니다. lead의 ClickHouse 서버만 멈추고 Keeper는 계속 실행되는
경우입니다.

**읽기는 `/read`로 보내고, 그 경로에 서버가 하나도 없으면 `/read-stale`로 보내세요.**

| 상황 | `/lead` | `/write` | `/read` | `/read-stale` |
| --- | --- | --- | --- | --- |
| 정상 | lead | 둘 다 | 둘 다 | 둘 다 |
| follow가 멈췄거나 응답하지 않음 | lead | lead | lead | lead |
| 링크가 끊김 | lead | lead | lead | 둘 다 |
| lead를 잃었고 아직 승격하지 않음 | 없음 | 없음 | 없음 | follow |
| follow를 승격함 | 새 lead | 새 lead | 새 lead | 새 lead |
| 이전 lead가 돌아왔고 아직 `rejoin` 전 | 새 lead | 새 lead | 새 lead | 새 lead |
| 서로 볼 수 없는 lead가 둘 | **둘 다** | 둘 다 | 둘 다 | 둘 다 |
| 서로 보이는 lead가 둘 | epoch가 높은 쪽 | epoch가 높은 쪽 | epoch가 높은 쪽 | epoch가 높은 쪽 |

lead를 잃으면 follow는 사람이 승격할 때까지 읽기 전용입니다. follow는 lead가 죽은 것인지
링크만 끊긴 것인지 구별할 수 없습니다. 링크만 끊겼다면 lead는 계속 INSERT를 받고 있습니다.
그래서 follow는 `/read`에서 빠지고 `/read-stale`에는 남습니다. 아래 예제를 쓰면 링크가 끊긴
동안에는 읽기가 lead로 가고, lead가 없어지면 follow로 갑니다.

승격한 뒤에 새 lead가 이전 lead에만 있는 파트를 알고 있을 수 있습니다. 이때는 그 파트를
기다리는 동안 지연이 늘어 `/read`가 `lag_exceeded`로 닫힙니다. 읽기는 `/read-stale`로
이어집니다. 이전 lead가 다시 켜지는 것만으로는 풀리지 않습니다. `rejoin` 전까지 이전 lead는
자기 Keeper를 쓰고, 새 lead는 그 서버에 파트를 요청하지 않습니다. INSERT가 계속되는 CI 시험을
36번 돌렸을 때, 링크가 끊긴 상태로 승격한 경우에는 30번, lead를 강제로 끈 뒤 승격한 경우에는
2번 이렇게 됐습니다. `rejoin`이 끝나면 `/read`가 다시 열립니다.

## ClickHouse의 상태 검사로는 보이지 않는 것

ClickHouse는 HTTP 포트에서 `/ping`과 `/replicas_status`를 제공합니다. ClickHouse 26.8.61.11의
기본 설정으로 [시험](../test/results/routing-arm64-docker.log)하면서 물어본 결과입니다.

| 상태 | `/ping` | `/replicas_status` | `system.replicas` |
| --- | --- | --- | --- |
| lead가 없는 follow. INSERT는 실패 | 200 | 200 | 모든 테이블이 읽기 전용, `absolute_delay` 0 |
| Keeper가 멈춘, 밀려난 lead | 200 | 200 | 모든 테이블이 읽기 전용, `absolute_delay`는 현재 유닉스 시각 |
| 아직 INSERT를 받는, 밀려난 lead | 200 | 200 | 읽기 전용 테이블 없음, `absolute_delay` 0 |

`/replicas_status`는 다른 복제본과 비교한 복제 지연으로 판단하며, 기본값으로는 300초부터
닫힙니다. Keeper 세션이 없는 노드에는 쓸 만한 지연 값이 없습니다. 가장 위험한 것은 마지막
행입니다. 여기에 넣은 INSERT는 성공하지만 상대 노드에는 전해지지 않습니다. 상대의 epoch를
봐야만 알 수 있습니다.

`serve`는 epoch를 비교합니다. 더 높은 epoch를 한 번 본 노드는 `rejoin`할 때까지 모든 경로에서
닫혀 있습니다. 그 뒤에 상대가 다시 보이지 않아도 마찬가지입니다.

## 원인

503의 원인은 본문과 `/state`에 나옵니다.

| 원인 | 의미 |
| --- | --- |
| `not_lead` | `/lead`에만 나옵니다. 이 노드는 follow입니다. |
| `keeper_unavailable` | 이 노드의 Keeper가 세션을 열지 못합니다. lead를 잃었거나, 링크가 끊겼거나, Keeper가 멈췄습니다. |
| `tables_read_only` | 복제 테이블이 하나 이상 INSERT를 거부합니다. 개수는 `status`에 나옵니다. |
| `lag_exceeded` | `/read`에만 나옵니다. 가장 큰 `absolute_delay`가 한도를 넘었습니다. |
| `superseded` | 이 노드 다음에 상대가 승격됐습니다. 이 노드를 [다시 합류](recovery.ko.md)시키세요. |
| `split_brain` | 두 노드가 같은 epoch에서 모두 lead입니다. 양쪽 모두 503을 답합니다. [한쪽을 고르세요](recovery.ko.md). |
| `promotion_unfinished` | `promote`가 중간에 멈췄습니다. [마저 끝내세요](recovery.ko.md#중간에-멈춘-승격). |
| `rejoin_unfinished` | `rejoin`이 실행 중이거나 중간에 멈췄습니다. 테이블이 빠져 있을 수 있습니다. `rejoin --yes`를 다시 실행하세요. 처음에 `--wipe`를 붙였다면 이번에도 붙입니다. |
| `not_joined` | 새 follow가 아직 lead에 연결하지 못했습니다. |
| `tables_missing` | 서버가 복제 테이블을 모두 읽어 들이지 않았거나 `join`이 끝나지 않았습니다. |
| `state_mismatch` | 실행 중인 서버의 역할이나 epoch가 저장된 상태와 다릅니다. `promote` 중에는 잠깐 나타날 수 있습니다. |
| `peer_unchecked` | 이 노드가 막 응답하기 시작했거나 마지막 응답이 만료된 뒤이고, 그 뒤로 상대에게 아직 묻지 않았습니다. |
| `local_unavailable` | 이 노드에 대한 마지막 조회가 실패했습니다. 실패한 조회는 곧바로 한 번 다시 합니다. |
| `local_stale` | `--stale-after` 안에 끝난 조회가 없습니다. |
| `node_identity` | 상대 주소가 이 노드로 되돌아옵니다. |

상대가 응답하지 않아도 lead는 열려 있습니다. 그러지 않으면 follow가 멈췄을 때 INSERT까지
멈추기 때문입니다.

읽기 전용 테이블이 하나라도 있으면 노드 전체의 `/lead`, `/write`, `/read`가 닫힙니다. 로드
밸런서는 클라이언트가 어느 테이블을 쓰려는지 모르기 때문입니다. 막 만들고 있는 테이블은 세지
않습니다.

| 옵션 | 기본값 | |
| --- | --- | --- |
| `--listen HOST:PORT` | `127.0.0.1:8124` | |
| `--interval S` | 2 | 노드마다 조회하는 간격(초)입니다. |
| `--stale-after S` | 10 | 이보다 오래된 응답은 없는 것으로 봅니다. `--interval`의 두 배 이상이면서 `--interval`보다 1초 이상 길어야 하고, 최대 300입니다. 단조 시계로 잽니다. |
| `--max-lag-seconds N` | 59 | `/read`에 적용합니다. `check`의 기본값과 같습니다. |

HTTP 요청은 마지막 결과만 읽고 새 조회를 시작하지 않습니다. 조회할 때마다 Keeper 세션을 하나
열었다가 닫고, 컨테이너 안에서 `clickhouse-client` 두 개를 실행합니다. 이 조회는
`system.query_log`에 남지 않습니다. 시험에서 유휴 상태인 서버 한 대가 1분 동안 쓴 CPU 시간은
`serve`가 없을 때 2.9~3.0초, 있을 때 5.6~5.7초였습니다.

## 알 수 없는 것

- 가득 찬 디스크, 너무 많은 파트, 부족한 권한이나 할당량. 조회는 INSERT를 하지 않습니다.
- 게시한 ClickHouse 포트에 클라이언트가 실제로 연결할 수 있는지. 조회는 컨테이너 안에서 실행됩니다.
- 서로 다른 행. `verify`로 확인하세요.
- 호스트가 절전 상태였거나 가상 머신이 일시 정지됐던 사실. 그동안 단조 시계가 멈춰 있을 수
  있어서, 다음 조회가 끝날 때까지 오래된 응답이 최근 응답으로 보입니다. 시험하지 않았습니다.
- 재시작하기 전에 알던 것. 밀려난 lead에서 상대에 연결할 수 없을 때 `serve`를 다시 시작하면
  200을 답할 수 있습니다. 그 노드의 Keeper를 시작하지 말고(`up`은 거부합니다) 격리된 채로
  두세요.
- 같은 이름으로 처음부터 다시 만든 노드. epoch가 다시 1부터 시작하므로 양쪽에서 `serve`를
  재시작하세요.
- 상대 노드에만 있는 테이블. `ON CLUSTER duet` 없이 만든 테이블이 이 노드에 없어도 `/read`는
  닫히지 않습니다. `check`는 이 차이를 알려 줍니다. 새 follow는 `up`이나 `join`이 종료 코드
  0으로 끝난 다음에 로드 밸런서에 추가하세요.
- `insert_quorum = 2`를 쓰는 INSERT. follow가 멈춰 있으면 lead가 200을 답해도 실패합니다.

## systemd 사용자 유닛으로 실행하기

[clickduet-serve.service](../examples/routing/clickduet-serve.service)를
`~/.config/systemd/user/`에 복사하고 실제 경로와 주소로 고칩니다.

CI의 `routing` 작업이 systemd 255로 이 유닛을 검사하고 실행합니다.

```ini
[Unit]
Description=clickduet health checks for a load balancer

[Service]
ExecStart=/usr/bin/python3 %h/clickduet/bin/clickduet serve --listen 192.0.2.11:8124
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now clickduet-serve
loginctl enable-linger "$USER"
journalctl --user -u clickduet-serve     # 응답이 바뀔 때마다 한 줄
```

이 유닛은 부팅할 때 자동으로 시작해도 됩니다. 노드가 실행되기 전에는 503을 답하며, 노드를
대신 시작하지 않습니다. `promote`나 `rejoin` 뒤에도 고칠 필요가 없습니다.

## HAProxy

> 이 설정은 복구 후 별도 승인 없이 연결을 다시 받을 수 있습니다.
> 승인이 필요하면 [목적지 하나만 지정하는 설정](#두-서버가-돌아와도-쓰기를-닫아-둘-때)을 사용하세요.

파일은 [haproxy.cfg](../examples/routing/haproxy.cfg)에 있습니다.

> 이 기능을 개발한 환경에는 HAProxy가 없었습니다. CI의 `routing` 작업이 Ubuntu 24.04의
> HAProxy로 이 파일을 실행합니다. 고친 파일은 `haproxy -c -f haproxy.cfg`로 검사하고, 사용하기
> 전에 승격을 연습하세요.

```text
# Role checks only. This file does not require approval to resume connections.
# See docs/routing.md for the operator-controlled route.
global
    maxconn 4096

defaults
    mode tcp
    timeout connect 3s
    timeout check 3s
    timeout client 1h
    timeout server 1h

frontend clickhouse_write
    bind 127.0.0.1:8123
    # Two servers that both say "lead" and cannot see each other. Take no new clients.
    tcp-request connection reject if { nbsrv(clickhouse_lead) gt 1 }
    default_backend clickhouse_lead

backend clickhouse_lead
    option httpchk GET /lead
    http-check expect status 200
    default-server check port 8124 inter 2s downinter 1s fall 2 rise 1 on-marked-down shutdown-sessions
    server clickhouse1 192.0.2.11:8123
    server clickhouse2 192.0.2.12:8123

# Rows arrive here a moment after they were inserted on the other server.
frontend clickhouse_read
    bind 127.0.0.1:8133
    # No server can show that its rows are current, for example after the lead was lost.
    use_backend clickhouse_read_stale if { nbsrv(clickhouse_read) eq 0 }
    default_backend clickhouse_read

backend clickhouse_read
    option httpchk GET /read
    http-check expect status 200
    default-server check port 8124 inter 2s downinter 1s fall 2 rise 1 on-marked-down shutdown-sessions
    server clickhouse1 192.0.2.11:8123
    server clickhouse2 192.0.2.12:8123

backend clickhouse_read_stale
    option httpchk GET /read-stale
    http-check expect status 200
    default-server check port 8124 inter 2s downinter 1s fall 2 rise 1 on-marked-down shutdown-sessions
    server clickhouse1 192.0.2.11:8123
    server clickhouse2 192.0.2.12:8123
```

- `reject` 줄은 두 서버가 모두 lead라고 답할 때 새 클라이언트를 받지 않습니다.
  `use_backend` 줄은 `/read`에 서버가 하나도 없을 때 읽기를 `/read-stale`로 보냅니다.
- 두 서버가 이 주소로 8123 포트를 게시해야 합니다. [빠른 시작](../README.ko.md#빠른-시작)은
  9000과 9009만 게시하므로, 처음 `up`할 때 `--publish 192.0.2.11:8123:8123`을 추가하세요.
  네이티브 클라이언트를 쓴다면 세 backend의 8123을 9000으로 바꾸세요.
- 애플리케이션이 있는 장비나, 애플리케이션만 닿을 수 있는 주소에서 받으세요. 두 서버 중 한
  대에서 HAProxy를 실행한다면 비어 있는 포트를 고르세요.
- ClickHouse에는 로드 밸런서의 주소가 클라이언트로 보입니다. 사용자는 복제되지 않으므로
  애플리케이션 사용자를 `ON CLUSTER duet`로 만드세요.
- `on-marked-down shutdown-sessions`는 잃어버린 lead로 열린 세션을 끊습니다. INSERT를 보내던
  클라이언트는 결과를 알 수 없는 것으로 보고 [확인](operations.ko.md#결과가-확정되지-않은-삽입-처리)해야
  합니다.
- `fall`은 2 이상으로 두세요. 조회 하나가 실패하면 약 0.1초 동안 503을 답합니다. 검사 한 번이
  실패했다고 정상 노드의 세션을 끊으면 안 됩니다.
- `clickhouse_lead`의 서버를 `backup`으로 지정하지 마세요. 둘 다 lead라고 답해도 HAProxy가 한
  대로 세기 때문에 `reject` 줄이 동작하지 않습니다.
- `reject` 줄은 새 연결만 막습니다. lead가 둘이어도 두 서버 모두 정상으로 보이므로, 이미 열려
  있던 세션은 이전 lead에 계속 INSERT합니다.
- lead에 넣은 행은 조금 뒤에 다른 서버에 도착합니다. 방금 넣은 행을 바로 읽어야 하는
  애플리케이션은 쓰기 포트로 읽으세요.

## 시험한 범위

`test/routing.sh`는 ClickHouse 26.8.61.11로 실제 노드 두 대를 띄우고 노드마다 `serve`를 기본
간격으로 하나씩 실행합니다. 모두 한 장비에서 돌며, 위 표에 있는 모든 상태를 차례로 거칩니다.
[실행 기록](../test/results/routing-arm64-docker.log)은 arm64의 Docker 29.7.2에서 HAProxy 없이
실행한 것입니다. 시간은 상황이 생긴 때부터 응답이 바뀔 때까지이며, 50 ms마다 물었습니다.

| 상황 | 응답이 바뀔 때까지 |
| --- | --- |
| lead가 멈춤(`docker pause`). `/lead`에 노드가 없음 | 2.7초 |
| lead를 강제 종료. `/lead`에 노드가 없음 | 1.4초 |
| lead를 강제 종료. follow가 `/write`와 `/read`에서 빠짐 | 3.0초 |
| follow가 응답하지 않음(서버 프로세스를 신호로 멈춤). 모든 경로에서 빠짐 | 3.8초 |
| 링크가 끊김. follow가 `/write`와 `/read`에서 빠짐 | 2.6초 |
| follow를 승격. `/lead`에 나옴 | `promote`가 끝나고 0.9초 뒤 |
| 이전 lead가 다시 합류. `/write`와 `/read`에 나옴 | `rejoin`이 끝나고 0.8초 뒤 |

- `serve`가 실행되는 동안 테이블 40개를 만들고 지웠습니다. 닫힌 경로는 없었습니다.
- 조회하던 클라이언트를 5번 강제로 종료했습니다. `/lead`가 200이 아니었던 시간은 매번 길어야
  122 ms였습니다.
- follow의 `/read-stale`은 lead를 강제 종료한 때부터 승격이 끝날 때까지 계속 200이었습니다.
- 이전 lead는 돌아온 뒤에 어느 경로에서도 200을 답하지 않았습니다.

변화는 다음 조회에서 나타나므로 위 시간은 간격 안의 어느 시점에 일이 생겼는지에 따라
달라집니다. 여기에 로드 밸런서의 시간이 더해집니다. 예제에서는 검사가 두 번 실패해야 합니다.
`test/test_serve.py`는 위의 모든 원인을 컨테이너 없이 시험합니다.

예제 설정은 CI에서 HAProxy 2.8.30으로 실행했습니다. 환경은 Ubuntu 24.04와 Docker 28.0.4입니다
([로그](../test/results/routing-x86_64-ci-docker.log)). CI에서는 Podman으로도 같은 시험을 합니다. 아래는
각각 한 번씩 시험한 결과입니다.

| 상황 | HAProxy를 거친 클라이언트 |
| --- | --- |
| lead를 일시 정지 | 열려 있던 세션이 6.0초 뒤에 끊겼습니다. 새 읽기는 follow로 갔습니다. 이후 Podman으로 36번 돌렸을 때는 4.0~10.4초가 걸렸고, 그중 2번은 클라이언트가 기다린 10초보다 오래 걸렸습니다. |
| lead를 강제 종료하고 follow를 직접 승격 | 42초 동안 INSERT가 받아들여지지 않았습니다. 이 가운데 승격에 27초가 걸렸습니다. |
| 연결을 끊음 | 새 읽기는 lead로만 갔습니다. |
| lead가 둘 | 새 INSERT 495건이 모두 거부됐습니다. **승격 전에 열어 둔 세션은 이전 lead에 계속 썼습니다.** |
| 연결을 복구 | 밀려난 lead로 열려 있던 세션이 2.2초 뒤에 끊겼습니다. |

서버 두 대에 나눈 구성, 많은 테이블, 부하는 시험하지 않았습니다.

```sh
test/routing.sh                  # 두 부분 모두
test/routing.sh haproxy          # 한 부분만. haproxy 또는 systemd
```

프로그램이 없는 부분은 건너뛰고, 이때 스크립트는 종료 코드 77로 끝납니다. HAProxy가 없어도 첫
부분은 상태마다 `serve`가 로드 밸런서에 무엇이라고 답하는지 확인합니다.
