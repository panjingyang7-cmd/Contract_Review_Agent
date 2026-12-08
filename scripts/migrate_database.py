"""Initialize or upgrade the configured PostgreSQL database."""

import json

from backend.schema import migrate_database


if __name__ == "__main__":
    print(json.dumps(migrate_database(), ensure_ascii=False))
