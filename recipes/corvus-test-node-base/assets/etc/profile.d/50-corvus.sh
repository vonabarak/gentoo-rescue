if [ -d /opt/corvus/bin ]; then
  case ":$PATH:" in
    *:/opt/corvus/bin:*) ;;
    *) PATH="/opt/corvus/bin:$PATH" ;;
  esac
  export PATH CORVUS_HOST=127.0.0.1 CORVUS_PORT=9876
fi
alias crv='/opt/corvus/bin/crv'
alias crv-log='journalctl -u corvus -f --since "5 min ago"'
alias crv-status='systemctl status --no-pager corvus'
alias crv-psql='psql -U corvus corvus'
alias crv-procs='pgrep -af "[c]orvus|[q]emu-system|[v]irtiofsd|[d]nsmasq" | sort'
if [ -x /opt/corvus/bin/crv ]; then
  eval "$(/opt/corvus/bin/crv completion bash 2>/dev/null)"
fi
