from collections.abc import Iterable
from typing import Any, Generic, Type, TypeVar

from sqlalchemy import and_
from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.sql import text

from ..copies import USED
from ..copies import choose
from ..database.base import Base
from ..database.connection import DatabaseClient
from ..ownership import CHILD_RULES
from ..ownership import COPYABLE
from ..ownership import FOUND_BY_NAME
from ..ownership import KEYED_CHILDREN

T = TypeVar('T', bound=Base)  # type: ignore


class SQLAlchemyRepository(Generic[T]):
    def __init__(self, model: Type[T], db_client: DatabaseClient):
        """
        Initialize the repository with a specific model.

        :param model: The Cassandra model class (subclass of cassandra.cqlengine.models.Model).
        """
        self.model: Type[T] = model
        self.session: async_sessionmaker[AsyncSession] = db_client.session

    def _is_ambiguous(self, filters: dict[str, Any]) -> bool:
        """Whether these filters can match the rows of several namespaces that have
        the same id, or the same name."""
        table = self.model.__tablename__
        if 'namespace_id' in filters:
            return False
        if table in KEYED_CHILDREN and CHILD_RULES[table].parent in filters:
            raise TypeError(
                f'{CHILD_RULES[table].parent} alone does not say which {table}: '
                'also filter by the namespace_id of the parent'
            )
        return (table in COPYABLE and 'id' in filters) or (
            table in FOUND_BY_NAME and 'name' in filters
        )

    async def _find_meant(
        self,
        session: AsyncSession,
        filters: dict[str, Any],
        *,
        changing: bool = False,
        order: Any = None,
    ) -> list[T]:
        """The rows that ids mean, or names, when no namespace is named."""
        by = 'id' if 'id' in filters else 'name'
        others = {key: value for key, value in filters.items() if key != by}
        matches = and_(true(), *self._conditions(others))
        query = select(self.model, matches).where(*self._conditions({by: filters[by]}))
        if by == 'name':
            # Rows with the same name are not copies of each other. One that is
            # deleted, for example, must not hide the others.
            query = query.where(matches)
        if order is not None:
            query = query.order_by(order)

        def used(rows: Iterable[Any]) -> list[T]:
            rows = list(rows)
            same: dict[Any, list[T]] = {}
            for row, _ in rows:
                same.setdefault(getattr(row, by), []).append(row)
            meant = {id(choose(copies, changing)) for copies in same.values()}
            return [row for row, matching in rows if matching and id(row) in meant]

        return used(await session.execute(query, execution_options={USED: used}))

    def _conditions(self, filters: dict[str, Any]) -> list:
        return [
            getattr(self.model, key).in_(value)
            if isinstance(value, list)
            else getattr(self.model, key) == value
            for key, value in filters.items()
        ]

    async def find_copies(self, id: Any) -> list[T]:
        """Everything with this id, in any namespace, deleted or not."""
        async with self.session() as session:
            return (await session.scalars(select(self.model).filter_by(id=id))).all()

    async def create(self, *, session: AsyncSession | None = None, **kwargs) -> T:
        """
        Create a new record.

        When ``session`` is provided, the row is added and flushed but not
        committed — the caller owns the transaction. Otherwise this opens a
        session and commits immediately.
        """
        if session is not None:
            instance = self.model(**kwargs)
            session.add(instance)
            await session.flush()
            await session.refresh(instance)
            return instance

        async with self.session() as own_session:
            own_session: AsyncSession
            instance = self.model(**kwargs)
            own_session.add(instance)
            await own_session.commit()
            await own_session.refresh(instance)
            return instance

    async def create_all(
        self,
        records: list[T],
        replace: bool = False,
        session: AsyncSession | None = None,
    ):
        """
        Create new records in the Postgres database.

        :param records: List of records
        :param replace: Replace a record if it already exists. Default: False
        :param session: Optional session for transaction management
        :return: The created instances of the model.
        """
        model_instances = []
        for data in records:
            model_instances.append(data)

        if session:
            for instance in model_instances:
                await session.merge(instance) if replace else session.add(instance)
            return records
        else:
            async with self.session() as session:
                session: AsyncSession
                for instance in model_instances:
                    await session.merge(instance) if replace else session.add(instance)
                await session.commit()
                return records

    async def find(
        self,
        limit: int = 100,
        order_by: str | tuple[str, str] | None = None,
        **filters,
    ) -> list[T]:
        """
        Find all records in the database matching the given filters.

        :param filters: The filters to apply to the query. An id that several
            namespaces have means one of them, as ``copies`` says.
        :param order_by: Column name to sort by, or a (column, direction) tuple
            where direction is 'asc' or 'desc'. Defaults to ascending.
        :return: A list of matching model instances.
        """

        def _order():
            if order_by is None:
                return None
            if isinstance(order_by, tuple):
                column, direction = order_by
            else:
                column, direction = order_by, 'asc'
            col = getattr(self.model, column)
            return col.desc() if direction == 'desc' else col.asc()

        def _apply_order(query):
            order = _order()
            return query if order is None else query.order_by(order)

        if 'session' in filters and isinstance(filters['session'], AsyncSession):
            session = filters['session']
            del filters['session']
            if self._is_ambiguous(filters):
                found = await self._find_meant(session, filters, order=_order())
                return found[:limit]
            query = select(self.model)
            for key, value in filters.items():
                if isinstance(value, list):
                    query = query.where(getattr(self.model, key).in_(value))
                else:
                    query = query.where(getattr(self.model, key) == value)
            query = _apply_order(query).limit(limit)
            return (await session.scalars(query)).all()

        async with self.session() as session:
            session: AsyncSession
            if self._is_ambiguous(filters):
                found = await self._find_meant(session, filters, order=_order())
                return found[:limit]
            query = select(self.model)
            for key, value in filters.items():
                if isinstance(value, list):
                    query = query.where(getattr(self.model, key).in_(value))
                else:
                    query = query.where(getattr(self.model, key) == value)
            query = _apply_order(query).limit(limit)
            return (await session.scalars(query)).all()

    async def find_one(self, *, changing: bool = False, **filters) -> T | None:
        """
        Find the first record in the database matching the given filters.

        :param filters: The filters to apply to the query. An id that several
            namespaces have means one of them, as ``copies`` says.
        :param changing: Set it to load what will be changed or deleted. Then only
            the namespace that is named counts, not what else can be read from it.
        :return: The first matching model instance, or None if no match is found.
        """
        async with self.session() as session:
            session: AsyncSession
            if self._is_ambiguous(filters):
                found = await self._find_meant(session, filters, changing=changing)
                return found[0] if found else None
            query = select(self.model)
            for key, value in filters.items():
                query = query.where(getattr(self.model, key) == value)
            return await session.scalar(query)

    async def find_one_and_update(
        self,
        filters: dict[str, Any],
        *,
        refresh: bool = False,
        **update_data: Any,
    ) -> T | None:
        """
        Find the first record in the database matching the given filters, and update it with the provided data.

        :param filters: The filters to apply to the query.
        :param update_data: The data to update the record with.
        :return: The updated model instance, or None if no match is found.
        """
        async with self.session() as session:
            session: AsyncSession
            if self._is_ambiguous(filters):
                found = await self._find_meant(session, filters, changing=True)
                instance = found[0] if found else None
            else:
                query = select(self.model).where(*self._conditions(filters))
                instance = await session.scalar(query)
            if instance:
                for key, value in update_data.items():
                    setattr(instance, key, value)
                await session.commit()
                if refresh:
                    await session.refresh(
                        instance
                    )  # Refresh to ensure object is properly attached
                return instance
            else:
                return None

    async def delete_all(self, **filters) -> bool:
        """
        Delete all records in the database matching the given filters.

        :param filters: The filters to apply to the query. Pass an optional
            ``session`` (AsyncSession) to participate in an existing
            transaction; the caller is then responsible for committing.
        """
        session_param = filters.pop('session', None)
        if isinstance(session_param, AsyncSession):
            await self._delete(session_param, filters)
            return True

        async with self.session() as session:
            session: AsyncSession
            await self._delete(session, filters)
            await session.commit()
        return True

    async def _delete(self, session: AsyncSession, filters: dict[str, Any]) -> None:
        each = [filters]
        if self._is_ambiguous(filters):
            each = [
                {'id': row.id, 'namespace_id': row.namespace_id}
                for row in await self._find_meant(session, filters, changing=True)
            ]
        for exact in each:
            query = delete(self.model)
            for key, value in exact.items():
                query = query.where(getattr(self.model, key) == value)
            await session.execute(query)

    async def check_empty(self) -> bool:
        """
        Check if the database table is empty.

        :return: True if the table is empty, False otherwise.
        """
        async with self.session() as session:
            session: AsyncSession
            count = await session.scalar(select(func.count()).select_from(self.model))
            return count == 0

    async def count(self, **filters) -> int:
        """
        retrive all the data from the table
        :return the count after applying the filters
        """
        async with self.session() as session:
            session: AsyncSession
            if self._is_ambiguous(filters):
                return len(await self._find_meant(session, filters))
            query = select(func.count()).select_from(self.model)
            for key, value in filters.items():
                query = query.where(getattr(self.model, key) == value)
            return await session.scalar(query)

    async def execute_query(
        self,
        query: str | Any,
        params={},
        model_class=None,
        ef_search: int | None = None,
        namespace_checked: bool = False,
    ) -> list:
        """
        Execute a raw SQL query or an SQLAlchemy query asynchronously and return the results.

        :param query: The SQLAlchemy `select` query or raw SQL string.
        :param ef_search: Optional pgvector `hnsw.ef_search` value to apply
            for the duration of this query's transaction via `SET LOCAL`.
            pgvector's HNSW index caps the number of candidates it can
            return at this value (default 40, max 1000) regardless of the
            query's own `LIMIT`, so vector-search callers should pass this
            whenever their query params include a computed `ef_search`.
        :param namespace_checked: Raw SQL is refused when namespaces are
            enforced, unless this says that the caller checked what it reads.
        :return: A list of matching records.
        """
        async with self.session() as session:
            session: AsyncSession
            if ef_search is not None:
                await session.execute(
                    text(f'SET LOCAL hnsw.ef_search = {int(ef_search)}'),
                    execution_options={'namespace_checked': True},
                )
                # HNSW applies WHERE-clause filtering after the index scan,
                # so a filter that eliminates most of the ef_search
                # candidates can otherwise return fewer than the query's
                # LIMIT. Iterative scans keep expanding the search until
                # enough post-filter matches are found (or hnsw.max_scan_tuples
                # is hit), instead of a fixed one-shot candidate set.
                await session.execute(
                    text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"),
                    execution_options={'namespace_checked': True},
                )
            statement = text(query) if isinstance(query, str) else query
            result = await session.execute(
                statement,
                params,
                execution_options={'namespace_checked': namespace_checked},
            )
            columns = result.keys()
            rows = [dict(zip(columns, row)) for row in result.all()]
            if model_class:
                return [model_class(**row) for row in rows]
            return rows

    async def upsert(self, filters: dict[str, Any], **update_values):
        """
        Find the first record in the database matching the given filters
        if the record exists it will update the record with specified filters
        otherwise it will create an record with filters and update_values
        """
        async with self.session() as session:
            session: AsyncSession
            if self._is_ambiguous(filters):
                raise TypeError('Say in which namespace to save it')
            query = select(self.model).filter_by(**filters)
            result = await session.execute(query)
            # Through the session, not insert() and update(): the namespace
            # checks only see rows saved this way.
            existing = result.scalar_one_or_none()
            if existing:
                # Saving the same values again still counts as an update.
                if hasattr(self.model, 'updated_at'):
                    update_values = {'updated_at': func.now(), **update_values}
                for key, val in update_values.items():
                    setattr(existing, key, val)
            else:
                session.add(self.model(**{**filters, **update_values}))
            await session.commit()
