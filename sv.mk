# Operator commands. A private repository gets them with `include <path to this file>`.
ENV ?= testnet
INVENTORY ?= inventory/$(ENV).yml
SV_COLLECTIONS ?= .collections

sv_play = $(if $(wildcard $(INVENTORY)),,$(error $(INVENTORY) not found, copy inventory/example/$(ENV).yml)) \
	ANSIBLE_COLLECTIONS_PATH="$(SV_COLLECTIONS)" ansible-playbook -i $(INVENTORY) \
	$(if $(NODE),--limit $(NODE)) $(if $(DRYRUN),--check --diff) \
	$(if $(CONFIRM),-e sv_confirm=$(CONFIRM)) $(ARGS) pointgroup.sv_manager.$(1)

.PHONY: check setup start activate status builder-stop help

check: ## Check configuration and host, change nothing
	$(call sv_play,check)

setup: ## Install and stage; never restarts a running validator
	$(call sv_play,setup)

start: ## Start the staged bundle with the unstaked identity
	$(call sv_play,start)

activate: ## Start voting, if no other node votes with this identity
	$(call sv_play,activate)

status: ## Show service, identity, sync, votes and TPU
	$(call sv_play,status)

builder-stop: ## Stop the block builder's sidecar, keep the validator
	$(call sv_play,builder_stop)

help: ## List commands
	@echo "make <command> [ENV=testnet|mainnet] [NODE=name] [DRYRUN=1] [CONFIRM=yes]"
	@echo
	@awk -F ':.*## ' '/^[a-z-]+:.*## /{printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

.DEFAULT_GOAL := help
