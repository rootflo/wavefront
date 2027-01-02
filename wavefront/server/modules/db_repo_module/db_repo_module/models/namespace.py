from datetime import datetime
from typing import Optional

from sqlalchemy import ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class Namespace(Base):
    __tablename__ = 'namespaces'

    # Never changes. Everything that belongs to a namespace points at this. The
    # same as the first name for those from before names could change.
    id: Mapped[str] = mapped_column(
        String(length=255),
        primary_key=True,
        index=True,
        default=lambda ctx: ctx.get_current_parameters()['name'],
    )
    name: Mapped[str] = mapped_column(
        String(length=255), nullable=False, unique=True, index=True
    )
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        default=func.now(), onupdate=func.now()
    )

    @staticmethod
    def get_table_name():
        return (Namespace()).__tablename__

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
        }


class NamespaceOldName(Base):
    """What a namespace was called before. The name keeps leading to it, and
    nothing else can take it for as long as the namespace exists."""

    __tablename__ = 'namespace_old_names'

    name: Mapped[str] = mapped_column(String(length=255), primary_key=True)
    namespace_id: Mapped[str] = mapped_column(
        ForeignKey('namespaces.id', ondelete='CASCADE'), nullable=False, index=True
    )
