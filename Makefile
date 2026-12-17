# Entry points of the lab. Settings live in .env; "make help" lists the targets.
.PHONY: help env poc benign config up down ps logs trigger capture-start capture-stop capture-status \
        analyze sim ids-test ids-local correlate inspect test wine-prepare wine-run clean

PY ?= python3
PACK ?= resourcepack/www/resource-pack.zip
PCAP ?= $(shell ls -t captures/*.pcap 2>/dev/null | head -n 1)
EVE ?= suricata/log/eve.json
REPLAY ?= captures/sim-delivery.pcap
WINE_ROOT ?= $(HOME)/.cache/ncs_minacraft_rce
XVFB = xvfb-run -a -s "-screen 0 1920x1080x24 +extension GLX +render"
# Configuration for the Suricata package of the host: same file, paths that point into this checkout.
LOCALCFG = build/suricata-local.yaml
LOCALLOG = build/suricata-local

help:
	@printf '%s\n' \
	  'env            create .env from .env.example' \
	  'poc            stage the upstream PoC pack (a working exploit; isolated lab only)' \
	  'benign         build the benign twin pack instead' \
	  'config         render minecraft/server.properties from .env and the staged pack' \
	  'up             build and start the lab (needs EULA=TRUE in .env)' \
	  'down           stop the lab' \
	  'ps, logs      state of the lab, server output' \
	  'trigger        send the actionbar sequence over RCON (ARGS="--phases F" for options)' \
	  'capture-start  start tcpdump on IDS_IFACE' \
	  'capture-stop   stop the capture      capture-status: is one running' \
	  'analyze        analyse a capture (PCAP=path, default: newest in captures/)' \
	  'sim            write simulated captures to captures/' \
	  'ids-test       validate the rules by replaying a simulated capture through the sensor container' \
	  'ids-local      the same with the Suricata package of the host, without Docker (REPLAY=path)' \
	  'correlate      raise incidents from the sensor log (EVE=path)' \
	  'inspect        statically inspect the staged pack' \
	  'test           run the unit tests' \
	  'wine-prepare   download the files of the Windows client for the single-host lab (about 0.8 GB)' \
	  'wine-run       run the chain on one host: client under Wine, server and pack host locally' \
	  '               (ARGS="--record demo.mp4 --shots"; PACK=path)' \
	  'clean          remove generated configuration files (captures and logs are kept)'

env:
	test -f .env || cp .env.example .env
	@echo "edit .env: at least HOST_IP, IDS_IFACE and EULA"

poc:
	$(PY) tools/fetch_poc.py --yes
	$(MAKE) config

benign:
	$(PY) tools/build_benign_pack.py
	$(MAKE) config

config:
	$(PY) tools/configure_lab.py

up: config
	docker compose up -d --build

down:
	docker compose down

ps:
	docker compose ps

logs:
	docker compose logs -f minecraft resourcepack

trigger:
	$(PY) tools/trigger.py --env-file .env --log captures/trigger.log $(ARGS)

capture-start:
	tools/capture.sh start

capture-stop:
	tools/capture.sh stop

capture-status:
	tools/capture.sh status

analyze:
	$(if $(PCAP),,$(error no pcap in captures/))
	$(PY) tools/analyze_pcap.py $(PCAP)

sim:
	$(PY) tools/simulate_delivery.py --out captures/sim-delivery.pcap
	$(PY) tools/simulate_delivery.py --out captures/sim-online-mode.pcap --faces 16 --online-mode

ids-test: sim
	docker compose build suricata
	docker compose run --rm suricata -T
	docker compose run --rm suricata -r /captures/sim-delivery.pcap -l /var/log/suricata/sim
	$(MAKE) correlate EVE=suricata/log/sim/eve.json

# The Alpine package keeps classification.config, reference.config and threshold.config readable by root only: copies go to build/.
build/classification.config build/reference.config build/threshold.config:
	mkdir -p build
	if [ -r /etc/suricata/$(notdir $@) ]; then cp /etc/suricata/$(notdir $@) $@; else sudo cat /etc/suricata/$(notdir $@) > $@; fi

$(LOCALCFG): suricata/suricata.yaml suricata/rules/ncs-minecraft.rules build/classification.config build/reference.config build/threshold.config
	sed -e 's|^\(default-rule-path:\).*|\1 $(CURDIR)/suricata/rules/|' \
	    -e 's|^\(classification-file:\).*|\1 $(CURDIR)/build/classification.config|' \
	    -e 's|^\(reference-config-file:\).*|\1 $(CURDIR)/build/reference.config|' $< > $@
	grep -q '^threshold-file:' $@ || echo 'threshold-file: $(CURDIR)/build/threshold.config' >> $@

ids-local: sim $(LOCALCFG)
	rm -rf $(LOCALLOG)          # eve.json is appended to an existing file: start from an empty directory
	mkdir -p $(LOCALLOG)
	suricata -T -c $(LOCALCFG) -l $(LOCALLOG) -k none
	suricata -r $(REPLAY) -c $(LOCALCFG) -l $(LOCALLOG) -k none
	$(MAKE) correlate EVE=$(LOCALLOG)/eve.json

# The tool exits with 1 for an incident and for an error; only a reported incident is not a failure here.
correlate:
	@out="$$($(PY) tools/correlate_alerts.py $(EVE) 2>&1)"; status=$$?; printf '%s\n' "$$out"; \
	if [ "$$status" -eq 1 ] && printf '%s\n' "$$out" | grep -q '^INCIDENT'; then echo "exit code 1: incident found"; exit 0; fi; \
	exit $$status

inspect:
	$(PY) tools/inspect_pack.py $(PACK)

test:
	$(PY) -m unittest discover -s tests

wine-prepare:
	$(PY) lab/wine/prepare.py --root $(WINE_ROOT)

wine-run:
	@test -f $(PACK) || { echo "no pack at $(PACK): python3 tools/build_benign_pack.py, or python3 tools/fetch_poc.py --yes"; exit 1; }
	$(XVFB) $(PY) lab/wine/run.py --root $(WINE_ROOT) --pack $(PACK) $(ARGS)

clean:
	rm -rf build minecraft/server.properties resourcepack/www/resource-pack.zip
	@echo "kept: captures/, suricata/log/ and minecraft/data (the world; remove with sudo if really wanted)"
