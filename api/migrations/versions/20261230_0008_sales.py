"""Ventes du portefeuille

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-30
"""

from alembic import op
import sqlalchemy as sa


revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():

    op.create_table(
        "sales",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(50), nullable=False),
        sa.Column("quantity", sa.Float(), nullable=False),
        sa.Column("buy_price", sa.Float(), nullable=False),
        sa.Column("buy_date", sa.Date(), nullable=False),
        sa.Column("sell_price", sa.Float(), nullable=False),
        sa.Column("sell_date", sa.Date(), nullable=False),
        sa.Column("dividends", sa.Float(), nullable=False),
        sa.Column("fees", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_sales_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sales"))
    )

    op.create_index(op.f("ix_sales_user_id"), "sales", ["user_id"])


def downgrade():

    op.drop_table("sales")
