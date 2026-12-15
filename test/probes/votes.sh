# shellcheck shell=bash
# Loaded by keeper-learner.sh after allocating a fresh test sandbox.
validate_votes() {
  local second=$1 config=$2 liveness=$3 result=$4 a=$5 b=$6 healed_a=$7 healed_b=$8
  [[ $liveness = imok && $healed_a = v3 && $healed_b = v3 ]] || return 1
  case "$second" in
    voter)
      [[ $config = "participant participant" && ( $result = session_timeout || $result = session_rejected ) && $a = v1 && $b = v1 ]] ;;
    learner)
      [[ $config = "participant learner" && $result = ack && $a = v2 && $b = v2 ]] ;;
    *) return 1 ;;
  esac
}

session_failure() {
  case "$1" in
    *"Code: 999. Coordination::Exception: Keeper server rejected the connection during the handshake."*)
      echo session_rejected ;;
    *"Code: 209."*"while receiving handshake from ZooKeeper."*"(SOCKET_TIMEOUT)"*)
      echo session_timeout ;;
    *) return 1 ;;
  esac
}

same_pair() {
  local expected=$1 deadline=$((SECONDS + 90))
  while (( SECONDS < deadline )); do
    [[ $(members 1) = "$expected" && $(members 2) = "$expected" ]] && return 0
    sleep 0.5
  done
  return 1
}

read_both() {
  local want=$1 deadline=$((SECONDS + 90))
  while (( SECONDS < deadline )); do
    ON_A=$(kc 1 "get /test-vote" | tail -1)
    ON_B=$(kc 2 "get /test-vote" | tail -1)
    [[ $ON_A = "$want" && $ON_B = "$want" ]] && return 0
    sleep 0.2
  done
  return 1
}

compare_votes() {
  local second=$1 topology expected role config live answer outcome wanted a b
  local ON_A="" ON_B=""
  case "$second" in voter) role=participant ;; learner) role=learner ;; *) return 2 ;; esac
  "$CT" network create --subnet "$PROBE_SUBNET" "$RIG-p-net" >/dev/null || return 1
  topology="$(srv 1 voter 9234) $(srv 2 "$second" 9234)"
  kcfg 1 "$topology" && kcfg 2 "$topology" && krun 1 && krun 2 || return 1
  expected="server.1=$RIG-p-k1:9234;participant;1 server.2=$RIG-p-k2:9234;$role;1"
  same_pair "$expected" || { echo "unexpected membership: $(members 1) / $(members 2)" >&2; return 1; }
  config="participant $role"
  kc 1 'create /test-vote "v1"' >/dev/null && read_both v1 || return 1
  echo "Verified $config, both read v1"
  # Lose B abruptly, leaving A available to a fresh local client.
  "$CT" kill "$RIG-p-k2" >/dev/null || return 1
  sleep 12
  [[ $("$CT" inspect --format '{{.State.Running}}' "$RIG-p-k2") = false ]] && alive 1 || return 1
  live=$(flw 1 ruok)
  [[ $live = imok ]] || return 1
  if answer=$(kc 1 'set /test-vote "v2"'); then
    [[ $second = learner && $(kc 1 'get /test-vote' | tail -1) = v2 ]] || return 1
    outcome=ack
    wanted=v2
  else
    if [[ $second != voter ]] || ! outcome=$(session_failure "$answer"); then
      echo "Unexpected Keeper reply: $(echo "$answer" | head -3 | cut -c1-160)" >&2
      return 1
    fi
    wanted=v1
  fi
  [[ $(flw 1 ruok) = imok && $("$CT" inspect --format '{{.State.Running}}' "$RIG-p-k2") = false ]] || return 1
  echo "B stopped, A replied $live, write attempt $outcome"
  "$CT" start "$RIG-p-k2" >/dev/null && same_pair "$expected" && read_both "$wanted" || return 1
  a=$ON_A; b=$ON_B
  kc 1 'set /test-vote "v3"' >/dev/null && read_both v3 || return 1
  validate_votes "$second" "$config" "$live" "$outcome" "$a" "$b" "$ON_A" "$ON_B" || return 1
  echo "B $second | A $live | $outcome | after restart $a $b | after new write $ON_A $ON_B"
}
