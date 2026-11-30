import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from citeproof import cli
from citeproof.core.settings import get_settings
from citeproof.db.models import Invite, User


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, database_url: str) -> None:
    monkeypatch.setenv("CITEPROOF_DATABASE_URL", database_url)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.db
async def test_create_invite_prints_code(
    cli_env: None,
    clean_db: None,
    session_factory: async_sessionmaker[AsyncSession],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert await cli.run(["create-invite", "--days", "3"]) == 0
    code = capsys.readouterr().out.strip().splitlines()[-1]
    assert len(code) >= 16
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(Invite)) == 1


@pytest.mark.db
async def test_create_user_admin(
    cli_env: None,
    clean_db: None,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "_read_password", lambda: "mat-khau-du-dai")
    assert await cli.run(["create-user", "--email", "Admin@b.vn", "--name", "Ad", "--admin"]) == 0
    assert "mat-khau-du-dai" not in capsys.readouterr().out
    async with session_factory() as s:
        user = (await s.execute(select(User))).scalar_one()
    assert user.email == "admin@b.vn" and user.role == "admin"


@pytest.mark.db
async def test_create_user_error_exit_code(
    cli_env: None, clean_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_read_password", lambda: "ngan")
    assert await cli.run(["create-user", "--email", "a@b.vn", "--name", "A"]) == 1


@pytest.mark.db
async def test_seed_sample_command(
    cli_env: None,
    clean_db: None,
    session_factory: async_sessionmaker[AsyncSession],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from citeproof.services import auth

    async with session_factory() as s:
        await auth.create_user(s, email="u@b.vn", password="mat-khau-du-dai", display_name="U")
        await s.commit()
    assert await cli.run(["seed-sample", "--email", "U@b.vn"]) == 0
    assert "/report" in capsys.readouterr().out
    assert await cli.run(["seed-sample", "--email", "khong@b.vn"]) == 1


@pytest.mark.db
async def test_harvest_oai_runs_each_endpoint(
    cli_env: None,
    clean_db: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from citeproof.services.oai_harvest import HarvestStats

    calls: list[tuple[str, int | None, float]] = []

    async def fake_harvest(
        session_factory: object, http: object, endpoint: str, **kwargs: object
    ) -> HarvestStats:
        calls.append((endpoint, kwargs.get("max_pages"), kwargs["delay_s"]))  # type: ignore[arg-type]
        return HarvestStats(pages=2, upserted=7, deleted=1)

    monkeypatch.setattr(cli, "harvest", fake_harvest)
    code = await cli.run(
        [
            "harvest-oai",
            "--endpoint",
            "https://a.example/oai",
            "--endpoint",
            "https://b.example/oai",
            "--max-pages",
            "3",
        ]
    )
    assert code == 0
    assert calls == [("https://a.example/oai", 3, 5.0), ("https://b.example/oai", 3, 5.0)]
    out = capsys.readouterr().out
    assert "https://a.example/oai: 2 trang, 7 bản ghi, 1 bản ghi bị xóa" in out


@pytest.mark.db
async def test_harvest_oai_continues_after_a_failing_endpoint(
    cli_env: None,
    clean_db: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from citeproof.core.errors import ExternalServiceError
    from citeproof.services.oai_harvest import HarvestStats

    seen: list[str] = []

    async def fake_harvest(
        session_factory: object, http: object, endpoint: str, **_: object
    ) -> HarvestStats:
        seen.append(endpoint)
        if endpoint.startswith("https://a."):
            raise ExternalServiceError("Nguồn OAI-PMH trả lỗi HTTP 500.")
        return HarvestStats(pages=1, upserted=1, deleted=0)

    monkeypatch.setattr(cli, "harvest", fake_harvest)
    code = await cli.run(
        [
            "harvest-oai",
            "--endpoint",
            "https://a.example/oai",
            "--endpoint",
            "https://b.example/oai",
        ]
    )
    assert code == 1
    assert seen == ["https://a.example/oai", "https://b.example/oai"]
    captured = capsys.readouterr()
    assert "https://b.example/oai: 1 trang" in captured.out
    assert "https://a.example/oai: lỗi" in captured.err
