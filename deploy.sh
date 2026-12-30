#!/bin/bash
set -e

DEPLOY_SCRIPT="$(readlink -f "$0")"
PROJECT_DIR="$(dirname "$DEPLOY_SCRIPT")"
DEPLOY_LOCK_FILE="${DEPLOY_LOCK_FILE:-/tmp/lmonitor-deploy.lock}"
cd "$PROJECT_DIR"

if [ "${LMONITOR_DEPLOY_REEXEC:-0}" = "1" ]; then
    { : >&9; } 2>/dev/null || {
        echo "部署脚本自更新后未继承部署锁"
        exit 1
    }
else
    exec 9>"$DEPLOY_LOCK_FILE"
    flock -n 9 || { echo "另一个部署正在运行"; exit 1; }
fi

kill_processes() {
    local pattern="$1"
    local sig="${2:-INT}"
    local pids
    pids="$(pgrep -f "$pattern" || true)"
    if [ -n "$pids" ]; then
        kill "-$sig" $pids 2>/dev/null || true
        sleep 3
        pids="$(pgrep -f "$pattern" || true)"
        if [ -n "$pids" ]; then
            kill -KILL $pids 2>/dev/null || true
        fi
    fi
}

stop_web_processes() {
    screen -S lmweb -X quit 2>/dev/null || true
    local g_pids r_pids
    g_pids="$(pgrep -f 'gunicorn.*LMonitor\.wsgi:application' || true)"
    r_pids="$(pgrep -f 'manage\.py runserver 0\.0\.0\.0:18000' || true)"
    [ -n "$g_pids" ] && kill -TERM $g_pids 2>/dev/null || true
    [ -n "$r_pids" ] && kill -INT $r_pids 2>/dev/null || true

    local i
    for i in $(seq 1 16); do
        g_pids="$(pgrep -f 'gunicorn.*LMonitor\.wsgi:application' || true)"
        r_pids="$(pgrep -f 'manage\.py runserver 0\.0\.0\.0:18000' || true)"
        if [ -z "$g_pids" ] && [ -z "$r_pids" ]; then
            break
        fi
        sleep 0.5
    done

    g_pids="$(pgrep -f 'gunicorn.*LMonitor\.wsgi:application' || true)"
    r_pids="$(pgrep -f 'manage\.py runserver 0\.0\.0\.0:18000' || true)"
    [ -n "$g_pids" ] && kill -KILL $g_pids 2>/dev/null || true
    [ -n "$r_pids" ] && kill -KILL $r_pids 2>/dev/null || true

    if command -v ss >/dev/null 2>&1; then
        for i in $(seq 1 10); do
            if ! ss -tln 2>/dev/null | grep -q ':18000\b'; then
                break
            fi
            sleep 0.3
        done
    else
        sleep 1
    fi
}

gunicorn_master_pid() {
    local raw_pids pid comm py_pids="" ppid masters="" count=0
    raw_pids="$(pgrep -f 'gunicorn.*LMonitor\.wsgi:application' | tr '\n' ' ' || true)"
    [ -n "${raw_pids// /}" ] || return 1
    for pid in $raw_pids; do
        comm="$(ps -o comm= -p "$pid" 2>/dev/null | tr -d ' \r\n' || true)"
        case "$comm" in
            python*|gunicorn*) py_pids="$py_pids $pid" ;;
        esac
    done
    [ -n "${py_pids// /}" ] || return 1
    for pid in $py_pids; do
        ppid="$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' \r\n' || true)"
        case " $py_pids " in
            *" $ppid "*) ;;
            *)
                masters="$masters $pid"
                count=$((count + 1))
                ;;
        esac
    done
    [ "$count" -eq 1 ] || return 1
    echo "${masters# }"
}

gunicorn_worker_pids() {
    local master_pid="$1" raw_pids pid comm workers=""
    raw_pids="$(pgrep -P "$master_pid" | tr '\n' ' ' || true)"
    for pid in $raw_pids; do
        comm="$(ps -o comm= -p "$pid" 2>/dev/null | tr -d ' \r\n' || true)"
        case "$comm" in
            python*|gunicorn*) workers="$workers $pid" ;;
        esac
    done
    echo "${workers# }"
}

