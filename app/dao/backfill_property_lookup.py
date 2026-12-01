"""Populate UUID lookup and search data for properties created before the index."""

from app.dao.property_dao import get_property_dao


if __name__ == "__main__":
    count = get_property_dao().backfill_lookup()
    print(f"Backfilled {count} property lookup rows.")
