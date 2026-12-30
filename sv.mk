# Operator commands. A private repository gets them with `include <path to this file>`.
ENV ?= testnet
INVENTORY ?= inventory/$(ENV).yml
SV_COLLECTIONS ?= .collections
SV_EXAMPLE = https://github.com/pointgroup-labs/sv-manager/blob/v2/inventory/example/$(ENV).yml

# OUTPUT=json: one object on stdout, progress on stderr. WAIT=0: one attempt instead of hours.
sv_json = $(if $(OUTPUT),$(if $(filter json,$(OUTPUT)),yes,$(error OUTPUT can only be json)))$(if $(and $(OUTPUT),$(filter -v%,$(ARGS))),$(error -v does not work with OUTPUT=json))
sv_no_wait = -e sv_restart_wait_minutes=0 -e sv_catch_up_minutes=0 -e sv_wait_healthy=false -e sv_build_wait_minutes=0

sv_play = $(if $(sv_json),@)$(if $(wildcard $(INVENTORY)),,$(error $(INVENTORY) not found. Start from $(SV_EXAMPLE))) \
	ANSIBLE_COLLECTIONS_PATH="$(SV_COLLECTIONS)" \
	$(if $(sv_json),ANSIBLE_STDOUT_CALLBACK=pointgroup.sv_manager.report ANSIBLE_NOCOLOR=1) ansible-playbook -i $(INVENTORY) \
	$(if $(NODE),--limit $(NODE)) $(if $(DRYRUN),--check --diff) \
	$(if $(CONFIRM),-e sv_confirm=$(CONFIRM)) $(if $(filter 0,$(WAIT)),$(sv_no_wait)) $(ARGS) pointgroup.sv_manager.$(1)

.PHONY: deploy activate restart rollback upgrade hotswap status doctor vote-account migrate migrate-back builder-stop builder-start help

deploy: ## Install or stage a change; starts only a new validator, unstaked
	$(call sv_play,deploy)

activate: ## Start voting, once caught up and if no other node votes with this identity
	$(call sv_play,activate)

restart: ## Apply what is staged, in a gap between leader slots
	$(call sv_play,restart)

rollback: ## Go back to the release and settings that ran before, like restart
	$(call sv_play,rollback)

upgrade: ## Deploy and restart all hosts of a validator; voting moves to an upgraded one
	$(call sv_play,upgrade)

hotswap: ## Move voting to NODE from the host that votes now, within a second
	$(call sv_play,hotswap)

status: ## Show service, identity, sync, votes and TPU
	$(call sv_play,status)

doctor: ## Find what costs a validator its rewards, or soon will; changes nothing
	$(call sv_play,doctor)

vote-account: ## Set commission, collectors, BLS key and validator info as the inventory says, from here
	$(call sv_play,vote_account)

migrate: ## Take over a validator that another tool installed; first with DRYRUN=1
	$(call sv_play,migrate)

migrate-back: ## Return to the service that ran before `make migrate`
	$(call sv_play,migrate_back)

builder-stop: ## Stop the block builder, the validator keeps running: a sidecar until builder-start, BAM also until a restart
	$(call sv_play,builder_stop)

builder-start: ## Start the block builder again after builder-stop, without a restart
	$(call sv_play,builder_start)

help: ## List commands
	@echo "make <command> [ENV=testnet|mainnet] [NODE=name|all] [DRYRUN=1] [CONFIRM=<code>] [WAIT=0] [OUTPUT=json]"
	@echo
	@awk -F ':.*## ' '/^[a-z0-9-]+:.*## /{printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

.DEFAULT_GOAL := help