reload_gunicorn_in_place() {
    [ "${DEPLOY_STOP_BEFORE_MIGRATE:-0}" != "1" ] || return 1
    [ "${DEPLOY_FORCE_WEB_RESTART:-0}" != "1" ] || return 1
    screen -list 2>/dev/null | grep -q '\.lmweb' || return 1

    local master_pid old_workers cur_workers pid new_count old_alive i listen_info
    master_pid="$(gunicorn_master_pid)" || return 1
    if command -v ss >/dev/null 2>&1; then
        listen_info="$(ss -tlnp 2>/dev/null | grep ':18000\b' || true)"
        [ -n "$listen_info" ] || return 1
        if echo "$listen_info" | grep -q 'pid='; then
            echo "$listen_info" | grep -Eq "pid=${master_pid}([^0-9]|$)" || return 1
        fi
    fi

    old_workers="$(gunicorn_worker_pids "$master_pid")"
    echo "平滑重载 lmweb Gunicorn (master PID=${master_pid}, HUP 零停机切换)"
    kill -HUP "$master_pid" 2>/dev/null || return 1

    for i in $(seq 1 30); do
        if ! kill -0 "$master_pid" 2>/dev/null; then
            echo "警告: Gunicorn master 在平滑重载期间退出，回退冷启动"
            return 1
        fi
        cur_workers="$(gunicorn_worker_pids "$master_pid")"
        new_count=0
        old_alive=0
        for pid in $cur_workers; do
            case " $old_workers " in
                *" $pid "*) old_alive=$((old_alive + 1)) ;;
                *) new_count=$((new_count + 1)) ;;
            esac
        done
        if [ "$new_count" -ge 1 ] && [ "$old_alive" -eq 0 ] && curl -fsS http://127.0.0.1:18000/ >/dev/null; then
            echo "lmweb Gunicorn 平滑重载完成 (master=${master_pid}, 新 worker=${new_count})"
            return 0
        fi
        sleep 1
    done

    if kill -0 "$master_pid" 2>/dev/null && [ "${new_count:-0}" -ge 1 ] && curl -fsS http://127.0.0.1:18000/ >/dev/null; then
        echo "lmweb Gunicorn 新 worker 已接管流量 (新=${new_count}, 排空中旧=${old_alive:-0})"
        return 0
    fi
    echo "警告: lmweb Gunicorn 平滑重载超时，回退冷启动"
    return 1
}

PYTHON_BIN="${PYTHON_BIN:-python3}"
if [ -x .venv/bin/python ]; then
    PYTHON_BIN=".venv/bin/python"
fi

echo "=== 1. Git pull ==="
DEPLOY_HASH_BEFORE="$(sha256sum "$DEPLOY_SCRIPT" | cut -d' ' -f1)"
GUNICORN_CONF_HASH_BEFORE="$(sha256sum "$PROJECT_DIR/gunicorn.conf.py" 2>/dev/null | cut -d' ' -f1 || true)"
GIT_MERGE_AUTOEDIT=no git pull origin master
DEPLOY_HASH_AFTER="$(sha256sum "$DEPLOY_SCRIPT" | cut -d' ' -f1)"
GUNICORN_CONF_HASH_AFTER="$(sha256sum "$PROJECT_DIR/gunicorn.conf.py" 2>/dev/null | cut -d' ' -f1 || true)"
if [ "$GUNICORN_CONF_HASH_BEFORE" != "$GUNICORN_CONF_HASH_AFTER" ]; then
    export DEPLOY_FORCE_WEB_RESTART=1
fi

if [ "$DEPLOY_HASH_BEFORE" != "$DEPLOY_HASH_AFTER" ]; then
    if [ "${LMONITOR_DEPLOY_REEXEC:-0}" = "1" ]; then
        echo "部署脚本在自更新重启后再次变化，停止以避免循环"
        exit 1
    fi
    echo "deploy.sh 已更新，保持部署锁并切换到新脚本"
    export LMONITOR_DEPLOY_REEXEC=1
    exec "$DEPLOY_SCRIPT" "$@"
