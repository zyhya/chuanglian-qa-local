#!/bin/zsh
set -eu
cd "${0:A:h}"

# macOS names Ethernet and Wi-Fi interfaces en0, en1, etc.
lan_ip=$(/sbin/ifconfig -a | /usr/bin/awk '
    /^[^[:space:]]/ { physical = ($1 ~ /^en[0-9]+:$/) }
    physical && $1 == "inet" && $2 !~ /^169\.254\./ { print $2; exit }
')
port=5186
local_url="http://127.0.0.1:$port"

platform_is_up() {
    /usr/bin/curl --noproxy '*' -fs --max-time 2 "$1/" |
        /usr/bin/grep -Fq '<title>创联教育自动化测试平台</title>'
}

if platform_is_up "$local_url"; then
    print "平台已在运行，本机访问 $local_url/#team/home"
    if [[ -n "$lan_ip" ]] && platform_is_up "http://$lan_ip:$port"; then
        print "局域网访问 http://$lan_ip:$port/#team/home"
    elif [[ -n "$lan_ip" ]]; then
        print "当前服务仅确认本机可用。要使用当前局域网地址，请先在原服务窗口按 Ctrl+C，再双击本文件。"
    fi
    exit 0
fi

if [[ ! -x .venv/bin/python ]]; then
    print -u2 "缺少 Python 虚拟环境。请按项目 README.md 的「正式发布」步骤初始化。"
    exit 1
fi

bundled_codex="/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
if [[ -z "${CHUANGLIAN_CODEX_BIN:-}" && -x "$bundled_codex" ]] && ! command -v codex >/dev/null; then
    export CHUANGLIAN_CODEX_BIN="$bundled_codex"
fi

export CHUANGLIAN_STAGE_REVIEW_MODEL=gpt-6.2-sol
export CHUANGLIAN_STAGE_REVIEW_EFFORT=medium

print "正在启动创联教育自动化测试平台。保留此终端窗口，按 Ctrl+C 可停止服务。"
print "本机访问 $local_url/#team/home"
if [[ -n "$lan_ip" ]]; then
    print "局域网访问 http://$lan_ip:$port/#team/home"
    service=(.venv/bin/python tools/release.py serve --lan-ip "$lan_ip")
else
    print "未检测到有局域网 IPv4 地址的网卡，使用本机模式。"
    service=(.venv/bin/python tools/release.py serve)
fi

if [[ ${TERM_PROGRAM:-} != Apple_Terminal || ! -t 0 ]]; then
    exec "${service[@]}"
fi
terminal_tty=$(/usr/bin/tty)
trap ':' INT
exit_code=0
"${service[@]}" || exit_code=$?
case $exit_code in
    0|130|143)
        stop_marker="平台服务已停止（启动会话 $$）"
        print "$stop_marker"
        /usr/bin/nohup /usr/bin/osascript -l JavaScript backend/assets/close-service-window.js "$terminal_tty" "$stop_marker" </dev/null >/dev/null 2>&1 &!
        ;;
esac
exit "$exit_code"
