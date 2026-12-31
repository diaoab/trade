"""Plusieurs portefeuilles par compte

Chaque compte recoit un portefeuille, qui reprend tout ce qu'il a deja saisi.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-31
"""

from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa


revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


TABLES = ("positions", "sales", "cash_movements")


def upgrade():

    portfolios = op.create_table(
        "portfolios",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("round_trip_fee", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_portfolios_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_portfolios"))
    )

    op.create_index(op.f("ix_portfolios_user_id"), "portfolios", ["user_id"])

    users = sa.table("users", sa.column("id", sa.Integer))

    op.execute(portfolios.insert().from_select(
        ["user_id", "name", "created_at"],
        sa.select(
            users.c.id,
            sa.literal("Mon portefeuille"),
            sa.literal(datetime.now(timezone.utc), sa.DateTime(timezone=True))
        )
    ))

    for name in TABLES:

        with op.batch_alter_table(name) as batch:
            batch.add_column(sa.Column("portfolio_id", sa.Integer(), nullable=True))

        table = sa.table(name, sa.column("user_id", sa.Integer), sa.column("portfolio_id", sa.Integer))

        op.execute(table.update().values(
            portfolio_id=sa.select(portfolios.c.id)
            .where(portfolios.c.user_id == table.c.user_id)
            .scalar_subquery()
        ))

        with op.batch_alter_table(name) as batch:
            batch.alter_column("portfolio_id", existing_type=sa.Integer(), nullable=False)
            batch.create_foreign_key(
                op.f(f"fk_{name}_portfolio_id_portfolios"), "portfolios", ["portfolio_id"], ["id"], ondelete="CASCADE"
            )
            batch.create_index(op.f(f"ix_{name}_portfolio_id"), ["portfolio_id"])


def downgrade():

    for name in reversed(TABLES):
        with op.batch_alter_table(name) as batch:
            batch.drop_index(op.f(f"ix_{name}_portfolio_id"))
            batch.drop_constraint(op.f(f"fk_{name}_portfolio_id_portfolios"), type_="foreignkey")
            batch.drop_column("portfolio_id")

    op.drop_table("portfolios")
