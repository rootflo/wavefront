from authz_module.enforcement import checking, enforcing, not_named, refuse
from authz_module.scope import current_scope
from db_repo_module.models.notification_users import NotificationUser
from db_repo_module.models.notifications import Notification
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository

# Every notification is visible to every user, except those about a datasource
# change for a namespace they may not see (`_where`); `seen` is the only per-user
# state, and it lives in notification_user. The LEFT JOIN is what makes a row a
# user has never seen come back with seen NULL rather than not come back at all.
_JOIN = """
    FROM notification n
    LEFT JOIN notification_user nu
      ON n.id = nu.notification_id AND nu.user_id = :user_id
"""

# In the WHERE, not the ON: in the ON it would filter the joined side only,
# leaving every row present with its seen value blanked instead of excluded.
_UNSEEN_PREDICATE = '(nu.seen IS NULL OR nu.seen = false)'

# A datasource change says who it was made for. Older ones do not, and are of
# whose the original datasource is: copies share its id. Any other notification
# is for everyone.
_VISIBLE_PREDICATE = """(
    n.data->>'datasource_id' IS NULL
    OR COALESCE(
        n.data->>'namespace_id',
        (SELECT d.namespace FROM datasource d
         WHERE d.id::text = n.data->>'datasource_id' AND d.is_original)
    ) = :namespace
)"""


def _where(unseen_only: bool = False) -> tuple[str, dict]:
    """The WHERE for what the caller may see, and its parameters."""
    conditions = [_UNSEEN_PREDICATE] if unseen_only else []
    params = {}
    scope = current_scope()
    if checking() and scope is None:
        refuse(not_named(), 'notification')
    if enforcing() and scope.namespace is not None:
        conditions.append(_VISIBLE_PREDICATE)
        params['namespace'] = scope.namespace
    return f'WHERE {" AND ".join(conditions or ["true"])}', params


class NotificationService:
    def __init__(
        self,
        notification_repository: SQLAlchemyRepository[Notification],
        notification_user_repository: SQLAlchemyRepository[NotificationUser],
    ):
        self.notification_repository = notification_repository
        self.notification_user_repository = notification_user_repository

    async def fetch_notification(
        self, user_id, limit: int = 50, offset: int = 0, unseen_only: bool = False
    ):
        where, params = _where(unseen_only)
        query = f"""
                SELECT n.id as notification_id,
                n.type,
                n.title,
                n.data,
                n.created_at,
                n.updated_at,
                nu.user_id,
                nu.seen
                {_JOIN}
                {where}
                ORDER BY n.created_at DESC, n.id DESC
                LIMIT :limit OFFSET :offset
            """
        result = await self.notification_repository.execute_query(
            query,
            params={**params, 'user_id': user_id, 'limit': limit, 'offset': offset},
            namespace_checked=True,
        )
        return result

    async def count_notifications(self, user_id, unseen_only: bool = False) -> int:
        """Total matching rows, for the paginated listing.

        Shares _JOIN and _where with fetch_notification so the count and the
        page can never disagree about what is being counted. The join is needed
        even here: `unseen_only` filters on the joined side.
        """
        where, params = _where(unseen_only)
        rows = await self.notification_repository.execute_query(
            f'SELECT COUNT(*) AS total {_JOIN} {where}',
            params={**params, 'user_id': user_id},
            namespace_checked=True,
        )
        return rows[0]['total'] if rows else 0

    async def mark_seen(self, notification_id: str, user_id) -> bool:
        """Mark one notification seen for ``user_id``.

        Returns False when no notification row exists, or none the caller may
        see: notification_user's notification_id is a foreign key, so upserting a
        missing id would violate it and surface as a 500 instead of a 404.
        """
        where, params = _where()
        if not await self.notification_repository.execute_query(
            f'SELECT n.id FROM notification n {where} AND n.id = :notification_id',
            params={**params, 'notification_id': notification_id},
            namespace_checked=True,
        ):
            return False
        await self.notification_user_repository.upsert(
            {'notification_id': notification_id, 'user_id': user_id}, seen=True
        )
        return True
