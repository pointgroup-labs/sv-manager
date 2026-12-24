include sv.mk

.PHONY: install lint test e2e

deploy activate restart status migrate migrate-back builder-stop: | $(SV_COLLECTIONS)

install: $(SV_COLLECTIONS) ## Install the Ansible collections this tool needs

# The repository is itself a collection; the link lets Ansible find it by name.
$(SV_COLLECTIONS): galaxy.yml
	mkdir -p $@/ansible_collections/pointgroup
	ln -sfn "$(CURDIR)" $@/ansible_collections/pointgroup/sv_manager
	ansible-galaxy collection install -p $@ 'ansible.posix:>=1.6.0' 'community.general:>=10.0.0' $(EXTRA_COLLECTIONS)
	touch $@

lint: ## Developers: check the code
	ruff check .
	ruff format --check .
	ansible-lint

test: ## Developers: unit tests
	pytest -q tests/unit

e2e: $(SV_COLLECTIONS) ## Developers: whole flow in a systemd container
	$(MAKE) -j7 e2e-activate e2e-settings e2e-migrate e2e-lifecycle e2e-restart e2e-sidecar e2e-host

e2e-%:
	tests/e2e/run.sh $*
