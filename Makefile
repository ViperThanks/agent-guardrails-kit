.PHONY: setup verify clean

setup:
	python3 -m venv mcp-servers/python/.venv
	mcp-servers/python/.venv/bin/pip install -r mcp-servers/python/requirements.txt
	cd mcp-servers/typescript && npm install

verify:
	python3 scripts/verify_all.py

verify-verbose:
	python3 scripts/verify_all.py --verbose

clean:
	rm -rf mcp-servers/python/.venv mcp-servers/typescript/node_modules
	find . -name '__pycache__' -type d -exec rm -rf {} +
