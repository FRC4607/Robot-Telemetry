import os
import sys

from sqlalchemy import create_engine

# The database URL comes from RUN_DB_URL when set (tests, alembic, one-off
# tools).  Otherwise it is the -d argument, which run.py supplies by patching
# sys.argv before this module is imported.
_url = os.environ.get("RUN_DB_URL")
if not _url:
    from config.parse_args import args

    _url = args.database

# Creates the SQLAlchemy engine from a DBURL.
try:
    engine = create_engine(_url)
except Exception:
    print(
        'Failed to create a DB engine from the configured URL. Check your connection URL.',
        file=sys.stderr,
    )
    sys.exit(1)
