from app.config import Settings


def test_settings_loads_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_name == "ResolveOps Support Agent"
    assert settings.app_env == "local"
    assert settings.database_url.startswith("postgresql://")


def test_settings_reads_env_overrides(monkeypatch) -> None:
    monkeypatch.setenv("APP_NAME", "Custom Agent")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db:5432/custom")

    settings = Settings(_env_file=None)
    assert settings.app_name == "Custom Agent"
    assert settings.app_env == "test"
    assert settings.database_url == "postgresql://u:p@db:5432/custom"
