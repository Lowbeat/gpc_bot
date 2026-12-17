#!/bin/sh
set -eu

# Headless Chromium is easy for anti-bot systems to identify. On Linux servers
# we start a headed Chromium on a virtual X display instead.
case "${PLAYWRIGHT_HEADLESS:-false}" in
    true|TRUE|True|1|yes|YES|on|ON)
        exec "$@"
        ;;
esac

DISPLAY_NUM="${XVFB_DISPLAY:-99}"
# A crashed container can leave stale lock/socket files in /tmp.
rm -f "/tmp/.X${DISPLAY_NUM}-lock" "/tmp/.X11-unix/X${DISPLAY_NUM}"
mkdir -p /tmp/.X11-unix

Xvfb ":${DISPLAY_NUM}" -screen 0 1440x900x24 -nolisten tcp -ac >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!
export DISPLAY=":${DISPLAY_NUM}"

# Wait until Xvfb has created its unix socket (normally well under a second).
i=0
while [ "$i" -lt 50 ]; do
    if [ -S "/tmp/.X11-unix/X${DISPLAY_NUM}" ]; then
        break
    fi
    if ! kill -0 "$XVFB_PID" 2>/dev/null; then
        echo "Xvfb exited before it was ready:" >&2
        cat /tmp/xvfb.log >&2 || true
        exit 1
    fi
    i=$((i + 1))
    sleep 0.1
done

if [ ! -S "/tmp/.X11-unix/X${DISPLAY_NUM}" ]; then
    echo "Xvfb did not become ready:" >&2
    cat /tmp/xvfb.log >&2 || true
    exit 1
fi

exec "$@"
