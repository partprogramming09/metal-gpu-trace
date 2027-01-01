#!/bin/zsh
# Records a Wine or macOS program with Metal System Trace into $PERF_OUT, keeping the newest KEEP_RUNS runs.
# Usage: [PERF_OUT=dir] [KEEP_TRACE=1] [KEEP_RUNS=N] [PERF_MEMORY=0 skips the Metal memory table] [PERF_TABLES=0 skips the .tables.sqlite] perf_record.sh <label> <seconds> <wine dir|native> <prefix> <working dir> <program> [args...]
#    PERF_QUICK=1 records without Instruments, a program it starts or one it attaches to: FPS and GPU ms as macOS 27 keeps them (quick_report.py)
#    or: perf_record.sh <label> <seconds> attach - - <pid|name>   (records a running program, left running afterwards)
set -euo pipefail

here=${0:A:h}
label=$1 seconds=$2 wine=$3 prefix=$4 workdir=$5
shift 5
py=${METAL_TRACE_PYTHON:-python3}
"$py" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null || {
  echo "perf_report.py needs Python 3.11 or newer and ${py} is older or missing: run metal-gpu-trace with 'uvx metal-gpu-trace', or set METAL_TRACE_PYTHON to a Python 3.11 or newer" >&2; exit 2; }
[[ $label =~ '^[A-Za-z0-9._-]+$' ]] || { echo "label may hold only letters, digits, '.', '_' and '-'" >&2; exit 2; }
[[ $seconds == <1-3600> ]] || { echo "seconds must be 1 to 3600" >&2; exit 2; }
[[ $wine == (native|attach) || -x $wine/bin/wine ]] || { echo "no Wine at $wine/bin/wine (or pass native or attach)" >&2; exit 2; }
[[ $wine != native || ( -f $1 && -x $1 ) ]] || { echo "${1:t} is not an executable file" >&2; exit 2; }
if [[ $wine == native ]]; then
  # a program starts with a Mach-O magic number (also ELF, for the Linux CI) or a #! line
  magic=$(head -c 4 $1 | od -An -tx1 | tr -d ' \n')
  [[ $magic == (cffaedfe|cefaedfe|feedface|feedfacf|cafebabe|bebafeca|7f454c46|2321*) ]] ||
    { echo "${1:t} is not a program the system can run (no Mach-O or #! header)" >&2; exit 2; }
