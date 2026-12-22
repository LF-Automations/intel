# INTEL v0.1.0

First public source release of the local market research CLI. Start with `bash examples/demo.sh` from a Python 3.12 virtual environment in the project root.

- Preview research plans offline and save resumable collection tasks.
- Import UTF-8 documents locally and trace candidate evidence to source versions.
- Review evidence, compare competitors and record opportunities and experiments.
- Use optional search and semantic providers with individual consent and local limits.
- Run the planner benchmark and unit tests without provider credentials.

The interface is in Brazilian Portuguese. SQLite schema version 20 includes FTS5 and WAL support. Back up existing notebooks before opening them. Tests simulate external services. Live provider availability depends on network access, account settings and service terms.
