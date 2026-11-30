"""Cấu hình và dựng nguồn trong nước trong gateway (chức năng #2)."""

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

from citeproof.core.settings import Settings
from citeproof.integrations.metadata import make_gateway_factory
from citeproof.integrations.metadata.dspace import vn_source_names


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_defaults_enable_vnu_repository() -> None:
    settings = _settings()
    assert settings.vn_sources_enabled is True
    assert settings.dspace_rest_urls == ["https://repository.vnu.edu.vn/server/api"]
    assert vn_source_names(settings) == ["dspace:repository.vnu.edu.vn"]


def test_vn_source_names_include_opensearch_and_core_with_key() -> None:
    settings = _settings(
        dspace_opensearch_urls=["https://digital.lib.ueh.edu.vn/open-search/"],
        core_api_key="k",
    )
    assert vn_source_names(settings) == [
        "dspace:repository.vnu.edu.vn",
        "opensearch:digital.lib.ueh.edu.vn",
        "core",
    ]
    assert vn_source_names(_settings(vn_sources_enabled=False, core_api_key="k")) == []


def test_repository_urls_must_have_host() -> None:
    with pytest.raises(ValidationError, match="dspace_rest_urls"):
        _settings(dspace_rest_urls=["not a url"])


async def test_gateway_includes_vn_sources_after_main_ones() -> None:
    settings = _settings(dspace_opensearch_urls=["https://digital.lib.ueh.edu.vn/open-search/"])
    async with httpx.AsyncClient() as http:
        gateway = make_gateway_factory(settings, http, async_sessionmaker())()
    assert gateway.sources == (
        "crossref",
        "openalex",
        "semantic_scholar",
        "oai_index",
        "dspace:repository.vnu.edu.vn",
        "opensearch:digital.lib.ueh.edu.vn",
    )
    assert set(gateway.limiters) >= set(gateway.sources)


async def test_gateway_without_vn_sources() -> None:
    async with httpx.AsyncClient() as http:
        gateway = make_gateway_factory(
            _settings(vn_sources_enabled=False), http, async_sessionmaker()
        )()
    assert gateway.sources == ("crossref", "openalex", "semantic_scholar")