fi
# disk_io.HELPERS, the recorder's own processes in a `ps` line that starts with a number
helpers='^ *[0-9]+ +-?([^ ]*/bin/)?(xctrace|xcrun|awk|zsh|ps)( |$)|[ /](xctrace record|perf_record[.]sh) |[^A-Za-z0-9_/](tool_)?perf_(record|attach)([^A-Za-z0-9_/.]|$)|metal_gpu_trace[/.](sampler|perf_report|quick_report|program_group)'
# ps can fail for a moment on a busy Mac: up to three tries, for the answers a recording cannot start without
steady_ps() {
  local try
  for try in 1 2 3; do
    ps "$@" 2>/dev/null && return
    sleep 0.2
  done
  return 1
}
no_ps() { echo "ps failed three times, so $1; try again" >&2; exit 1; }
if [[ $wine == attach ]]; then
  # an empty name is found in every command line: it would attach to the newest process of the Mac
  [[ -n ${1// /} ]] || { echo "name a pid or a word of the program's command line to attach to" >&2; exit 2; }
  pid=$1
  # a name matches the newest process whose command line holds it, such as Game.exe under Wine (never the caller: PERF_PARENT_PID)
  [[ $pid == <-> ]] || pid=$(steady_ps -axo pid=,command= | awk -v helpers="$helpers" -v name="$1" -v skip="${PERF_PARENT_PID:-0}" '$1 != skip && index($0, name) && $0 !~ helpers {p = $1} END {print p}') ||
    no_ps "the program to attach to cannot be looked for"
  [[ -n $pid ]] && kill -0 $pid 2>/dev/null || { echo "no running process matches $1" >&2; exit 2; }
fi
name=${label}_$(date +%Y%m%d-%H%M%S)
# default: logs/perf beside the clone (the script is in <clone>/src/metal_gpu_trace) when it exists, else ./perf-runs
out=${PERF_OUT:-${here:h:h:h}/logs/perf}
[[ -n ${PERF_OUT:-} || -d $out ]] || out=$PWD/perf-runs
mkdir -p $out
tmp=${TMPDIR:-/tmp}
quick=
[[ ${PERF_QUICK:-0} != 1 ]] || quick=1
[[ -z $quick || -x /usr/bin/metalperftrace ]] || { echo "PERF_QUICK needs macOS 27 or newer (metalperftrace)" >&2; exit 2; }

# Instruments' temporary files peak at about 0.8 GB per recorded second (48 GB measured for 60 s of Wine D3D12); a
# watched recording keeps only its window of PERF_WATCH_S seconds
kept=$seconds
[[ -n ${PERF_WATCH:-} && ${PERF_WATCH_S:-} == <1-> ]] && (( PERF_WATCH_S < seconds )) && kept=$PERF_WATCH_S
need=$(( ${PERF_MIN_FREE_GB:-2 + (kept * 8 + 9) / 10} ))
[[ -z $quick ]] || need=${PERF_MIN_FREE_GB:-1}  # no Instruments, no temporary files
for dir where in $tmp "the temporary folder (TMPDIR)" $out "the runs folder"; do
  free=$(( $(df -k $dir | awk 'NR == 2 {print $4}') / 1048576 ))
  (( free >= need )) && continue
  ways=()  # preflight.disk_hint says the same
  if [[ -z $quick && -z ${PERF_MIN_FREE_GB:-} ]]; then
    (( (free - 2) * 10 / 8 >= 1 )) && ways+=("a recording of up to $(( (free - 2) * 10 / 8 )) s fits")
    ways+=("tier=quick (macOS 27) needs 1 GB")
  fi
  ways+=("METAL_TRACE_MAX_DISK_MB keeps the runs folder under a size" "PERF_MIN_FREE_GB overrides")
  echo "not enough free disk on $where: $free GB free, $need GB needed (${(j:; :)ways})" >&2
  exit 4
done

# one recording at a time, whatever folder each goes to: two programs sharing the GPU spoil both measurements. The lock
# is the user's one (the MCP server's too) unless PERF_LOCK names another; made absolute, since the script cds later
lock=${${PERF_LOCK:-$HOME/Library/Caches/metal-gpu-trace/recording.lock}:a}
mkdir -p ${lock:h}
# the lock holds its owner's pid: a lock whose owner is gone (killed, power loss) is taken over once. The takeover
# runs under a second mkdir lock, so two recordings that find the same dead lock cannot both take it; ps -p also sees
# a live owner that belongs to another user, where kill -0 fails
busy() {
  echo "another recording is running ($lock); remove it if none is (and $lock.takeover, if it is there)" >&2
  exit 3
}
# dead only when ps answers, listing this script, and leaves the owner out: a ps that fails says nothing about the owner.
# macOS pids have five digits at most, and ps refuses a longer one
dead_owner() {
  local owner=$(cat $lock/pid 2>/dev/null || true) self=$$ listed
  [[ $owner == <-> ]] || return 1
  (( $#owner <= 5 )) || return 0
  listed=($(steady_ps -o pid= -p $self,$owner)) || return 1
  (( ${listed[(Ie)$self]} && ! ${listed[(Ie)$owner]} ))
}
if ! mkdir $lock 2>/dev/null; then
  dead_owner && mkdir $lock.takeover 2>/dev/null || busy
  trap 'rmdir $lock.takeover 2>/dev/null' EXIT  # ours now: never leave it behind
  trap 'exit 130' INT TERM
  taken=1
  if dead_owner; then rm -rf $lock && mkdir $lock 2>/dev/null && taken=0; fi
  rmdir $lock.takeover 2>/dev/null || true
  trap - EXIT INT TERM
  (( taken == 0 )) || busy
fi
echo $$ > $lock/pid
before=(${tmp%/}/instruments*.ktrace(N))
# Frees the lock and the temporary .ktrace files that xctrace left in $TMPDIR during this run.
cleaned=
cleanup() {
  local rc=${1:-$?}
  [[ -z $cleaned ]] || return 0
  cleaned=1
  kill ${watchdog:-} ${sampler:-} ${finder:-} ${wine_lines:-} ${notifier:-} ${closer:-} 2>/dev/null || true
  # stopped while it recorded every process: nothing else ends the recording and the program, each in the background.
  # KILL, as the server does: on INT xctrace would go on for a minute saving a trace that is thrown away
  if (( rc )) && [[ -n ${recorder:-} ]] && (( $#program )); then
    kill -KILL $recorder 2>/dev/null || true
    WINEPREFIX=$prefix $wine/bin/wineserver -k 2>/dev/null || true
    [[ -z $leader ]] || kill -KILL -- -$leader 2>/dev/null || true  # a Wine that had not started its server yet
  fi
  if (( rc )) && [[ -n $quick && -n ${leader:-} ]]; then
    [[ $wine == native ]] || WINEPREFIX=$prefix $wine/bin/wineserver -k 2>/dev/null || true
    stop_program
  fi
  rm -rf $lock ${pipe:-}
  for k in ${tmp%/}/instruments*.ktrace(N); do (( ${before[(Ie)$k]} )) || rm -rf $k; done
  # a failed recording leaves no partial files behind. One that was made and could not be read (.reread is there)
  # keeps its .trace and what reading it again needs, and loses only the half-written results
  if (( rc )) && [[ -f $out/$name.reread && -d $out/$name.trace ]]; then
    rm -f $out/$name.(json|tables.sqlite|tables.sqlite.part|frames.csv|frames.csv.gz|metal_memory.csv|metal_memory.csv.gz)(N)
    echo "kept: the recording is $name.trace in the runs folder; read it again with 'metal-gpu-trace reread $name', or delete it with perf_runs_delete" >&2
  elif (( rc )); then rm -rf $out/$name.*(N); fi
}
trap cleanup EXIT
# zsh skips the EXIT trap when a signal's trap exits from inside a function, as the waits below are
trap 'cleanup 143; exit 143' TERM
trap 'cleanup 130; exit 130' INT

[[ $wine == attach ]] || cd $workdir
exe=${1:t}
# xctrace launches the program as the leader of a process group of its own (so does its DTServiceHub): the finder
# looks for it by name among this script's descendants only and keeps its group in the lock, where the stops below and
# the server's cancel read it, so that they end the program and its children and no other process of that name
# the script's own group and the server's, which no stop may signal
mine=($(steady_ps -o pgid= -p $$)) || no_ps "the recorder cannot tell its own processes from the program's"
if [[ -n ${PERF_PARENT_PID:-} ]]; then mine+=($(steady_ps -o pgid= -p $PERF_PARENT_PID || true)); fi
if [[ $wine == native && -z $quick ]]; then  # a quick run starts its program itself and writes its group
  (
    own=$mine[1]
    while true; do
      group=$(ps -axo pid=,ppid=,pgid=,comm= | awk -v top=$$ -v own=$own -v exe=$exe '
        {pp[$1] = $2; pg[$1] = $3; c = $0; sub(/^ *[0-9]+ +[0-9]+ +[0-9]+ +/, "", c); n = split(c, part, "/"); name[$1] = part[n]}
        END {for (p in pp) if (name[p] == exe && pg[p] != own) for (q = pp[p]; q > 1; q = pp[q]) if (q == top) {print pg[p]; exit}}') || group=
      # written whole or not at all: a reader never sees an empty file
      [[ -n $group ]] && { echo $group > $lock/program.tmp && mv -f $lock/program.tmp $lock/program; break; }
      sleep 0.2
    done
  ) &
  finder=$!
fi
# stops the program's process group by program_group.py's rule, the server's too; never the script's or the server's group
stop_program() {
  local group=$(cat $lock/program 2>/dev/null) name=($exe)
  [[ $group == <2-> ]] && (( ! ${mine[(Ie)$group]} )) || return 0
  [[ -z $quick ]] || name=()  # the group is the one this script made: its leader may bear another name (a #! script is its shell)
  "$py" -I $here/program_group.py $group $name || echo "$exe may still be running: the step that stops it failed" >&2
}
# PERF_PARENT_PID is the server that started this recording: when it dies the recording and its program are stopped
if [[ -n ${PERF_PARENT_PID:-} ]]; then
  (
    while kill -0 $PERF_PARENT_PID 2>/dev/null; do sleep 1; done
    if [[ $wine == native ]]; then stop_program
    elif [[ $wine != attach ]]; then
      WINEPREFIX=$prefix $wine/bin/wineserver -k || true  # it fails while Wine starts, and `set -e` would end this watchdog
      [[ -z $quick ]] || stop_program
    fi
    pkill -TERM -P $$ -f 'xctrace|perf_report|quick_report' || true  # a quick run has none of them while its program runs
    kill -TERM $$
  ) &
  watchdog=$!
fi
zmodload zsh/datetime zsh/mathfunc  # EPOCHREALTIME and int(): .t0 stamps the wall clock
# the program's memory, disk reads and window, the GPU driver's counters and the memory pressure, once a second
# under Wine a quick run also needs the pids of the prefix's programs: a launcher ends, and the game it starts is in no group of ours
wine_pids=()
[[ -z $quick || $wine == (native|attach) ]] || wine_pids=(wine $prefix $lock/wine)
"$py" -I $here/sampler.py $out/$name $seconds $exe ${pid:-} $wine_pids &
sampler=$!
# PERF_ENV="NAME=VALUE ..." sets the program's variables (MULLION_DIAG=profile labels Mullion's encoders)
extra=()
for pair in ${=PERF_ENV:-}; do extra+=(--env $pair); done
# PERF_PREFIX="/usr/sbin/taskpolicy -b" runs the program under that command (an absolute path: xctrace needs one)
launcher=(${=PERF_PREFIX:-})
# PERF_INSTRUMENTS="Time Profiler;Metal GPU Counters" adds Instruments to the Metal System Trace template, in every mode
instruments=()
for instrument in ${(s:;:)PERF_INSTRUMENTS:-}; do instruments+=(--instrument $instrument); done
# with Metal validation on, the program's output (where the layers report) is kept in $name.validation.log for the summary
validate=0 dyld=0
for pair in ${=PERF_ENV:-}; do
  [[ $pair == (MTL_SHADER_VALIDATION|MTL_DEBUG_LAYER)=[^0]* ]] && validate=1
  [[ $pair == DYLD_* ]] && dyld=1
done
if (( validate && ! dyld )) && [[ $wine != attach ]]; then
  extra+=(--env MTL_SHADER_VALIDATION_REPORT_TO_STDERR=1 --target-stdout $out/$name.validation.log)
  launcher=(/bin/sh -c 'exec "$@" 2>&1' sh $launcher)
elif (( validate && dyld )); then
  # /bin/sh is protected by SIP and drops DYLD_* variables before the program starts
  echo "validation messages are not kept: a DYLD_ variable would not reach the program through the shell that collects them" >&2
elif (( ! dyld )) && [[ $wine != (attach|native) ]]; then
  # under Wine a crash leaves no macOS report: Wine says what it caught on the program's stderr (`wine: Unhandled ...`).
  # Only Wine's own lines reach $name.wine.log, for the summary's wine_crash, so a chatty program cannot fill the disk;
  # line-buffered, so stopping the filter loses no line it read (a validation run reads its .validation.log instead)
  # the pipe goes in the temporary folder: an exFAT or network runs folder holds none
  pipe=${tmp%/}/$name.stderr
  mkfifo $pipe
  # and the graphics DLLs Wine says it loaded (graphics_stack.py); the program's other DLLs are nobody's business
  grep -aiE --line-buffered 'wine: |:loaddll:[^ ]+ Loaded .*(d3d|dxgi|ddraw|vulkan|opengl32|winemetal|[.]exe)[^\\/]*"' < $pipe > $out/$name.wine.log &
  wine_lines=$!
  launcher=(/bin/sh -c 'exec "$@" 2>"$0"' $pipe $launcher)
fi
# xctrace has LaunchServices start the program, and LaunchServices can start another app registered under the same
# name instead (a Wine wrapper bundle named after an .exe did: the program never ran and the run had no GPU work).
# /bin/sh is no such app, and exec gives the program its pid, so the trace still follows the program. /bin/sh drops
# DYLD_* variables (SIP), so a run that sets one launches the program directly.
if (( ! dyld )) && [[ $wine != attach && ${launcher[1]:-} != /bin/sh ]]; then
  launcher=(/bin/sh -c 'exec "$@"' sh $launcher)
fi
# PERF_WATCH names the program's events file (METAL_TRACE_APP_EVENTS): xctrace keeps only its last PERF_WATCH_S
# seconds (a ring buffer; Metal frames keep about 5 s of it), and the first `watchdog` row stops it 1 s later, so the
# trace ends on the frames around what the program reported. SIGINT is how xctrace saves a recording cut short.
# With PERF_FOLLOW, `program` holds the command to start once xctrace records every process: it runs as the leader of a
# process group of its own, whose pids are kept for the report, and the recording ends when the leader does, as xctrace
# ends one it launched.
program=() leader= members=() recorder= ends=
# starts `program` and the words given: NAME=VALUE pairs, `--` and the command
start_program() {
  # zsh gives a job its own group only with a terminal; /usr/bin/env would drop DYLD_* variables (SIP)
  "$py" -I -c 'import os, sys
os.setpgid(0, 0)
cut = sys.argv.index("--")
os.environ.update(pair.split("=", 1) for pair in sys.argv[1:cut])
os.execv(sys.argv[cut + 1], sys.argv[cut + 1:])' "$program[@]" "$@" < /dev/null > ${program_out:-/dev/null} 2>/dev/null &
  leader=$!
  members=($leader)
}
follow_program() {
  if [[ -z $leader ]]; then
    [[ -s $lock/recording ]] || return 0
    start_program
    ends=$(( SECONDS + seconds - 2 ))
  fi
  members+=($(ps -axo pid=,pgid= | awk -v group=$leader '$2 == group {print $1}')) || true
  kill -0 $leader 2>/dev/null
}
xctrace_record() {
  if [[ -z ${PERF_WATCH:-} ]] && (( ! $#program )); then xcrun xctrace record "$@"; return; fi
  local window=()
  [[ -z ${PERF_WATCH:-} ]] || window=(--window ${PERF_WATCH_S:-30}s)
  xcrun xctrace record $window "$@" &
  recorder=$!
  while kill -0 $recorder 2>/dev/null; do
    # past its time limit xctrace is saving, and a SIGINT then could cost the recording: only wait for it
    if (( $#program )) && ! follow_program && (( SECONDS < ends )); then
      kill -INT $recorder 2>/dev/null
      break
    fi
    # app_events.WATCH_HEADER and WATCH_ROW: the summary reads the file by this same rule
    if [[ -n ${PERF_WATCH:-} && -f $PERF_WATCH ]] && head -n 1 $PERF_WATCH | grep -Eq $'^(\xef\xbb\xbf)?[[:space:]]*unix_ms[[:space:]]*,[[:space:]]*kind[[:space:]]*(,[[:space:]]*label[[:space:]]*)?$' &&
      grep -Eq '^[[:space:]]*[0-9]+([.][0-9]+)?[[:space:]]*,[[:space:]]*watchdog[[:space:]]*(,|$)' $PERF_WATCH 2>/dev/null; then
      sleep 1
      kill -INT $recorder 2>/dev/null
      break
    fi
    sleep 0.5
  done
  local rc=0
  wait $recorder || rc=$?
  recorder=  # its pid may be another program's from now on
  return $rc
}
# asks a native program to close once `seconds` have been recorded, and notes when: perf_report.py leaves out what came
# after. zselect waits without a `sleep` that would outlive this job
close_at_limit() {
  local group
  zmodload zsh/zselect
  while [[ ! -s $lock/recording ]]; do zselect -t 5 || true; done
  zselect -t $(( seconds * 100 )) || true
  # it ended by itself, and xctrace is saving. A program the finder does not know by its name (a #! script is its shell)
  # has no group here: it goes on until xctrace's own limit, and what it does from now on is left out all the same
  group=$(cat $lock/program 2>/dev/null) || group=
  [[ -z $group ]] || kill -0 -- -$group 2>/dev/null || return 0
  print $(( int(EPOCHREALTIME * 1000) )) > $out/$name.closing.tmp && mv -f $out/$name.closing.tmp $out/$name.closing
  kill $sampler 2>/dev/null || true
  stop_program
}
# the filter ends when the last Wine process closes the pipe; one that outlived wineserver -k gets 5 s
end_wine_lines() {
  [[ -n ${wine_lines:-} ]] || return 0
  for _ in {1..20}; do kill -0 $wine_lines 2>/dev/null || break; sleep 0.25; done
  kill $wine_lines 2>/dev/null || true
  rm -f $pipe
}
# whether the program still runs: the one started or, under Wine, another of its prefix
quick_runs() {
  local pid rc=1
  kill -0 $leader 2>/dev/null && rc=0
  for pid in $(cat $lock/wine 2>/dev/null); do
    members+=($pid)
    kill -0 $pid 2>/dev/null && rc=0
  done
  return $rc
}
wine_says=-all,+loaddll,+pid  # Wine names each DLL once, as it loads it, with its process, and nothing else
# the program alone, as the leader of a process group of its own; macOS keeps its frames, read once it has ended
record_quick() {
  local start left signal rc=0 left_at=$SECONDS last outlived=
  start=$EPOCHREALTIME last=$start
  if [[ $wine == native ]]; then start_program ${PERF_PREFIX:+${=PERF_PREFIX}} "$@"; else start_program; fi
  echo $leader > $lock/program.tmp && mv -f $lock/program.tmp $lock/program
  # the sampler takes a second or two to see the game that a launcher started before it ended: under Wine that is waited for
  while { quick_runs && { left_at=$SECONDS last=$EPOCHREALTIME; kill -0 $leader 2>/dev/null || outlived=1 } } || { [[ $wine != native ]] && (( SECONDS - left_at < 4 )) }; do
    left=$(( start + seconds - EPOCHREALTIME ))
    (( left > 0 )) || break
    sleep $(( left < 1 ? left : 1 ))
    members+=($(pgrep -g $leader)) || true  # a child may be the one that draws, and end before the program
    # the group is empty while a game it started goes on: its number may be another program's by the time of the stop
    kill -0 $leader 2>/dev/null || kill -0 -- -$leader 2>/dev/null || rm -f $lock/program
  done
  took=$(( EPOCHREALTIME - start ))
  if quick_runs; then
    ended="stopped at the time limit"
    [[ $wine == native ]] || WINEPREFIX=$prefix $wine/bin/wineserver -k || true
    stop_program
  else
    wait $leader || rc=$?
    signal=
    (( rc <= 128 || rc - 127 > $#signals )) || signal=$signals[rc-127]
    ended=${signal:+SIG$signal}
    ended=${ended:-exited (code $rc)}
    [[ $wine == native ]] || took=$(( last - start ))  # not the wait for a game that never came
    # nobody is told the exit code of a program that this script did not start
    [[ -z $outlived ]] || ended="ended by itself, after the program that started it $ended"
    [[ $wine == native ]] || WINEPREFIX=$prefix $wine/bin/wineserver -k || true
    stop_program  # children that outlived it
  fi
}
# a program perf_attach found is only watched: nothing here starts, signals or stops it
watch_quick() {
  local start=$EPOCHREALTIME left
  called=(--name "$(ps -c -o comm= -p $pid || echo $exe)")  # the executable's name, never its path or arguments
  members=($pid)
  while kill -0 $pid 2>/dev/null; do
    left=$(( start + seconds - EPOCHREALTIME ))
    (( left > 0 )) || break
    sleep $(( left < 1 ? left : 1 ))
  done
  took=$(( EPOCHREALTIME - start ))
  ended="still running when the recording ended"
  kill -0 $pid 2>/dev/null || ended="ended during the recording"
}
# the sampler creates its list once it knows what already runs: a program started before that would pass for an old one
if (( $#wine_pids )); then for _ in {1..50}; do [[ ! -e $lock/wine ]] || break; sleep 0.1; done; fi
print $(( int(EPOCHREALTIME * 1000) )) > $out/$name.t0
if [[ -n $quick && $wine == attach ]]; then
  watch_quick
elif [[ -n $quick ]]; then
  if [[ $wine == native ]]; then
    program=(${=PERF_ENV:-} --)
  else
    overrides="${WINEDLLOVERRIDES:+$WINEDLLOVERRIDES;}mscoree=;mshtml="
    program=(WINEPREFIX=$prefix WINEDEBUG=$wine_says "WINEDLLOVERRIDES=$overrides" ${=PERF_ENV:-} -- $launcher $wine/bin/wine "$@")
  fi
  record_quick "$@"
  end_wine_lines
elif [[ $wine == attach ]]; then
  xctrace_record --template "Metal System Trace" --time-limit ${seconds}s --output $out/$name.trace \
    $instruments --attach $pid || true
elif [[ $wine == native && -n ${PERF_WATCH:-} ]]; then
  xctrace_record --template "Metal System Trace" --time-limit ${seconds}s --output $out/$name.trace \
    $extra $instruments --launch -- $launcher "$@" || true
  stop_program
elif [[ $wine == native ]]; then
  # at its time limit xctrace kills the program it launched without asking it to close, and what it was saving is lost:
  # the program is asked here, and xctrace ends the recording when it exits. Its own limit is for one that would not stop
  # xctrace starts it with SIGTERM ignored, which exec hands on; zsh can undo that and /bin/sh cannot
  (( dyld )) || launcher=(/bin/zsh -fc 'trap - TERM; exec "$@"' zsh $launcher)
  notifyutil -1 metal-gpu-trace.$$ > $lock/recording &
  notifier=$!
  close_at_limit &
  closer=$!
  xctrace_record --template "Metal System Trace" --time-limit $(( seconds + 5 ))s --output $out/$name.trace \
    --notify-tracing-started metal-gpu-trace.$$ $extra $instruments --launch -- $launcher "$@" || true
  # once it has asked, it is stopping the program's children too
  if [[ -e $out/$name.closing ]]; then wait $closer || true; else kill $closer 2>/dev/null || true; fi
  kill $notifier 2>/dev/null || true
  stop_program
elif [[ -n ${PERF_FOLLOW:-} ]]; then
  # a Wine built for arm64 hands a 32-bit program to a process of its own (start.exe), and xctrace gives a launched
  # program's Metal tables for the launched process only: every process is recorded and the report reads the program's
  overrides="${WINEDLLOVERRIDES:+$WINEDLLOVERRIDES;}mscoree=;mshtml="
  (( validate && ! dyld )) && program_out=$out/$name.validation.log
  program=(WINEPREFIX=$prefix WINEDEBUG=$wine_says "WINEDLLOVERRIDES=$overrides" ${=PERF_ENV:-})
  if (( validate && ! dyld )); then program+=(MTL_SHADER_VALIDATION_REPORT_TO_STDERR=1); fi
  program+=(-- $launcher $wine/bin/wine "$@")
  # the message comes when the recording has started: the program's first frames are in it
  notifyutil -1 metal-gpu-trace.$$ > $lock/recording &
  notifier=$!
  xctrace_record --template "Metal System Trace" --time-limit ${seconds}s --output $out/$name.trace --no-prompt \
    --notify-tracing-started metal-gpu-trace.$$ $instruments --all-processes || true
  WINEPREFIX=$prefix $wine/bin/wineserver -k || true
  end_wine_lines
else
  # the caller's overrides (a Mullion built for system32 needs d3d12,...=n) come before Wine's own
  overrides="${WINEDLLOVERRIDES:+$WINEDLLOVERRIDES;}mscoree=;mshtml="
  xctrace_record --template "Metal System Trace" --time-limit ${seconds}s --output $out/$name.trace \
    --env WINEPREFIX=$prefix --env WINEDEBUG=$wine_says --env "WINEDLLOVERRIDES=$overrides" $extra $instruments \
    --launch -- $launcher $wine/bin/wine "$@" || true
  # the program outlives the recording; stop what is left of its Wine
  WINEPREFIX=$prefix $wine/bin/wineserver -k || true
  end_wine_lines
fi
kill $sampler ${finder:-} 2>/dev/null || true
if [[ -n $quick ]]; then
  if [[ $wine == native ]]; then called=(--name $exe "--arguments=${*:2}")
  elif [[ $wine != attach ]]; then called=(--name wine "--arguments=$*")  # as an Instruments run names it
  fi
  # what macOS hands over names every program that drew: inside the lock it goes with it, also when this is killed
  TMPDIR=$lock PERF_WINE_DIR=$wine PERF_WINE_PREFIX=$prefix "$py" -I $here/quick_report.py $out/$name --pids ${(j:,:)${(u)members}} $called --duration $took "--ended=$ended"
  rm -f $out/$name.wine.log $out/$name.modules.txt
  if [[ ${KEEP_RUNS:-} == <1-> ]]; then zsh $here/prune_runs.sh $out $KEEP_RUNS; fi
  exit 0
fi
[ -d $out/$name.trace ] || { echo "no recording at $out/$name.trace" >&2; exit 1; }

report=(--label $name --out $out)
[[ ${PERF_MEMORY:-1} == 0 ]] && report+=(--no-memory)
[[ ${PERF_TABLES:-1} == 0 ]] && report+=(--no-tables)
(( $#program )) && report+=(--pids=${(j:,:)${(u)members}} "--arguments=$*")
# what `metal-gpu-trace reread` needs if this does not end: there is nothing to read of a program that never started
if (( ! $#program || $#members )); then
  keep=0; [[ ${KEEP_TRACE:-0} != 1 ]] || keep=1
  dlls=; for pair in ${=PERF_ENV:-}; do [[ $pair != WINEDLLPATH=* ]] || dlls=${pair#*=}; done
  print -rNC1 -- $wine $prefix $keep "${PERF_INSTRUMENTS:-}" "$dlls" ${report[5,-1]} > $out/$name.reread
fi
PERF_WINE_DIR=$wine PERF_WINE_PREFIX=$prefix "$py" -I $here/perf_report.py $out/$name.trace $report
rm -f $out/$name.reread $out/$name.validation.log $out/$name.wine.log $out/$name.modules.txt $out/$name.closing
# the .trace goes once its numbers are in the .json and its tables in the .tables.sqlite (perf_report writes both above);
# KEEP_TRACE=1 keeps it for Instruments and for trace_tables, trace_count and trace_query on the raw export
[[ ${KEEP_TRACE:-0} == 1 ]] || rm -rf $out/$name.trace
if [[ ${KEEP_RUNS:-} == <1-> ]]; then zsh $here/prune_runs.sh $out $KEEP_RUNS; fi
