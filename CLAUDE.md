# CLAUDE.md — Coding Rules & Conventions

This file is read automatically by Claude Code at the start of every session.
It defines the coding standards of this repository.

**Local instructions: `CLAUDE.local.md`** at the root of the repository. It holds what
depends on the local setup and is private (workspace, sibling projects, task tracking,
external services, git workflow). It is gitignored but may always be read. If it exists,
read it at session start and follow it; its instructions add to this file. If it does not
exist, ignore this paragraph.

---

## 1. Language Policy

| Context | Language |
|---|---|
| Code, variables, functions, classes, constants | **English** |
| Comments and docstrings | **English** |
| UI text displayed to the user | **French** |
| Log messages | **English** |
| Error messages (internal) | **English** |
| Error messages (shown to user) | **French** |

---

## 2. Python Style — PEP 8

Reference: https://peps.python.org/pep-0008/

### Naming conventions

```python
my_variable       # snake_case — variables, functions, module names
MyClass           # PascalCase — classes
MY_CONSTANT       # UPPER_CASE — module-level constants
_private_func     # leading underscore — internal/private
__dunder__        # reserved for Python special methods
```

### Indentation & formatting

- 4 spaces per indentation level, never tabs
- Maximum line length: **99 characters**
- 2 blank lines between top-level definitions (classes, functions)
- 1 blank line between methods inside a class
- No trailing whitespace

### Imports

Grouped in this order, each group separated by a blank line:

```python
# 1. Standard library
import json
import logging
from pathlib import Path

# 2. Third-party
import requests
from pydantic import BaseModel

# 3. Local / project
from .models import Record
from .services import load_records
```

Rules:
- Always use absolute imports for third-party packages
- Use relative imports (`.module`) for local project modules
- Never use wildcard imports (`from module import *`)

### Spacing

```python
# ✅ Correct
x = 1
my_list = [1, 2, 3]
result = my_func(a, b=None)
if x == 1:

# ❌ Wrong
x=1
my_list=[1,2,3]
result = my_func(a, b = None)
if x==1:
```

---

## 3. Docstrings — PEP 257 + Google Style

Reference: https://peps.python.org/pep-0257/

Always use **Google-style docstrings**, combined with PEP 484 type hints.

### Function — simple

```python
def parse_date(value: str | None) -> date | None:
    """Convert a DD/MM/YYYY string to a date object.

    Args:
        value: Date string in DD/MM/YYYY format, or None.

    Returns:
        A date object, or None if the input is empty or invalid.
    """
```

### Function — with exceptions

```python
def save_settings(settings: dict) -> None:
    """Write the settings to their JSON file.

    Args:
        settings: Mapping of setting name to value.

    Raises:
        OSError: If the file cannot be written.
    """
```

### Function — with example

```python
def sort_records(records: list[dict], key: str = "date") -> list[dict]:
    """Return the records sorted by one of their fields.

    Args:
        records: The records to sort.
        key: Field to sort on. Defaults to 'date'.

    Returns:
        A new, sorted list.

    Example:
        >>> sort_records([{"date": 2}, {"date": 1}])
        [{'date': 1}, {'date': 2}]
    """
```

### Class

```python
class SyncService:
    """Service syncing records from an external source.

    Attributes:
        source_func: Callable that returns a list of record dicts.
    """
```

### Module

Every Python file starts with its license line, then a module-level docstring, **in
English** (the language policy in §1 applies to the module docstring exactly as it does
to function and class docstrings — it is not an exception):

```python
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
services.py

Business logic of the records.
Includes record queries and external data sync.
"""
```

---

## 4. Type Hints — PEP 484

Reference: https://peps.python.org/pep-0484/

- Always annotate **public function** signatures (args + return type)
- Use `X | None` instead of `Optional[X]` (Python 3.10+)
- Use `list[str]` instead of `List[str]` (Python 3.9+)

