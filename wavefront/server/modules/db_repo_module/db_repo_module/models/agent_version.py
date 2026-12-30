import uuid
from datetime import datetime

from sqlalchemy import UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base
from ..ownership import KeyedChild, belongs_to


class AgentVersion(KeyedChild, Base):
    __tablename__ = 'agent_versions'
    __table_args__ = (
        UniqueConstraint(
            'agent_id',
            'version',
            'namespace',
            name='uq_agent_versions_agent_id_version',
        ),
        belongs_to('agents', 'agent_id', ondelete='CASCADE'),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, index=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    version: Mapped[int] = mapped_column(nullable=False)
    is_deleted: Mapped[bool] = mapped_column(nullable=False, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        default=func.now(), onupdate=func.now()
    )

    @staticmethod
    def get_table_name():
        return (AgentVersion()).__tablename__

    def to_dict(self):
        return {
            'id': str(self.id),
            'agent_id': str(self.agent_id),
            'version': self.version,
            'is_deleted': self.is_deleted,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
        }
