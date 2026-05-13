"""
Database migration script (manual).

Run with: python -m db.migrate
Creates all tables defined in db/database.py.
"""
import asyncio
from db.database import init_db


async def main():
    print("Running database migrations...")
    await init_db()
    print("Database tables created successfully.")


if __name__ == "__main__":
    asyncio.run(main())
