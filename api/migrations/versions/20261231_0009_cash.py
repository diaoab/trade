"""Liquidites du portefeuille : versements, retraits, achats payes en cash

Les positions et ventes existantes gardent false : elles n'ont jamais ete
payees ni versees en liquidites, le solde de chacun commence donc a zero.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-31
"""

from alembic import op
import sqlalchemy as sa


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():

    op.create_table(
        "cash_movements",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_cash_movements_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cash_movements"))
    )

    op.create_index(op.f("ix_cash_movements_user_id"), "cash_movements", ["user_id"])

    with op.batch_alter_table("positions") as batch:
        batch.add_column(sa.Column("cash_funded", sa.Boolean(), nullable=False, server_default=sa.false()))

    with op.batch_alter_table("sales") as batch:
        batch.add_column(sa.Column("cash_funded", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("cash_credited", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():

    with op.batch_alter_table("sales") as batch:
        batch.drop_column("cash_credited")
        batch.drop_column("cash_funded")

    with op.batch_alter_table("positions") as batch:
        batch.drop_column("cash_funded")

    op.drop_table("cash_movements")