fi

# Opt-in maintenance cutover for schema changes incompatible with old consumers.
# Keep the complete deployment entry point; never require live jobs to reach zero.
if [ "${DEPLOY_STOP_BEFORE_MIGRATE:-0}" = "1" ]; then
    echo "=== Schema maintenance: stop old consumers before migrate ==="
    for session in lmweb lmback lmsimc; do
        screen -S "$session" -X quit 2>/dev/null || true
    done
    stop_web_processes
    kill_processes 'LMonitorCoreBackend'
    kill_processes 'manage.py simc_worker'
fi

echo "=== 2. Migrate and reconcile central item catalog ==="

"$PYTHON_BIN" manage.py migrate --no-input
"$PYTHON_BIN" manage.py install_talent_db2_assets --version-key retail
"$PYTHON_BIN" manage.py backfill_journal_item_catalog

echo "=== 3. Collectstatic ==="
"$PYTHON_BIN" manage.py clear_collected_report_copies
"$PYTHON_BIN" manage.py collectstatic --no-input --ignore='simc_results/*'

echo "=== 4. 重启 lmweb ==="
WEB_MODE="${LMWEB_SERVER:-gunicorn}"
if [ "$WEB_MODE" = "gunicorn" ] && [ -f "$PROJECT_DIR/gunicorn.conf.py" ] && "$PYTHON_BIN" -m gunicorn --version >/dev/null 2>&1; then
    if ! reload_gunicorn_in_place; then
        stop_web_processes
        echo "启动 lmweb (gunicorn: $PROJECT_DIR/gunicorn.conf.py)"
        screen -dmS lmweb bash -lc "cd '$PROJECT_DIR' && exec '$PYTHON_BIN' -m gunicorn -c '$PROJECT_DIR/gunicorn.conf.py' LMonitor.wsgi:application"
    fi
else
    if [ "$WEB_MODE" = "gunicorn" ]; then
        echo "警告: 未检测到可用 gunicorn，回退使用 Django runserver"
        WEB_MODE="runserver"
    fi
    stop_web_processes
    screen -dmS lmweb bash -lc "cd '$PROJECT_DIR' && exec '$PYTHON_BIN' manage.py runserver 0.0.0.0:18000 --noreload"
fi

echo "=== 5. 重启 lmback ==="
screen -S lmback -X quit 2>/dev/null || true
kill_processes 'LMonitorCoreBackend'
sleep 2
screen -dmS lmback bash -lc "cd '$PROJECT_DIR' && ./start.sh '$PYTHON_BIN' '$PROJECT_DIR/manage.py' LMonitorCoreBackend"

echo "=== 6. 重启 lmsimc ==="
screen -S lmsimc -X quit 2>/dev/null || true
kill_processes 'manage.py simc_worker'
sleep 2
screen -dmS lmsimc bash -lc "cd '$PROJECT_DIR' && $PYTHON_BIN manage.py simc_worker"

"$PYTHON_BIN" manage.py recover_interrupted_simc_update

echo "=== 7. 检查服务状态 ==="
for session in lmweb lmback lmsimc; do
    screen -list | grep -q "\.${session}" || {
        echo "screen 会话 ${session} 启动失败"
        exit 1
    }
done

web_ready=0
for _ in $(seq 1 20); do
    if curl -fsS http://127.0.0.1:18000/ >/dev/null; then
        web_ready=1
        break
    fi
    sleep 1
done
[ "$web_ready" = "1" ] || { echo "lmweb HTTP 健康检查失败"; exit 1; }
if [ "$WEB_MODE" = "gunicorn" ]; then
    g_count="$(pgrep -fc 'gunicorn.*LMonitor\.wsgi:application' || echo 0)"
    echo "lmweb Gunicorn 进程数: ${g_count}"
    [ "$g_count" -ge 2 ] || { echo "lmweb Gunicorn worker 数量异常 (${g_count})"; exit 1; }
fi
screen -list | grep -E '\.(lmweb|lmback|lmsimc)'

echo "=== 部署完成 ==="
