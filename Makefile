PYTHON ?= python
FILE ?= backup.dump

.DEFAULT_GOAL := check
.PHONY: install run check verify lint test sast ci-policy migrate backup restore container-check container-policy container-up container-backup container-restore

install:
	$(PYTHON) -m pip install -r requirements.txt

run:
	$(PYTHON) -c "from pathlib import Path; Path('logs').mkdir(exist_ok=True)"
	$(PYTHON) main.py

check: lint test sast ci-policy

verify: lint sast ci-policy
	$(PYTHON) -m pytest
	$(PYTHON) -m compileall -q main.py db_backup.py migrations tests scripts
	git diff --check

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

test:
	$(PYTHON) -m pytest

sast:
	$(PYTHON) -c "from pathlib import Path; Path('reports').mkdir(exist_ok=True)"
	$(PYTHON) -m bandit -r main.py db_backup.py migrations scripts -f json -o reports/bandit.json

ci-policy:
	$(PYTHON) -m scripts.ci_policy

migrate:
	$(PYTHON) -m alembic upgrade head

backup:
	$(PYTHON) db_backup.py backup "$(FILE)"

restore:
	$(PYTHON) db_backup.py restore "$(FILE)"

container-policy:
	$(PYTHON) -m scripts.container_policy

container-check:
	$(PYTHON) -m scripts.containers check

container-up: container-check
	$(PYTHON) -m scripts.containers up

container-backup:
	$(PYTHON) -m scripts.containers backup "$(FILE)"

container-restore: container-check
	$(PYTHON) -m scripts.containers restore "$(FILE)"
