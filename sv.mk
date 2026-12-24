# Operator commands. A private repository gets them with `include <path to this file>`.
ENV ?= testnet
INVENTORY ?= inventory/$(ENV).yml
SV_COLLECTIONS ?= .collections
SV_EXAMPLE = https://github.com/pointgroup-labs/sv-manager/blob/v2/inventory/example/testnet.yml

sv_play = $(if $(wildcard $(INVENTORY)),,$(error $(INVENTORY) not found. Start from $(SV_EXAMPLE))) \
	ANSIBLE_COLLECTIONS_PATH="$(SV_COLLECTIONS)" ansible-playbook -i $(INVENTORY) \
	$(if $(NODE),--limit $(NODE)) $(if $(DRYRUN),--check --diff) \
	$(if $(CONFIRM),-e sv_confirm=$(CONFIRM)) $(ARGS) pointgroup.sv_manager.$(1)

.PHONY: deploy activate restart status migrate migrate-back builder-stop help

deploy: ## Install or stage a change; starts only a new validator, unstaked
	$(call sv_play,deploy)

activate: ## Start voting, once caught up and if no other node votes with this identity
	$(call sv_play,activate)

restart: ## Apply what is staged, in a gap between leader slots
	$(call sv_play,restart)

status: ## Show service, identity, sync, votes and TPU
	$(call sv_play,status)

migrate: ## Take over a validator that another tool installed; first with DRYRUN=1
	$(call sv_play,migrate)

migrate-back: ## Return to the service that ran before `make migrate`
	$(call sv_play,migrate_back)

builder-stop: ## Stop the block builder's sidecar, keep the validator
	$(call sv_play,builder_stop)

help: ## List commands
	@echo "make <command> [ENV=testnet|mainnet] [NODE=name|all] [DRYRUN=1] [CONFIRM=yes]"
	@echo
	@awk -F ':.*## ' '/^[a-z0-9-]+:.*## /{printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

.DEFAULT_GOAL := help
