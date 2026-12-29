include sv.mk

INSTALLED = $(SV_COLLECTIONS)/.installed

.PHONY: install lint test e2e

deploy activate restart rollback upgrade hotswap status doctor vote-account migrate migrate-back builder-stop builder-start: | $(INSTALLED)

# The repository is itself a collection; the link lets Ansible find it by name.
install: ## Install the Ansible collections this tool needs
	mkdir -p $(SV_COLLECTIONS)/ansible_collections/pointgroup
	ln -sfn "$(CURDIR)" $(SV_COLLECTIONS)/ansible_collections/pointgroup/sv_manager
	ansible-galaxy collection install -p $(SV_COLLECTIONS) -r requirements.yml
	$(if $(EXTRA_COLLECTIONS),ansible-galaxy collection install -p $(SV_COLLECTIONS) $(EXTRA_COLLECTIONS))
	touch $(INSTALLED)

$(INSTALLED):
	@$(MAKE) install >&2

lint: ## Developers: check the code
	ruff check .
	ruff format --check .
	ansible-lint

test: ## Developers: unit tests
	pytest -q tests/unit

e2e: | $(INSTALLED) ## Developers: every scenario in a systemd container
	$(MAKE) -j4 e2e-port e2e-activate e2e-settings e2e-migrate e2e-lifecycle e2e-restart e2e-sidecar e2e-host e2e-agent e2e-doctor e2e-metrics e2e-hotswap e2e-failover e2e-patches e2e-bam

e2e-%:
	tests/e2e/run.sh $*
