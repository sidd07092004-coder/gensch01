# seed_admin.py
import asyncio
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import select, text

from config.database import DATABASE_URL
from app.models import Base, User, Role, UserRole, Admin
from app.models.user import RoleNameEnum
from config.security import hash_password
from config.settings import SEED_ADMIN_EMAIL, SEED_ADMIN_PASSWORD, SEED_ADMIN_PHONE
from app.services.seed_permissions import seed_permissions

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def _seed_roles(db: AsyncSession):
    role_names = [r.value for r in RoleNameEnum] + ["SUPER_ADMIN"]
    for name in role_names:
        existing = await db.execute(select(Role).where(Role.role_name == name))
        if not existing.scalar_one_or_none():
            db.add(Role(role_name=name, is_system=(name in [r.value for r in RoleNameEnum] + ["SUPER_ADMIN"])))
    await db.commit()


async def seed_master_admin():
    print("⏳ Starting database synchronization and master admin provisioning...")

    # Enable uuid-ossp extension before creating tables
    async with engine.begin() as conn:
        await conn.execute(text('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";'))
        await conn.run_sync(Base.metadata.create_all)

    async with async_session() as session:
        # Roles + permission catalog + system role grants (idempotent)
        await _seed_roles(session)
        await seed_permissions(session)

        admin_email = SEED_ADMIN_EMAIL
        admin_password = SEED_ADMIN_PASSWORD
        admin_phone = SEED_ADMIN_PHONE

        query = select(User).where(User.email == admin_email)
        existing = (await session.execute(query)).scalar_one_or_none()

        if existing:
            # Ensure the master admin keeps the ADMIN role + is_system flags set.
            admin_role = (await session.execute(select(Role).where(Role.role_name == RoleNameEnum.ADMIN.value))).scalar_one()
            link = (await session.execute(select(UserRole).where(UserRole.user_id == str(existing.id), UserRole.role_id == admin_role.id))).scalar_one_or_none()
            if not link:
                session.add(UserRole(user_id=str(existing.id), role_id=admin_role.id))
                await session.commit()
            print(f"✅ Master admin already exists with email '{admin_email}'. Skipping insertion.")
            return

        user = User(
            email=admin_email,
            phone_number=admin_phone,
            password_hash=hash_password(admin_password),
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)

        # Fetch the ADMIN role id
        role_row = (
            await session.execute(select(Role).where(Role.role_name == RoleNameEnum.ADMIN.value))
        ).scalar_one()
        session.add(UserRole(user_id=str(user.id), role_id=role_row.id))

        admin_profile = Admin(
            id=str(user.id),
            first_name="System",
            last_name="Root",
            designation="Primary Administrator",
        )
        session.add(admin_profile)
        await session.commit()

        print("\n" + "=" * 55)
        print("🎉 ADMIN ACCOUNT PROVISIONED SUCCESSFULLY!")
        print(f"👉 Username (Email): {admin_email}")
        print(f"👉 Phone: {admin_phone}")
        print(f"👉 Password: {'*' * len(admin_password)}")
        print("=" * 55 + "\n")


if __name__ == "__main__":
    asyncio.run(seed_master_admin())