```python
# ✅ Modern style
def sync_records(records: list[dict]) -> dict:
def parse_date(value: str | None) -> date | None:

# ❌ Old style (avoid)
from typing import Optional, List, Dict
def parse_date(value: Optional[str]) -> Optional[date]:
```

---

## 5. Error Handling

- Always use specific exception types, never bare `except:`
- Log errors with `logging.error()` or `logging.exception()` (includes traceback)
- Return meaningful values from service functions, raise in critical failures

```python
# ✅
try:
    data = json.loads(body)
except json.JSONDecodeError as exc:
    logging.error("Invalid JSON payload: %s", exc)
    return None

# ❌
try:
    data = json.loads(body)
except:
    pass
```

---

## 6. Logging

Use the standard `logging` module. Never use `print()` in production code.

```python
import logging

logging.info("Sync started")
logging.debug("Processing record: %s", record_id)
logging.warning("Missing field: %s", field_name)
logging.error("Sync failed: %s", exc)
logging.exception("Unexpected error")  # includes full traceback
```

Log message format:
```
2026-04-07 10:23:01 | INFO     | Sync started
```

Never log personal data (names, phone numbers, free text about a person): log ids instead.

---

## 7. File & Project Structure

```
project/
├── CLAUDE.md               ← this file
├── CLAUDE.local.md         ← local, private instructions (gitignored)
├── LICENSE
├── README.md
├── pyproject.toml
├── .gitignore
├── package_name/
│   ├── __init__.py
│   └── ...
└── tests/
```

- Every source file carries the license line `# SPDX-License-Identifier: AGPL-3.0-or-later`
- Tests use pytest and never need the network nor a real external service

---

## 8. Constants

Module-level constants go at the top of the file, after imports:

```python
SORTABLE_FIELDS = {
    "name",
    "date",
}

DEFAULT_COLOR = "#ffffff"
DATA_PATH = Path(__file__).parent / "data.json"
```

---

## 9. Secrets and Settings

- Never hardcode secrets: read them from environment variables or the OS keyring
- Propose a versioned `.env.example` when secrets are involved, never `.env` itself

---

## 10. File Access Security — .gitignore

### Absolute rule

**Claude must never read, display, or process any file listed in `.gitignore`.**

This rule prevents accidental exposure of secrets, credentials, local configuration and
any other sensitive data intentionally excluded from version control.

### Allowed exceptions

The following gitignored paths may be read without explicit permission, as they contain
no sensitive data:

```
CLAUDE.local.md # local instructions for Claude
.venv/          # virtual environment — may be inspected for installed packages
__pycache__/    # compiled bytecode — may be inspected for debugging
*.pyc           # compiled Python files
```

`CLAUDE.local.md` may list more allowed exceptions.

### All other gitignored files require explicit permission

This includes but is not limited to:

```
.env            # ⛔ secrets — NEVER read
*.sqlite3       # ⛔ local database — NEVER read
logs/           # ⛔ may contain sensitive runtime data — NEVER read
*.log           # ⛔ same as above
```

### Procedure when a gitignored file is needed

If Claude needs the content of a restricted file to complete a task, it must:

1. **Stop and ask** — never attempt to read the file
2. **Explain why** the content is needed
3. **Wait** for the user to paste the relevant content directly in the prompt

### How Claude identifies gitignored files

At the start of each session, Claude reads `.gitignore` to build the list of restricted
paths. If `.gitignore` does not exist, Claude applies the default restrictions above.

---

## 11. What Claude Should Always Do

- Read `CLAUDE.local.md` at session start when it exists, and follow it
- Write all code, variables, comments in **English**
- Apply PEP 8 formatting without being asked
- Start every source file with the SPDX license line
- Add Google-style docstrings to every public function
- Add type hints to every public function signature
- Use `logging` instead of `print`, and never log personal data
- Use `Path(__file__)` for file paths, never relative strings
- Group and order imports correctly
- **Never read any file listed in `.gitignore`** (except the allowed ones) — ask the user
  to paste content instead
- Read `.gitignore` at session start to identify restricted files
