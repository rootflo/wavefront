import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, synonym

from ..database.base import Base
from ..ownership import Copyable, one_original


class Workflow(Copyable, Base):
    __tablename__ = 'workflows'
    __table_args__ = (
        UniqueConstraint('name', 'namespace', name='uq_workflows_name_namespace'),
        one_original('workflows'),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, index=True
    )
    name: Mapped[str] = mapped_column(String(length=255), nullable=False)
    namespace_id: Mapped[str] = mapped_column(
        'namespace', ForeignKey('namespaces.id'), primary_key=True, index=True
    )
    # Until the services use namespace_id.
    namespace: Mapped[str] = synonym('namespace_id')
    current_version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        default=func.now(), onupdate=func.now()
    )

    @staticmethod
    def get_table_name():
        return (Workflow()).__tablename__

    def to_dict(self):
        return {
            'id': str(self.id),
            'name': self.name,
            'namespace': self.namespace_id,
            'is_original': self.is_original,
            'current_version': self.current_version,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
        }
