#!/bin/sh
# claude-16gb installer: copies three tools to ~/.local/bin and starts ram-watch as a
# systemd user service.
#   ./install.sh               install and start ram-watch
#   ./install.sh --no-start    install files only (no systemctl calls)
#   ./install.sh --uninstall   stop ram-watch and remove everything this script added
set -eu
cd "$(dirname "$0")"
BIN="${PREFIX:-$HOME/.local}/bin"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$UNIT_DIR/ram-watch.service"
mode="${1:-}"

if [ "$mode" = --uninstall ]; then
  systemctl --user disable --now ram-watch.service 2>/dev/null || true
  rm -f "$BIN/ram-watch" "$BIN/mcp-lazy" "$BIN/capped" "$UNIT"
  systemctl --user daemon-reload 2>/dev/null || true
  echo "Removed. Logs stay in ~/.local/state/ram-watch and the MCP cache in ~/.cache/mcp-lazy."
  exit 0
fi

[ "$(uname -s)" = Linux ] || { echo "claude-16gb needs Linux (it reads /proc and uses systemd)."; exit 1; }
command -v python3 >/dev/null || { echo "python3 not found."; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || { echo "Needs Python 3.8 or newer."; exit 1; }
[ -f /sys/fs/cgroup/cgroup.controllers ] || echo "Warning: cgroup v2 not found; capped will not limit memory."
command -v systemd-run >/dev/null || echo "Warning: systemd-run not found; capped will not work."

mkdir -p "$BIN" "$UNIT_DIR"
install -m 755 ram-watch/ram_watch.py "$BIN/ram-watch"
install -m 755 bin/mcp-lazy "$BIN/mcp-lazy"
install -m 755 bin/capped "$BIN/capped"
sed "s|@BIN@|$BIN|" ram-watch/ram-watch.service > "$UNIT"
echo "Installed ram-watch, mcp-lazy and capped to $BIN"

if [ "$mode" = --no-start ]; then
  echo "Not started. Run: systemctl --user daemon-reload && systemctl --user enable --now ram-watch"
  exit 0
fi
systemctl --user daemon-reload
systemctl --user enable --now ram-watch.service
echo
"$BIN/ram-watch" status | head -3
echo
case ":$PATH:" in *":$BIN:"*) ;; *) echo "Add $BIN to your PATH to use mcp-lazy and capped by name.";; esac
echo "Next: wrap your MCP servers, e.g.  claude mcp add dart -- mcp-lazy dart mcp-server"
