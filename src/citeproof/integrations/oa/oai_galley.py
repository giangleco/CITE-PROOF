"""Bản mở `oai`: PDF galley của tạp chí OJS trong chỉ mục OAI-PMH (chức năng #2, PR10b).

Chỉ cho work khớp từ chỉ mục OAI (`metadata_source = "oai_index"`): tìm đúng một bản ghi có tiêu
đề (đã bỏ dấu) trùng khớp hoàn toàn với work (nhiều bản cùng tiêu đề thì không đoán, vì tiêu đề
chung chung như "Lời nói đầu" rất dễ trùng), rồi đổi đường dẫn xem galley
(`/article/view/<bài>/<galley>`) thành đường dẫn tải (`/article/download/...`). Chỉ host trong
`CITEPROOF_OAI_FULLTEXT_HOSTS` (robots.txt cho phép tải) được dùng; URL tải qua `SafeHttpClient`
như mọi bản mở khác.
"""

from collections.abc import Sequence
from urllib.parse import urlsplit

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof.db.models import OaiRecord
from citeproof.integrations.oa.base import AccessOption, WorkRef
from citeproof.integrations.oai_pmh import oai_title_key

OAI_SOURCE = "oai_index"
_VIEW = "/article/view/"
_DOWNLOAD = "/article/download/"


class OaiGalleyAccess:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], hosts: Sequence[str]
    ) -> None:
        self._session_factory = session_factory
        self._hosts = {h.strip().lower() for h in hosts if h.strip()}

    async def resolve(self, work: WorkRef) -> list[AccessOption]:
        key = oai_title_key(work.title or "")
        if not key or not self._hosts or work.metadata_source != OAI_SOURCE:
            return []
        async with self._session_factory() as session:
            rows = list(
                (
                    await session.execute(
                        select(OaiRecord.galley_urls)
                        .where(
                            OaiRecord.deleted.is_(False),
                            or_(OaiRecord.title_norm == key, OaiRecord.alt_title_norm == key),
                        )
                        .order_by(OaiRecord.identifier)
                        .limit(2)
                    )
                ).scalars()
            )
        if len(rows) != 1:
            return []
        options: list[AccessOption] = []
        for galleys in rows:
            for url in galleys or []:
                host = (urlsplit(url).hostname or "").lower()
                if host in self._hosts and _VIEW in url:
                    download = url.replace(_VIEW, _DOWNLOAD, 1)
                    options.append(AccessOption(url=download, license=None, provider="oai"))
        return list(dict.fromkeys(options))
