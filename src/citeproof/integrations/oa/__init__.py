"""Xác định bản mở của tài liệu được trích: arXiv, ACL Anthology, OpenAlex, Unpaywall (S5).

Thứ tự thử cố định (spec §7.5): arXiv, ACL Anthology, OpenAlex `best_oa_location`, rồi
Unpaywall khi người vận hành đặt email liên hệ (QĐ-07). Module này chỉ trả URL; việc tải
(qua `SafeHttpClient`) và lưu thuộc `modules.sources`.
"""

from collections.abc import Callable, Sequence

import httpx

from citeproof.integrations.metadata import MetadataGateway
from citeproof.integrations.metadata.base import DEFAULT_TIMEOUT_S
from citeproof.integrations.oa.acl import AclAccess
from citeproof.integrations.oa.arxiv import ArxivAccess
from citeproof.integrations.oa.base import AccessOption, AccessResolver, Provider, WorkRef
from citeproof.integrations.oa.openalex_oa import OpenAlexAccess
from citeproof.integrations.oa.ratelimit import OA_HOST_RATES, HostRateLimits
from citeproof.integrations.oa.unpaywall import UnpaywallAccess


def make_resolvers(
    *,
    http: httpx.AsyncClient,
    gateway_factory: Callable[[], MetadataGateway],
    contact_email: str | None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    limits: HostRateLimits | None = None,
    extra: Sequence[AccessResolver] = (),
) -> list[AccessResolver]:
    """Các nguồn bản mở theo thứ tự thử; Unpaywall chỉ khi có email liên hệ.

    Dựng mới cho mỗi lần chạy: `OpenAlexAccess` giữ một gateway (ngắt mạch theo lần chạy).
    `limits` (dùng chung cả tiến trình) giới hạn tốc độ gọi Unpaywall.
    """
    resolvers: list[AccessResolver] = [
        ArxivAccess(),
        AclAccess(),
        OpenAlexAccess(gateway_factory),
    ]
    email = (contact_email or "").strip()
    if email:
        resolvers.append(UnpaywallAccess(http, email, timeout_s=timeout_s, limits=limits))
    resolvers.extend(extra)
    return resolvers


__all__ = [
    "OA_HOST_RATES",
    "AccessOption",
    "AccessResolver",
    "AclAccess",
    "ArxivAccess",
    "HostRateLimits",
    "OpenAlexAccess",
    "Provider",
    "UnpaywallAccess",
    "WorkRef",
    "make_resolvers",
]
