# SSM — 服务管理
# make <服务>        前台运行（日志直出，在 tmux 窗口里跑）
# make ps / logs     查看进程 / 日志

.PHONY: broker api orchestrator pwa tunnel \
        ps logs rotate-logs trace trace-task errors tmux-windows

SSM_DIR     := $(CURDIR)
export ID
LOG_DIR     := $(SSM_DIR)/logs
BROKER_CONF := $(LOG_DIR)/mosquitto.conf
TUNNEL_CMD  := env HTTP_PROXY="" HTTPS_PROXY="" http_proxy="" https_proxy="" \
                   cloudflared tunnel run ssm

# ── Broker ──────────────────────────────────────────────────
broker:
	@mkdir -p $(LOG_DIR)/broker
	@pkill -f "[m]osquitto" || true
	@sleep 1
	@SSM_DIR=$(SSM_DIR) envsubst < infra/broker/mosquitto.conf.tmpl > $(BROKER_CONF)
	@echo "Broker starting in foreground: internal/device TCP :1883"
	mosquitto -c $(BROKER_CONF)

# ── API ──────────────────────────────────────────────────────
api:
	@mkdir -p $(LOG_DIR)
	@pkill -TERM -f "[u]vicorn cloud.api.main" || true
	@for i in $$(seq 1 15); do \
		pgrep -f "[u]vicorn cloud.api.main" >/dev/null || break; \
		sleep 1; \
	done
	@if pgrep -f "[u]vicorn cloud.api.main" >/dev/null; then \
		echo "API 进程未在 15 秒内退出，请检查旧进程"; exit 1; \
	fi
	uv run uvicorn cloud.api.main:app --host 127.0.0.1 --port 8082 --reload --reload-dir cloud --reload-include 'cloud/.env' --timeout-graceful-shutdown 2 2>&1 | (trap '' INT; exec tee $(LOG_DIR)/api.log)

# ── Orchestrator ─────────────────────────────────────────────
orchestrator:
	@while true; do \
		PYTHONPATH=$(SSM_DIR) uv run python -u cloud/orchestrator/main.py --reload; \
		if [ $$? -eq 75 ]; then continue; fi; \
		echo "[`date '+%Y-%m-%d %H:%M:%S'`] Orchestrator 退出，3 秒后自动重启... (Ctrl+C 停止)"; \
		sleep 3; \
	done

# ── PWA ──────────────────────────────────────────────────────
pwa:
	uv run python app/serve.py

# ── Cloudflare Tunnel ────────────────────────────────────────
tunnel:
	$(TUNNEL_CMD)

# ── 工具 ─────────────────────────────────────────────────────
ps:
	@pgrep -a -f "mosquitto|uvicorn|app/serve\.py|cloudflared|orchestrator/main\.py" || echo "(none)"

logs:
	@echo "=== Latest session ==="
	@uv run python scripts/trace_task.py --latest || true
	@echo "=== Recent agent errors ==="
	@uv run python scripts/trace_task.py --errors --limit 8 || true

rotate-logs:
	@mkdir -p $(LOG_DIR)
	@SSM_DIR='$(SSM_DIR)' SSM_LOG_USER="$$(id -un)" SSM_LOG_GROUP="$$(id -gn)" \
		envsubst < infra/logrotate/ssm.conf.tmpl > $(LOG_DIR)/logrotate.conf
	@logrotate -s $(LOG_DIR)/.logrotate.state $(LOG_DIR)/logrotate.conf

trace-task:
	@uv run python scripts/trace_task.py $(if $(strip $(ID)$(AGENT_ID)$(RUN_ID)$(TASK_ID)),,--latest) $(if $(ID),"$(ID)",) $(if $(AGENT_ID),--agent-id "$(AGENT_ID)",) $(if $(RUN_ID),--run-id "$(RUN_ID)",) $(if $(TASK_ID),--task-id "$(TASK_ID)",) $(if $(filter 1 true yes,$(JSON)),--json,) $(if $(filter 1 true yes,$(FOLLOW)),--follow,)

errors:
	@uv run python scripts/trace_task.py --errors --follow

tmux-windows:
	@bash scripts/tmux_views.sh "$${ID:-latest}"

trace:
	@uv run python scripts/trace_mqtt.py
