# Acknowledged inserts at promotion and after rejoin

[Recovery steps](../../docs/recovery.md) · [Runbook](../../docs/operations.md) · [Scenarios](../scenarios.sh) · [한국어](#한국어)

On 2026-12-15 UTC four clients sent single-row inserts for five seconds.
We killed the lead under load, promoted B with explicit operator consent
after stopping A, and compared B against the IDs the clients had recorded.
The same disk came back in each case. The two servers were containers on
one host for each run. See the separate [two-host trials](manual-recovery.md).

Each cell gives trials 1 / 2 / 3 in order. Counts are rows, not parts.

| Host and runtime | ClickHouse | Acknowledged | Missing after promotion | Missing after rejoin |
| --- | --- | --- | --- | --- |
| macOS arm64, Docker 29.7.2 | 26.8.61.11 | 168 / 176 / 176 | 0 / 1 / 4 | 0 / 0 / 0 |
| Rocky Linux x86_64, Podman 5.8.2 | 26.8.64.6 | 48 / 44 / 37 | 0 / 0 / 1 | 0 / 0 / 0 |
| Ubuntu x86_64, Docker 29.1.3 | 26.8.61.11 | 132 / 135 / 144 | 12 / 17 / 9 | 0 / 0 / 0 |

[Observed counts, image digests and source hashes](insert-receipts.json).
Each of four clients had to record at least one acknowledged write.
After rejoin every acknowledged ID was present exactly once. No stale
lead write appeared. In the Ubuntu trials 38 of 411 rows were
missing at promotion. The Mac had 5 missing out of 520 and the Rocky
pair 1 out of 129. If only A has a row, losing A's disk could make a
gap permanent. These trials do not establish a loss rate or rank platforms.

An earlier run on the same CLI had 5 of 474 missing on macOS and
0 of 121 missing on Rocky Linux. Before changing port defaults, Ubuntu
had 32 of 426 missing. All those IDs returned with the original disk.
The table above repeats the load drill and the quorum check with one
revision of the harness on all three hosts.

CLI SHA-256 `19e4e7abfec32d397114d333377d9296607ee05d80f1efbd3a4d8682576e11ec`.

## Keeper votes

Run `make compare` on a disposable host. Each trial starts two Keeper
containers without SQL servers and checks both membership views. Both
return `v1` before B is killed. After 12 seconds A still answers `imok`
to `ruok`. A new client tries to set `v2` on A. The table shows the
result and the values read from both servers after restarting B.

| B's role | New session on A with B down | A / B after restart | A / B after another write |
| --- | --- | --- | --- |
| Voter | Handshake timed out or was refused | v1 / v1 | v3 / v3 |
| Learner | Write acknowledged | v2 / v2 | v3 / v3 |

[Per-run results and source hashes](keeper-votes.json).
[Keeper's four-letter commands](https://clickhouse.com/docs/guides/sre/keeper/clickhouse-keeper)
describe what `ruok` checks. A process answering a probe gives no evidence
of quorum. If A is the sole voter, A can continue committing metadata when
B is down. That also leaves B without the latest changes until it catches
up. To require two copies of an inserted row, test the SQL path as well.

## What to do with a timeout

In s17 on all three hosts, with B stopped, a regular
insert still succeeded. With `insert_quorum = 2` and a five-second
timeout we observed code 319, `UNKNOWN_STATUS_OF_INSERT`. A subsequent
read found that ID once on A. Check the
[uncertain write procedure](../../docs/operations.md#resolve-an-uncertain-insert)
before retrying. The observation does not promise that every timeout
will leave a row.

## What an empty table proves

In s21 an empty replicated table matched. An empty selection, a database
with only a local table or a required table missing on both hosts exited 2.
Two empty tables with different column types and Keeper groups returned
1, with `columns`, `keeper_path` and `replica_count` in the JSON output.
A separate selection with a real and a misspelled database also exited 2.
Review the schema separately. A match cannot establish backup freshness.

## Stopped voters

A Docker control allowed a runtime start of an older voting Keeper.
An immediate insert after startup failed with code 667 on one attempt.
The new guard refused direct startup twice and a CLI start allowed the
next insert. Migration tests on Docker and Podman started from
[the earlier release tree](https://github.com/fjvbn2003/clickduet/tree/515fd73fd154be779436ea6cbf1814235912263c).
We kept the original volumes, replaced the follower containers before
the lead and confirmed the original data on both sides. Follow the
[maintenance checklist](../../docs/operations.md#protect-a-stopped-voter).
The guard cannot fence a running process or stop an administrator who
recreates the launch directory.

## Reproduce

Use only an isolated scratch host. `test/scenarios.sh s06 s17 s21` runs
the load, rejoin, quorum and inventory checks. `s06` includes s07–s09.
The full suite also tests deliberately false isolation claims. Never
use these experiments on a shared service.

## 한국어

격리된 시험 환경에서 `make compare`를 실행하면 Keeper 두 대만 띄워 투표 구성을
비교합니다. 양쪽에서 `v1`을 읽고 B를 강제 종료했습니다. 12초 뒤 A는 두 구성
모두 `ruok`에 `imok`로 응답했습니다. B가 투표자라면 A에서 새 연결이 성립하지
않아 B가 복귀한 뒤 양쪽에서 `v1`을 읽었습니다. B가 learner라면 A는 변경을 받아
두 서버가 다시 연결된 뒤 양쪽 모두 `v2`를 반환했습니다. 그다음 `v3`로 바꿨을 때는
두 구성 모두 양쪽에서 새 값이 보였습니다. [실행별 결과](keeper-votes.json)는
Keeper 메타데이터에 한정됩니다. 아래의 SQL 삽입 결과는 따로 확인했습니다.

네 클라이언트가 5초간 쓴 뒤 A를 강제 종료하고 B를 수동 승격했습니다.
세 번의 시험에서 승격 직후 B에 없던 행은 Ubuntu 411건 중 38건,
Mac 520건 중 5건, Rocky Linux 129건 중 1건이었습니다.
모두 기존 디스크를 유지한 A가 복귀한 뒤 누락과 중복이 없었습니다. 매회
한 장비에서 두 노드를 실행했습니다. 장비별 손실률로 일반화할 수 없습니다.

B가 중단됐을 때 두 사본을 기다린 삽입이 오류 319를 냈지만 A에 행이 하나
남았습니다. [재시도 전 절차](../../docs/operations.ko.md#결과가-확정되지-않은-삽입-처리)를
확인하세요. 양쪽 모두 빈 테이블이라도 열 형식이나 Keeper 경로가 다르면
차이로 보고하고, 범위를 확인할 수 없으면 종료값 2로 중단합니다.

직접 기동 차단은 운영자의 물리적인 격리를 대신하지 못합니다. 이전 버전은
[교체 절차](../../docs/operations.ko.md#정지한-투표-노드-보호)에 따라
B부터 한 대씩 갱신하고 원본 데이터와 독립적인 승인 기록을 지키세요.
