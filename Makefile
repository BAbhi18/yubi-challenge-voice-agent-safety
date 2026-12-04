# One-command entry points.  `make run` = build container + full end-to-end demo (< 3 min).
IMAGE ?= yubi-voice-safety
N     ?= 100000
PY    ?= python
export PYTHONPATH := src

.PHONY: run build docker-test local install test bench holdout serve clean

run: build                      ## build image and run the end-to-end demo; report -> ./out/report.html
	mkdir -p out
	docker run --rm -v "$(CURDIR)/out:/app/out" $(IMAGE) demo --n $(N)

build:
	docker build -t $(IMAGE) .

docker-test: build              ## full test suite inside the container
	docker run --rm $(IMAGE) test

local: install                  ## same demo without Docker
	$(PY) -m vasafe demo --n $(N)

install:
	$(PY) -m pip install -r requirements-dev.lock

test:
	$(PY) -m pytest -q

bench:
	$(PY) -m vasafe bench --n 20000

holdout:
	$(PY) scripts/build_holdout.py && $(PY) -m vasafe evaluate

serve:
	$(PY) -m vasafe serve --host 0.0.0.0 --port 8080

clean:
	rm -rf out/* data/*.jsonl .pytest_cache .hypothesis
